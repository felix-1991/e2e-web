"""Step recording, observation, verification, and browser recovery mixin for WebSession."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from ._utils import Deadline, canonical, clean_diagnostic, digest, normalize
from .agent_support import (
    TRACE_SCREEN_APIS as _TRACE_SCREEN_APIS,
    TRANSIENT_SESSION_ERRORS,
    trace_value as _trace_value,
)
from .browser import BrowserEngine, _DETACHED, _may_have_committed
from .cache import origin, same_origin
from .errors import AssertionFailed, E2EError, ReplayStale, StepTimeout
from .expectations import PollExpectation, ValueExpectation, VerifiedExpectation
from .poll_samples import NEGATION_GRACE
from .trace_feed import capture_trace_screen
from .types import StepRecord

if TYPE_CHECKING:
    from .session import WebSession


class SessionStepsMixin:
    """Guarded deterministic steps, observations, assertions, and reconnect logic for ``WebSession``."""

    def _deterministic(self, api, operation, *, timeout=None, retry=False, trace_screen=False, label=None):
        engine = self._require_browser(api)
        step_label = label or api.replace("_", " ")
        with self._step(api, step_label, self._operation_timeout(timeout)) as (_, deadline):
            result = self._run_browser_operation(engine, api, operation, deadline, retry=retry)
            if self.artifacts_dir is not None:
                self._record_browser_evidence(engine, api, deadline, trace_screen=trace_screen)
            return result

    def _run_browser_operation(self, engine, api, operation, deadline, *, retry):
        try:
            if retry:
                return self._read_browser(deadline, lambda left: operation(engine, left))
            self._recover_browser(deadline)
        except PlaywrightError as exc:
            raise engine.translate(exc, deadline_passed=isinstance(exc, PlaywrightTimeout)) from None

        try:
            result = operation(engine, deadline.remaining())
        except (PlaywrightError, E2EError) as exc:
            engine.throw_pending_error()
            self._check_browser_dispatch(api, deadline)
            if isinstance(exc, PlaywrightTimeout) and not _may_have_committed(exc):
                translated = engine.translate(exc, deadline_passed=time.monotonic() >= deadline.end)
                if isinstance(translated, StepTimeout):
                    raise translated from None
                if translated.code == "ACTION_FAILED" and ": " in str(translated).removeprefix("ACTION_FAILED: "):
                    raise translated from None
                raise StepTimeout("STEP_TIMEOUT", f"{api} timed out") from None
            if isinstance(exc, PlaywrightError):
                raise engine.translate(exc, deadline_passed=time.monotonic() >= deadline.end) from None
            raise
        self._check_browser_dispatch(api, deadline)
        return result

    def _check_browser_dispatch(self, api, deadline) -> None:
        if self._browser_disconnected():
            try:
                self._recover_browser(deadline)
            except (E2EError, PlaywrightError):
                pass
            raise E2EError("ACTION_MAY_HAVE_COMMITTED", f"browser disconnected during {api}") from None

    def _record_browser_evidence(self, engine, api, deadline, *, trace_screen) -> None:
        if not self._environment_recorded and api in {"goto", "reload", "back", "forward"}:
            budget = (deadline.end - time.monotonic()) / 4
            if budget > 0.025:
                self._environment_recorded = True
                facts = engine.environment_facts(timeout=min(budget, 1))
                if facts:
                    self._event("environment", time.monotonic(), **facts)
        if trace_screen or api in _TRACE_SCREEN_APIS:
            budget = (deadline.end - time.monotonic()) / 2
            if budget > 0.025:
                snapshot = capture_trace_screen(engine, detached_re=_DETACHED, timeout=budget)
                if snapshot is not None:
                    self._event("trace_screen", time.monotonic(), screen=snapshot)

    def _record_step_failure(self, row: StepRecord, exc: BaseException) -> None:
        row.status = "failed"
        code = getattr(exc, "code", "CALLBACK_FAILED")
        if code == "POLICY_DENIED":
            self._event("policy", time.monotonic(), code=code)
        row.error = {"code": code, "message": self._ledger.redact_cut(clean_diagnostic(str(exc)))[:1000]}
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            self._interrupted = True
        elif code in TRANSIENT_SESSION_ERRORS or getattr(exc, "_from_hook", False):
            for pending in self._pending:
                if not pending["confirmed"] and not pending.get("survived_failure"):
                    pending["no_verdict"] = True
        else:
            for pending in self._pending:
                if not pending["confirmed"]:
                    pending["survived_failure"] = True
                    pending.pop("no_verdict", None)
        if isinstance(exc, E2EError):
            exc.args = (self._ledger.redact_cut(clean_diagnostic(str(exc))),)
            exc.details = self._ledger.redact_fragments(_trace_value(exc.details))

    @contextmanager
    def _step(self, api: str, instruction: str, timeout: float, *, check_exit_deadline: bool = True):
        """Record one operation with a shared deadline and non-reentrant guard."""
        self._ensure_open()
        if not isinstance(instruction, str) or not normalize(instruction):
            raise E2EError("INVALID_ARGUMENT", "instruction must be nonempty text")
        if not self._lock.acquire(blocking=False):
            raise E2EError("CONCURRENT_OPERATION", "finish the current operation before starting another")
        start = self._step_started = time.monotonic()
        self._trace_run = None
        self._last_nonempty_observation = None
        app_log = self.engine.app_log if isinstance(self.engine, BrowserEngine) else None
        cursor = app_log.cursor if app_log is not None else 0
        self._screen_presenter.reset()
        row = StepRecord(len(self.steps), api, self._ledger.redact(instruction))
        self.steps.append(row)
        self._active_row = row
        try:
            if isinstance(self.engine, BrowserEngine):
                self.engine.throw_pending_error()
            deadline = self._deadline(timeout)
            deadline.remaining()
            yield row, deadline
            if isinstance(self.engine, BrowserEngine):
                self.engine.throw_pending_error()
            if check_exit_deadline:
                deadline.remaining()
            else:
                deadline.check_cancelled()
            row.status = "passed"
        except BaseException as caught:
            exc = caught
            if isinstance(caught, Exception) and isinstance(self.engine, BrowserEngine):
                try:
                    self.engine.throw_pending_error()
                except Exception as pending:
                    exc = pending
            self._record_step_failure(row, exc)
            if exc is not caught:
                raise exc from None
            raise
        finally:
            row.duration = time.monotonic() - start
            if app_log is not None:
                row.app_log = app_log.snapshot(after=cursor)
            self._active_row = None
            self._lock.release()
            if self._on_step:
                try:
                    self._on_step(row)
                except Exception:
                    pass

    def _observe(self, deadline: Deadline, *, fallback: bool = False, _retry_blank: bool = True) -> dict:
        """One fresh redacted observation under the current operation deadline."""
        fallback = fallback and isinstance(self.engine, BrowserEngine) and self.engine.masked_vision
        started = time.monotonic()
        for attempt in range(3):
            try:
                observation = self._read_browser(
                    deadline,
                    lambda left: self.engine.observe(timeout=left - min(2, left / 3) if fallback else left),
                )
                break
            except StepTimeout:
                deadline.remaining()
                if not fallback:
                    raise
                observation = {
                    "url": self.engine.current_url, "tree": "", "nodes": [], "frames": [],
                    "truncated": True, "tree_unavailable": True, **self.engine._tabs.summary(),
                }
                break
            except E2EError as exc:
                if exc.code != "NODE_STALE" or not isinstance(self.engine, BrowserEngine) or attempt == 2:
                    raise
                time.sleep(min(0.05 * 2**attempt, deadline.remaining() / 3))
        deadline.remaining()
        self._event(
            "observation", started, nodes=len(observation.get("nodes", [])),
            truncated=bool(observation.get("truncated")),
            vision_fallback=bool(observation.get("tree_unavailable")),
            bytes=len(canonical(observation).encode()),
        )
        location = self.engine.current_url if isinstance(self.engine, BrowserEngine) else observation.get("url")
        if self._app_origin is None and isinstance(location, str) and urlsplit(location).scheme in {"http", "https"}:
            self._app_origin = origin(location)
        if self._ledger.has_secrets:
            for node in observation.get("nodes", []):
                sel = node.get("selection")
                if sel and (node.get("secure") or self._ledger.redact_fragments(sel) != sel):
                    node.pop("selection", None)
        self._observed_url = location
        if isinstance(self.engine, BrowserEngine) and not (
            observation.get("nodes") or observation.get("tree_unavailable")
            or observation.get("dialogs") or observation.get("downloads")
        ):
            if self._last_nonempty_observation is not None and _retry_blank and deadline.remaining() > 0.1:
                time.sleep(min(0.05, deadline.remaining() / 4))
                return self._observe(deadline, fallback=fallback, _retry_blank=False)
        elif observation.get("nodes"):
            self._last_nonempty_observation = location
        return self._ledger.redact_cut(observation)

    def _same_origin(self, recorded: str | None, recorded_app: str | None, live: str | None) -> bool:
        return same_origin(recorded, recorded_app, live, self._app_origin)

    def _current_origin(
        self,
        deadline: Deadline,
        *,
        refresh: bool = False,
        action: dict | None = None,
        recorded_app: str | None = None,
        source_override: str | None = None,
    ) -> str:
        url = getattr(self.engine, "current_url", None)
        if url is None:
            if refresh:
                self._observe(deadline)
            url = self._observed_url
        actual_source = origin(url)
        source = source_override or actual_source
        if action is not None and action["op"] == "navigate":
            resolve = getattr(self.engine, "resolve_navigation", None)
            if callable(resolve):
                destination = origin(resolve(action["url"]))
                if (
                    recorded_app
                    and self._app_origin
                    and recorded_app != self._app_origin
                    and recorded_app in (actual_source, destination)
                ):
                    raise ReplayStale("REPLAY_STALE", "navigation origin changed to the former deployment")
                return digest([recorded_app if recorded_app and item == self._app_origin else item for item in (source, destination)])
        return source

    def observe(self, *, timeout: float | None = None) -> dict:
        """Read current semantics without confirming or invalidating a trace."""
        with self._step("observe", "Observe current screen", self._operation_timeout(timeout)) as (_, deadline):
            return self._observe(deadline)

    def _confirm(self) -> None:
        for pending in self._pending:
            if not pending.get("survived_failure"):
                pending["confirmed"] = True

    def verify(
        self,
        assertion: Callable[[], Any],
        *,
        label: str = "Deterministic assertion",
        timeout: float | None = None,
    ) -> None:
        """Run a native assertion; no exception (and no False) confirms prior acts."""
        with self._step("verify", label, timeout if timeout is not None else self.config.judgment_timeout) as (_, deadline):
            try:
                if assertion() is False:
                    raise AssertionError(label)
            except AssertionError:
                raise AssertionFailed("ASSERTION_FAILED", label) from None
            deadline.remaining()
            self._confirm()

    def expect(
        self,
        locator: Any = None,
        *,
        timeout: float | None = None,
        message: str | None = None,
        negation_grace: float = NEGATION_GRACE,
    ) -> VerifiedExpectation:
        """Playwright auto-waiting matchers, browser URL/title/class checks, and screenshot baselines."""
        return VerifiedExpectation(
            self, locator, timeout=self._operation_timeout(timeout, default=5),
            soft=False, message=message, negation_grace=negation_grace,
        )

    def expect_soft(
        self,
        locator: Any = None,
        *,
        timeout: float | None = None,
        message: str | None = None,
        negation_grace: float = NEGATION_GRACE,
    ) -> VerifiedExpectation:
        """Soft matchers that accumulate assertion failures until flushed or session close."""
        return VerifiedExpectation(
            self, locator, timeout=self._operation_timeout(timeout, default=5),
            soft=True, message=message, negation_grace=negation_grace,
        )

    def expect_value(self, actual: Any, *, message: str | None = None) -> ValueExpectation:
        """Synchronous value assertions with asymmetric matcher support."""
        return ValueExpectation(self, actual, soft=False, message=message)

    def expect_soft_value(self, actual: Any, *, message: str | None = None) -> ValueExpectation:
        """Soft synchronous value assertions that accumulate failures until flushed or session close."""
        return ValueExpectation(self, actual, soft=True, message=message)

    def expect_poll(
        self,
        probe: Callable[[], Any],
        *,
        timeout: float | None = None,
        interval: float = 0.1,
        soft: bool = False,
        message: str | None = None,
    ) -> PollExpectation:
        """Poll a synchronous probe with matchers that confirm recordings on success."""
        effective_timeout = self._operation_timeout(timeout, default=5)
        return PollExpectation(self, probe, timeout=effective_timeout, interval=interval, soft=soft, message=message)

    def assert_no_soft_errors(self) -> None:
        """Raise a combined AssertionFailed if any soft expectations have failed so far."""
        error = self._soft_failures.flush()
        if error is not None:
            raise error

    def screenshot(self, path: str | Path, *, timeout: float | None = None) -> Path:
        """Save an explicit screenshot with secure-field masking when available."""
        if not self._vision_allowed():
            raise E2EError("POLICY_DENIED", "screenshots disabled while secrets are registered")
        with self._step("screenshot", "Capture screenshot", self._operation_timeout(timeout, default=5)) as (_, deadline):
            data = self._read_browser(deadline, lambda left: self.engine.screenshot(timeout=left))
            destination = Path(path).resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            return destination

    def _require_video_safe(self) -> None:
        current: WebSession | None = self
        while current is not None:
            if (
                isinstance(current.engine, BrowserEngine)
                and current.engine._video is not None
                and current.engine._video.armed
            ):
                raise E2EError("POLICY_DENIED", "stop the unmasked video before registering a secret")
            current = current._popup_parent

    def reconnect(self, *, timeout: float | None = None) -> None:
        """Reattach a disconnected persistent CDP session between operations."""
        with self._step("reconnect", "Reconnect browser", self._operation_timeout(timeout)) as (_, deadline):
            if self._reconnect is None:
                raise E2EError("INVALID_ARGUMENT", "reconnect requires a persistent CDP session")
            self._reconnect(deadline)
            self._after_reconnect()

    def _after_reconnect(self) -> None:
        self._connection_revision += 1
        self._screen_presenter.restart_conversation()

    def _browser_disconnected(self) -> bool:
        return self._cdp_connected is not None and not self._cdp_connected()

    def _recover_browser(self, deadline: Deadline) -> bool:
        if not self._browser_disconnected():
            return False
        self._reconnect(deadline)
        self._after_reconnect()
        return True

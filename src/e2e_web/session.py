"""Framework-independent synchronous session and deterministic web facade."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4
from weakref import WeakValueDictionary

from jsonschema import Draft202012Validator
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from ._utils import Deadline, Ledger, canonical, clean_diagnostic, digest, normalize, positive
from .agent import Agent
from .agent_support import (
    ACTION_TEMPLATE_SKIP_KEYS,
    ACTIVATION_OPS,
    BLOCKABLE_CODES,
    DATE_OR_TIME,
    FOCUS_ONLY_KEYS,
    INTERACTIVE_ROLES,
    MAX_ACTION_FAILURES,
    MAX_HISTORY_BYTES,
    MAX_HISTORY_ENTRIES,
    MAX_PRIOR_BYTES,
    MAX_PRIOR_HANDOFF_BYTES,
    MAX_PRIOR_LABEL_BYTES,
    MAX_RELOCATION_WAIT,
    MAX_RESULT_BYTES,
    MAX_SAME_ACTION_FAILURES,
    MAX_SHOWN_TEXTS,
    MAX_TOOL_OUTPUT_BYTES,
    MAX_TOOL_OUTPUT_LINES,
    MAX_TRACE_INPUT_CHARS,
    RECOVERABLE_ACTION_CODES,
    RELOCATION_RETRY_DELAYS,
    SETTLE_SECONDS,
    STALE_REASONS,
    TRACE_SCREEN_APIS as _TRACE_SCREEN_APIS,
    TRANSIENT_SESSION_ERRORS,
    WAITING_OPS,
    LoopGuard as _LoopGuard,
    _CLOCK,
    fit_request as _fit_request,
    fixed_bytes as _fixed_bytes,
    mask_clock as _mask_clock,
    normal_text as _normal,
    repair_note as _repair_note,
    schema_shape as _schema_shape,
    shrink_context as _shrink_context,
    shrink_request as _shrink_request,
    trace_value as _trace_value,
    word_in as _word_in,
)
from .browser import BrowserEngine, _DETACHED, _may_have_committed, read_page_title
from .browser_controls import BrowserKeyboard, BrowserMouse
from .cache import FileCacheStore, holds_same_flow, origin, same_origin
from .config import _AgentSettings
from .errors import AssertionFailed, E2EError, ReplayStale, StepTimeout
from .evaluation import UNSET
from .expectations import PollExpectation, SoftFailureCollector, ValueExpectation, VerifiedExpectation
from .poll_samples import NEGATION_GRACE
from .routes import RoutePattern, WebResponse, WebRoute
from .screen_update import ScreenPresenter
from .session_browser import SessionBrowserMixin
from .session_runtime import (
    build_session_identity as _build_session_identity,
    close_session,
    pause_session,
    read_browser_with_recovery,
    resolve_session_cache as _resolve_cache_store,
    settle_pending_cache,
    validate_session_tools as _validate_session_tools,
)
from .session_steps import SessionStepsMixin
from .session_trace import (
    aggregate_session_usage,
    append_step_event,
    record_model_trace_step,
    write_session_artifacts,
)
from .tabs import BrowserTab
from .tools import tool_applies_to
from .trace_feed import capture_trace_screen
from .types import (
    AgentConfig,
    CacheConfig,
    Cancellation,
    Engine,
    Secret,
    StepRecord,
    Tool,
)
from .web_screen import WebScreen


def _validate_agent_config(config: AgentConfig) -> None:
    for value, label in (
        (config.timeout, "timeout"),
        (config.judgment_timeout, "judgment_timeout"),
        (config.action_timeout, "action_timeout"),
    ):
        positive(value, label)
    for value in (config.max_actions, config.max_model_calls):
        if type(value) is not int or not 1 <= value <= 1000:
            raise E2EError("INVALID_ARGUMENT", "action/model-call ceilings must be integers from 1 to 1000")
    if config.max_input_tokens is not None and (
        type(config.max_input_tokens) is not int or config.max_input_tokens < 1024
    ):
        raise E2EError("INVALID_ARGUMENT", "max_input_tokens must be an integer of at least 1024")


def _require_nonempty_selector(api: str, selector: Any) -> str:
    if not isinstance(selector, str) or not selector.strip():
        raise E2EError("INVALID_ARGUMENT", f"{api}() requires a non-empty selector")
    return selector


class WebSession(SessionBrowserMixin, SessionStepsMixin):
    """A single isolated test/automation scope, owned by the caller's framework."""

    def __init__(
        self,
        engine: Engine,
        *,
        executor: Any = None,
        judge: Any = None,
        project: str = "default",
        name: str,
        app_identity: str,
        agent: AgentConfig | None = None,
        cache: CacheConfig | None = None,
        tools: tuple[Tool, ...] = (),
        timeout: float | None = None,
        cancellation: Cancellation | None = None,
        artifacts_dir: str | Path | None = None,
        secrets: tuple[Secret, ...] = (),
        on_step: Callable[[StepRecord], None] | None = None,
        on_pause: Callable[[WebSession], None] | None = None,
        cleanup: Callable[[], None] | None = None,
        trace_models: bool = False,
        remote_dir: str | None = None,
        remote_read: Callable[[str, str], bytes] | None = None,
    ):
        self.engine, self.executor, self.judge = engine, executor, judge or executor
        self.config = agent or AgentConfig()
        self._vision = (
            self.config.vision
            if self.config.vision in ("on_demand", "only")
            else _AgentSettings.resolve(vision=self.config.vision).vision
        )
        _validate_agent_config(self.config)
        if on_pause is not None and not callable(on_pause):
            raise E2EError("INVALID_ARGUMENT", "on_pause must be callable")
        self._on_pause, self._pausing, self._poll_depth = on_pause, False, 0
        self._default_timeout: float | None = None
        self._init_runtime_state(
            timeout=timeout, cancellation=cancellation, cleanup=cleanup, on_step=on_step,
            artifacts_dir=artifacts_dir, trace_models=trace_models, remote_dir=remote_dir, remote_read=remote_read,
        )
        self._init_identity_and_surface(
            project=project, name=name, app_identity=app_identity,
            engine=engine, cache=cache, tools=tools, secrets=secrets,
        )

    def _init_runtime_state(
        self,
        *,
        timeout: float | None,
        cancellation: Cancellation | None,
        cleanup: Callable[[], None] | None,
        on_step: Callable[[StepRecord], None] | None,
        artifacts_dir: str | Path | None,
        trace_models: bool,
        remote_dir: str | None,
        remote_read: Callable[[str, str], bytes] | None,
    ) -> None:
        self.cancellation = cancellation or Cancellation()
        self._end = time.monotonic() + positive(timeout, "session timeout") if timeout is not None else None
        self._trigger_end: float | None = None
        self._owner, self._lock = threading.get_ident(), threading.Lock()
        self._closed, self._cleanup, self._on_step = False, cleanup, on_step
        if (remote_dir is None) != (remote_read is None) or (
            remote_dir is not None
            and (not isinstance(remote_dir, str) or not remote_dir.strip() or not callable(remote_read))
        ):
            raise E2EError("INVALID_ARGUMENT", "remote downloads require a directory and a remote_read callable")
        if type(trace_models) is not bool or (trace_models and artifacts_dir is None):
            raise E2EError("INVALID_ARGUMENT", "trace_models requires an artifacts_dir")
        self._model_trace = {"runs": [], "steps": []} if trace_models else None
        self._trace_run: str | None = None
        self._active_row: StepRecord | None = None
        self._step_started = 0.0
        self._environment_recorded = False
        self._remote_download = remote_dir, remote_read
        self._replace_context: Callable[[dict | None, Deadline], None] | None = None
        self._reconnect: Callable[[Deadline], None] | None = None
        self._cdp_connected: Callable[[], bool] | None = None
        self._connection_revision = 0
        self._interrupted = self._context_failed = False
        self._popups: list[WebSession] = []
        self._popup_parent: WebSession | None = None
        self.artifacts_dir = Path(artifacts_dir).resolve() if artifacts_dir else None

    def _init_identity_and_surface(
        self,
        *,
        project: str,
        name: str,
        app_identity: str,
        engine: Engine,
        cache: CacheConfig | None,
        tools: tuple[Tool, ...],
        secrets: tuple[Secret, ...],
    ) -> None:
        self._ledger = Ledger()
        for secret in secrets:
            self._ledger.register(secret)
        self.tools = _validate_session_tools(tools)
        self._identity = _build_session_identity(
            project=project, name=name, app_identity=app_identity,
            engine=engine, config=self.config, ledger=self._ledger,
        )
        self._app_origin: str | None = None
        self._soft_failures = SoftFailureCollector()
        self._written_baselines: set[Path] = set()
        self._unreviewed_baselines: set[Path] = set()
        self._attempt_id = str(uuid4())
        self._executor_memory: dict[str, Any] = {}
        self._tab_handles: WeakValueDictionary[int, BrowserTab] = WeakValueDictionary()
        self._cache_config = cache or CacheConfig()
        self._mode, self._store = _resolve_cache_store(self._cache_config)
        self.steps: list[StepRecord] = []
        self._screen_presenter = ScreenPresenter()
        self.screen = WebScreen(self)
        self._pending: list[dict] = []
        self._occurrences: Counter = Counter()
        self.keyboard = BrowserKeyboard(self)
        self.mouse = BrowserMouse(self)
        self.agent = Agent(self)
        if isinstance(engine, BrowserEngine):
            engine.app_log.redact = lambda text: self._ledger.redact_cut(text)
            engine.redact_observation = lambda value: self._ledger.redact_cut(value)
            engine._route_timeout_budget = lambda: self._operation_timeout(None)

    @property
    def app_log(self) -> list[dict[str, str]]:
        """Recent console, page and network diagnostics from this session."""
        return self.engine.app_log.snapshot() if isinstance(self.engine, BrowserEngine) else []

    @property
    def total_usage(self) -> dict[str, Any]:
        """Model spend across every step of this session, as the providers reported it."""
        return aggregate_session_usage(self.steps)

    @property
    def page(self):
        """Native Playwright escape hatch; its direct calls are caller-managed."""
        self._ensure_open()
        return getattr(self.engine, "page", None)

    @property
    def browser(self):
        """The deterministic Playwright Page, including frames, routes and events."""
        return self.page

    def _require_browser(self, api: str) -> BrowserEngine:
        self._ensure_open()
        if not isinstance(self.engine, BrowserEngine):
            raise E2EError("INVALID_ARGUMENT", f"{api} requires a Playwright session")
        return self.engine

    @property
    def environment(self) -> dict[str, str]:
        """Best-effort browser version and user-agent facts for diagnostics."""
        return self.engine.environment_facts() if isinstance(self.engine, BrowserEngine) else {}

    @property
    def platform(self) -> str:
        """Return the platform exposed by this Web session."""
        return "web"

    def set_default_timeout(self, timeout: float) -> None:
        """Set the default in seconds for subsequent deterministic browser operations."""
        self._ensure_open()
        self._default_timeout = positive(timeout, "default timeout")

    def _operation_timeout(self, timeout: float | None, *, default: float | None = None) -> float:
        if timeout is not None:
            return timeout
        if self._default_timeout is not None:
            return self._default_timeout
        return self.config.timeout if default is None else default

    def _deadline(self, timeout: float) -> Deadline:
        limit = self._trigger_end if self._trigger_end is not None else self._budget_owner()._end
        return Deadline(timeout, self.cancellation, limit)

    def _budget_owner(self) -> WebSession:
        owner = self
        while owner._popup_parent is not None:
            owner = owner._popup_parent
        return owner

    def _pause(self) -> None:
        pause_session(self)

    def _with_browser_trigger(self, api: str, timeout: float | None, operation: Callable[[BrowserEngine, float], Any]):
        engine = self._require_browser(api)
        engine.throw_pending_error()
        deadline = self._deadline(self._operation_timeout(timeout))
        self._recover_browser(deadline)
        prior_end = self._trigger_end
        self._trigger_end = deadline.end
        try:
            result = operation(engine, deadline.remaining())
        except Exception:
            engine.throw_pending_error()
            raise
        finally:
            self._trigger_end = prior_end
        engine.throw_pending_error()
        deadline.remaining()
        return result

    def __enter__(self) -> WebSession:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self._interrupted = isinstance(exc, (KeyboardInterrupt, SystemExit))
        self._context_failed = exc is not None
        try:
            self.close()
        except Exception:
            if exc is None:
                raise
        return False

    def _ensure_open(self) -> None:
        if threading.get_ident() != self._owner:
            raise E2EError("CONCURRENT_OPERATION", "use a separate session on each thread")
        if self._closed:
            raise E2EError("SESSION_CLOSED", "session is closed")

    def _event(self, category: str, started: float, **details: Any) -> None:
        append_step_event(
            self._active_row,
            ledger=self._ledger,
            step_started=self._step_started,
            category=category,
            started=started,
            details=details,
        )

    def _trace_model_call(self, row, executor, request, answer, error, started, started_at, wire) -> None:
        record_model_trace_step(
            self,
            row=row,
            executor=executor,
            request=request,
            answer=answer,
            error=error,
            started=started,
            started_at=started_at,
            wire=wire,
        )

    def _vision_allowed(self) -> bool:
        return not self._ledger.has_secrets or getattr(self.engine, "masked_vision", False) is True

    def _read_browser(self, deadline: Deadline, read: Callable[[float], Any]):
        return read_browser_with_recovery(self, deadline, read)

    def _evict(self, key: str) -> None:
        if self._mode == "read-write" and self._store.writable:
            try:
                self._store.delete(key)
            except Exception:
                pass

    def _settle_pending_cache(self) -> None:
        settle_pending_cache(self)

    def _write_step_artifacts(self) -> None:
        write_session_artifacts(
            self.artifacts_dir,
            steps=self.steps,
            model_trace=self._model_trace,
            ledger=self._ledger,
        )

    def close(self) -> None:
        """Settle cache and close the resources this session owns exactly once."""
        close_session(self)

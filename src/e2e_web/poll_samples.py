"""Assertion polling loop, continuous-truth negation grace, and SampleHistory diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Any, Callable

from .errors import AssertionFailed, E2EError

MAX_VALUE_CHARS = 80
MAX_RUNS = 4
MAX_EVENT_DETAIL_CHARS = 512
NEGATION_GRACE = 1.0
_EARLY_READS = (0.02, 0.05)
_MIN_POLL_GAP = 0.01
_POLL_INTERVAL = 0.1


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


@dataclass
class _SampleRun:
    value: str
    count: int
    at_ms: int


class SampleHistory:
    """Fold consecutive poll readings in order and emit a compact redacted ``poll`` event."""

    def __init__(self, name: str, redact: Callable[[str], str] | None = None) -> None:
        self._name = name
        self._redact = redact or (lambda text: text)
        self._started = time.monotonic()
        self._runs: list[_SampleRun] = []
        self._reads = 0

    @property
    def reads(self) -> int:
        return self._reads

    def add(self, value: str) -> None:
        """Record one poll reading, redacting secrets before any truncation."""
        self._reads += 1
        safe = self._redact(str(value))
        if self._runs and self._runs[-1].value == safe:
            self._runs[-1].count += 1
            return
        at_ms = round((time.monotonic() - self._started) * 1000)
        self._runs.append(_SampleRun(value=safe, count=1, at_ms=at_ms))

    def detail(self) -> str:
        """Format folded runs as ``"<v1>" x3 -> at 410ms "<v2>"``."""
        if len(self._runs) <= MAX_RUNS:
            shown = self._runs
            skipped_middle = False
        else:
            shown = [self._runs[0], *self._runs[-(MAX_RUNS - 1):]]
            skipped_middle = True
        parts: list[str] = []
        for index, run in enumerate(shown):
            prefix = "… -> " if skipped_middle and index == 1 else ""
            timing = "" if index == 0 else f"at {run.at_ms}ms "
            suffix = f" x{run.count}" if run.count > 1 else ""
            parts.append(f"{prefix}{timing}{_clip(run.value, MAX_VALUE_CHARS)}{suffix}")
        return _clip(" -> ".join(parts), MAX_EVENT_DETAIL_CHARS)

    def emit(self, session: Any, status: str) -> None:
        """Record this poll history onto the session's active step."""
        payload: dict[str, Any] = {"name": self._name, "status": status, "count": self._reads}
        if (len(self._runs) > 1 or status != "passed") and self._runs:
            payload["detail"] = self.detail()
        session._event("poll", self._started, **payload)


def sleep_poll(session: Any, seconds: float) -> None:
    """Wait between assertion polls while pumping Playwright's event loop when available."""
    if seconds <= 0:
        return
    started = time.monotonic()
    page = getattr(session.engine, "page", None)
    wait = getattr(page, "wait_for_timeout", None)
    if callable(wait):
        try:
            if not page.is_closed():
                wait(max(1, seconds * 1000))
                remaining = seconds - (time.monotonic() - started)
                if remaining > 0.005:
                    time.sleep(remaining)
                return
        except Exception:
            pass
    time.sleep(max(0.0, seconds - (time.monotonic() - started)))


def format_mismatch(
    step_label: str,
    expected_label: str,
    observed: str,
    *,
    negated: bool,
    message: str | None = None,
) -> AssertionFailed:
    prefix = "not " if negated else ""
    heading = f"{message}: expect.{step_label} failed" if message else f"expect.{step_label} failed"
    return AssertionFailed(
        "ASSERTION_FAILED",
        f"{heading}\nexpected: {prefix}{expected_label}\nobserved: {observed}",
    )


def _negation_holds(holding_since: float | None, now: float, grace: float) -> bool:
    return holding_since is not None and (now - holding_since) + 1e-6 >= grace


def locator_poll_delay(elapsed: float) -> float:
    """Schedule early reads and then poll on a timeline measured from the first read."""
    earliest = elapsed + _MIN_POLL_GAP
    for read_at in _EARLY_READS:
        if read_at >= earliest:
            return read_at - elapsed
    next_read = math.ceil(earliest / _POLL_INTERVAL) * _POLL_INTERVAL
    return min(next_read - elapsed, _POLL_INTERVAL)


def _sleep_and_check_negation_end(
    session: Any,
    *,
    now: float,
    end_at: float,
    interval: float,
    remaining: float,
    negated: bool,
    holding_since: float | None,
    grace: float,
    last_read_duration: float,
    step_label: str,
    expected_label: str,
    last_observed: str,
    message: str | None,
) -> tuple[bool, float]:
    if negated and holding_since is not None and (end_at - now) <= last_read_duration + 0.02:
        if _negation_holds(holding_since, end_at, grace):
            sleep_poll(session, max(0.0, end_at - now))
            return True, time.monotonic()
    sleep_budget = max(0.0, end_at - time.monotonic()) if negated else remaining
    sleep_poll(session, min(interval, sleep_budget))
    read_at = time.monotonic()
    if negated and read_at >= end_at:
        if _negation_holds(holding_since, read_at, grace):
            return True, read_at
        raise format_mismatch(step_label, expected_label, last_observed, negated=negated, message=message)
    return False, read_at


def run_poll_loop(
    session: Any,
    *,
    step_label: str,
    expected_label: str,
    deadline: Any,
    interval: float | None,
    negated: bool,
    sample: Callable[[Any], tuple[bool | None, str]],
    history: SampleHistory | None = None,
    message: str | None = None,
    negation_grace: float = 0.0,
) -> None:
    """Poll ``sample`` until it matches (or its negation holds for ``negation_grace``)."""
    last_observed = "nothing"
    started = read_at = time.monotonic()
    initial_left = max(0.0, deadline.remaining())
    margin = min(0.025, initial_left * 0.15)
    end_at = deadline.end - margin
    grace = min(max(0.0, negation_grace), max(0.0, end_at - started)) if negated else 0.0
    holding_since: float | None = None
    last_read_duration = 0.0
    reads = 0
    while True:
        sample_start = time.monotonic()
        try:
            matched, last_observed = sample(deadline)
        except E2EError as exc:
            if exc.code == "STEP_TIMEOUT":
                if reads == 0:
                    raise
                if negated and _negation_holds(holding_since, min(time.monotonic(), end_at), grace):
                    return
                raise format_mismatch(step_label, expected_label, last_observed, negated=negated, message=message) from None
            raise
        reads += 1
        now = time.monotonic()
        last_read_duration = max(last_read_duration, now - sample_start)
        if history is not None:
            history.add(last_observed)
        deadline.check_cancelled()
        if not negated:
            if matched is True:
                deadline.remaining()
                return
        else:
            holding_since = (holding_since if holding_since is not None else read_at) if matched is False else None
            if _negation_holds(holding_since, min(now, end_at), grace):
                return
        remaining = _remaining_or_fail(
            deadline, holding_since=holding_since, end_at=end_at, grace=grace, negated=negated,
            step_label=step_label, expected_label=expected_label, last_observed=last_observed, message=message,
        )
        if remaining is None:
            return
        done, read_at = _sleep_and_check_negation_end(
            session, now=now, end_at=end_at, remaining=remaining, negated=negated,
            interval=locator_poll_delay(now - started) if interval is None else interval,
            holding_since=holding_since, grace=grace, last_read_duration=last_read_duration,
            step_label=step_label, expected_label=expected_label, last_observed=last_observed, message=message,
        )
        if done:
            deadline.check_cancelled()
            return


def _remaining_or_fail(
    deadline: Any,
    *,
    holding_since: float | None,
    end_at: float,
    grace: float,
    negated: bool,
    step_label: str,
    expected_label: str,
    last_observed: str,
    message: str | None,
) -> float | None:
    try:
        remaining = deadline.remaining()
    except E2EError as exc:
        if exc.code != "STEP_TIMEOUT":
            raise
        if negated and _negation_holds(holding_since, end_at, grace):
            return None
        raise format_mismatch(step_label, expected_label, last_observed, negated=negated, message=message) from None
    if remaining <= 0.015:
        if negated and _negation_holds(holding_since, end_at, grace):
            return None
        raise format_mismatch(step_label, expected_label, last_observed, negated=negated, message=message)
    return remaining


def poll_assertion(
    session: Any,
    *,
    api: str,
    expected_label: str,
    timeout: float,
    interval: float | None,
    negated: bool,
    soft: bool,
    sample: Callable[[Any], tuple[bool | None, str]],
    record_or_raise: Callable[[Any, AssertionFailed, bool], None],
    hold_step: bool = True,
    message: str | None = None,
    negation_grace: float = 0.0,
) -> None:
    """Execute one polled assertion step with ``SampleHistory`` event recording."""
    step_label = f"not.{api}" if negated else api
    history = SampleHistory(step_label, redact=session._ledger.redact_cut)
    try:
        if hold_step:
            # The poll adjudicates its deadline. Logging and returning after
            # a timer wakes must not reverse an already valid verdict.
            with session._step("verify", step_label, timeout, check_exit_deadline=False) as (_, deadline):
                status = "failed"
                try:
                    run_poll_loop(
                        session, step_label=step_label, expected_label=expected_label,
                        deadline=deadline, interval=interval, negated=negated, sample=sample,
                        history=history, message=message, negation_grace=negation_grace,
                    )
                    status = "passed"
                    session._confirm()
                finally:
                    history.emit(session, status)
        else:
            session._ensure_open()
            deadline = session._deadline(timeout)
            owner = session._budget_owner()
            owner._poll_depth += 1
            try:
                run_poll_loop(
                    session, step_label=step_label, expected_label=expected_label,
                    deadline=deadline, interval=interval, negated=negated, sample=sample,
                    history=history, message=message, negation_grace=negation_grace,
                )
            finally:
                owner._poll_depth -= 1
            with session._step("verify", step_label, max(0.05, timeout)):
                history.emit(session, "passed")
                session._confirm()
    except AssertionFailed as exc:
        record_or_raise(session, exc, soft)

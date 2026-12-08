"""Budget accounting, usage merging, and strict verdict validation for StepExecutor."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import time
from typing import Any, Literal

from .agent_support import BLOCKABLE_CODES
from .errors import E2EError, StepTimeout
from .session_trace import merge_usage_entry

RUNTIME_CODES = frozenset({"STEP_BUDGET_EXHAUSTED", "STEP_TIMEOUT", "CANCELLED"})


def usage_dict(usage: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract normalized token/cost metrics and metadata from an ExecutorModelCall or mapping."""
    if usage is None:
        return {}, {}
    raw = usage if isinstance(usage, Mapping) else {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "duration_ms": usage.duration_ms,
        "started_at": getattr(usage, "started_at", None),
        "provider": usage.provider,
        "model_id": usage.model_id,
        "estimated_cost_usd": usage.estimated_cost_usd,
        "reasoning": usage.reasoning,
    }
    numeric_map = {
        "input_tokens": "prompt_tokens",
        "output_tokens": "completion_tokens",
        "cache_read_tokens": "cached_prompt_tokens",
        "cache_write_tokens": "cache_write_tokens",
        "estimated_cost_usd": "estimated_cost_usd",
    }
    merged: dict[str, Any] = {}
    for src, dst in numeric_map.items():
        val = raw.get(src)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            merged[dst] = val
    if "prompt_tokens" in merged or "completion_tokens" in merged:
        merged["total_tokens"] = merged.get("prompt_tokens", 0) + merged.get("completion_tokens", 0)
    if "prompt_tokens" in merged:
        merged["peak_prompt_tokens"] = merged["prompt_tokens"]
    meta = {
        k: raw.get(k)
        for k in ("duration_ms", "started_at", "provider", "model_id", "reasoning")
        if raw.get(k) is not None
    }
    return merged, meta


class ExecutorBudgets:
    """Harness-enforced action, model-call, and deadline accounting with fail-closed hard-stop tracking."""

    def __init__(
        self,
        *,
        session: Any,
        row: Any,
        deadline: Any,
        max_actions: int,
        max_model_calls: int,
        kind: Literal["act", "assert"],
        stop_recording: Callable[[], None] | None = None,
    ) -> None:
        self._session = session
        self._row = row
        self._deadline = deadline
        self.max_actions = max_actions
        self.max_model_calls = max_model_calls
        self._kind = kind
        self._stop_recording = stop_recording
        self.hard_stop: E2EError | None = None
        self._vouched_codes: set[str] = set()

    def _note_hard_stop(self, exc: E2EError) -> E2EError:
        if self.hard_stop is None:
            self.hard_stop = exc
        if exc.code in RUNTIME_CODES:
            self._vouched_codes.add(exc.code)
        return exc

    def vouches(self, code: str | None) -> bool:
        """Return True when the harness itself already raised runtime code ``code``."""
        return isinstance(code, str) and code in self._vouched_codes

    def actions_used(self) -> int:
        return int(self._row.actions)

    def model_calls_used(self) -> int:
        return int(self._row.model_calls)

    def remaining_seconds(self) -> float:
        try:
            return float(self._deadline.remaining())
        except StepTimeout as exc:
            self._note_hard_stop(exc)
            return 0.0

    def _check_deadline(self) -> float:
        try:
            return float(self._deadline.remaining())
        except E2EError as exc:
            raise self._note_hard_stop(exc) from None

    def reserve_action(self, *, mutates: bool = True) -> None:
        if mutates and self._kind == "assert":
            raise E2EError("POLICY_DENIED", "assert steps may not perform mutating actions")
        self._check_deadline()
        if self._row.actions >= self.max_actions:
            raise self._note_hard_stop(
                E2EError("STEP_BUDGET_EXHAUSTED", f"action budget of {self.max_actions} exhausted")
            )
        self._row.actions += 1

    def record_model_call(self, usage: Any = None) -> None:
        """Record usage for an executor model call first, then enforce ``max_model_calls``."""
        self._check_deadline()
        started = time.monotonic()
        self._row.model_calls += 1
        merged, meta = usage_dict(usage)
        if merged:
            merge_usage_entry(self._row.model_usage, merged)
        reasoning = meta.get("reasoning")
        if isinstance(reasoning, str) and reasoning.strip():
            self._row.reasoning = self._session._ledger.redact_cut(reasoning)[:500]
        event_details: dict[str, Any] = {
            "source": meta.get("provider") or "step_executor",
            "model": meta.get("model_id") or "custom",
            "outcome": "received",
        }
        if isinstance(meta.get("duration_ms"), (int, float)):
            event_details["reported_duration_ms"] = round(meta["duration_ms"])
        if isinstance(meta.get("started_at"), str):
            event_details["started_at"] = meta["started_at"]
        self._session._event("model", started, **event_details)
        if self._row.model_calls > self.max_model_calls:
            raise self._note_hard_stop(
                E2EError("STEP_BUDGET_EXHAUSTED", f"model call budget of {self.max_model_calls} exhausted")
            )

    def run_tool(self, name: str, fn: Callable[[], Any], *, mutates: bool = False) -> Any:
        """Run one project tool under step accounting and deadline enforcement."""
        if not isinstance(name, str) or not name.strip():
            raise E2EError("INVALID_ARGUMENT", "tool name must be non-empty")
        if not callable(fn):
            raise E2EError("INVALID_ARGUMENT", "tool body must be callable")
        if mutates:
            self.reserve_action(mutates=True)
            if self._stop_recording is not None:
                self._stop_recording()
        else:
            self._check_deadline()
        started = time.monotonic()
        try:
            result = fn()
            self._session._event("tool", started, name=name, mutates=mutates, outcome="ok")
            return result
        except Exception as exc:
            self._session._event("tool", started, name=name, mutates=mutates, outcome=getattr(exc, "code", "error"))
            raise


def validate_verdict(
    verdict: Any,
    verdict_cls: type[Any],
    *,
    kind: Literal["act", "assert"],
    budgets: ExecutorBudgets | None = None,
) -> Any:
    """Validate a ``StepVerdict`` with strict summary, passed, and runtime-code vouching rules."""
    if not isinstance(verdict, verdict_cls):
        raise E2EError("MODEL_OUTPUT_INVALID", "StepExecutor.run_step must return a StepVerdict")
    if verdict.status not in {"passed", "failed", "blocked"}:
        raise E2EError("MODEL_OUTPUT_INVALID", f"invalid StepVerdict status: {verdict.status!r}")
    if not isinstance(verdict.summary, str) or not verdict.summary.strip():
        raise E2EError("MODEL_OUTPUT_INVALID", "StepVerdict requires a non-empty summary")
    if verdict.status == "passed" and verdict.error_code is not None:
        raise E2EError("MODEL_OUTPUT_INVALID", "passed StepVerdict must not specify an error_code")
    if verdict.error_code in RUNTIME_CODES and not (budgets is not None and budgets.vouches(verdict.error_code)):
        raise E2EError("MODEL_OUTPUT_INVALID", f"executor may not invent runtime code {verdict.error_code!r}")
    if verdict.status == "blocked":
        allowed = BLOCKABLE_CODES | (budgets._vouched_codes if budgets is not None else frozenset())
        if verdict.error_code not in allowed:
            raise E2EError(
                "MODEL_OUTPUT_INVALID",
                f"blocked verdict requires a blockable error_code, got {verdict.error_code!r}",
            )
    if verdict.status == "failed" and kind == "assert":
        if verdict.error_code not in {None, "ASSERTION_FAILED", "ASSERTION_INCONCLUSIVE"}:
            raise E2EError(
                "MODEL_OUTPUT_INVALID",
                f"failed assert verdict may only use ASSERTION_FAILED or ASSERTION_INCONCLUSIVE, got {verdict.error_code!r}",
            )
    return verdict

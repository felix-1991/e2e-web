"""Whole-step StepExecutor protocol, harness context, budgets, actions, and usage merging."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import re
import time
from typing import Any, Literal, Protocol

from ._utils import truncate_utf8
from .browser import BrowserEngine
from .errors import AssertionFailed, E2EError
from .executor_actions import ExecutorActions, WEB_EXECUTOR_VERBS
from .executor_budgets import ExecutorBudgets, RUNTIME_CODES, usage_dict as _usage_dict, validate_verdict
from .types import Executor, StepTurn, VisionMode

_SAFE_LABEL = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ExecutorStep:
    """Metadata describing the single ``act`` or ``assert`` step handed to a StepExecutor."""

    kind: Literal["act", "assert"]
    index: int
    instruction: str
    params: dict[str, Any] = field(default_factory=dict)
    secrets: tuple[dict[str, str], ...] = ()
    vision: VisionMode | None = None


@dataclass(frozen=True)
class ExecutorAttempt:
    """Per-session identity and scratch memory shared across steps of one WebSession."""

    test_id: str
    attempt_id: str
    index: int
    memory: dict[str, Any]
    cancelled: Callable[[], bool]
    title_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutorTargetInfo:
    """Target capabilities exposed to a StepExecutor."""

    name: str
    platform: str = "web"
    verbs: frozenset[str] = WEB_EXECUTOR_VERBS
    tap_modifiers: bool = True


@dataclass(frozen=True)
class ExecutorModelCall:
    """Optional usage and provenance reported for one model turn inside a StepExecutor."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    duration_ms: int | None = None
    provider: str | None = None
    model_id: str | None = None
    estimated_cost_usd: float | None = None
    reasoning: str | None = None
    started_at: str | None = None


@dataclass(frozen=True)
class ReplayedPrefix:
    """Summary of a partial cached replay handed off to a StepExecutor."""

    replayed_actions: tuple[str, ...]
    total_actions: int
    stop_reason: str
    uncertain_action: str | None = None


@dataclass(frozen=True)
class StepVerdict:
    """Ternary outcome returned by ``StepExecutor.run_step``."""

    status: Literal["passed", "failed", "blocked"]
    summary: str
    error_code: str | None = None


class StepExecutor(Protocol):
    """Whole-step executor socket: the harness owns observation, budgets, actions, and verdict mapping."""

    name: str

    def run_step(self, context: StepExecutorContext) -> StepVerdict:
        """Drive one ``act`` or ``assert`` step using ``context`` and return a ``StepVerdict``."""
        ...


def is_step_executor(value: Any) -> bool:
    """Structural check matching ``StepExecutor`` implementations."""
    if value is None:
        return False
    name = getattr(value, "name", None)
    return isinstance(name, str) and bool(name.strip()) and callable(getattr(value, "run_step", None))


def decision_model(session: Any, *, judgment: bool) -> Executor | None:
    """Resolve a decision model even when the configured executor owns whole steps."""
    configured = session.judge if judgment else session.executor
    candidates = []
    if is_step_executor(configured):
        if judgment:
            candidates.append(getattr(configured, "judge", None))
        candidates.append(getattr(configured, "model", None))
    candidates.append(configured)
    return next((value for value in candidates if callable(getattr(value, "complete", None))), None)


class StepExecutorContext:
    """Harness-owned execution context passed to ``StepExecutor.run_step``."""

    def __init__(
        self,
        *,
        session: Any,
        step: ExecutorStep,
        attempt: ExecutorAttempt,
        target: ExecutorTargetInfo,
        deadline: Any,
        row: Any,
        max_actions: int,
        max_model_calls: int,
        allowed_secrets: set[str],
        ledger_text: str,
        replayed_prefix: ReplayedPrefix | None = None,
        dispatch_action: Callable[[dict[str, Any], dict[str, Any] | None], Any] | None = None,
        stop_recording: Callable[[], None] | None = None,
        observe: Callable[[bool], dict[str, Any]] | None = None,
        provider_options: Mapping[str, Any] | None = None,
    ) -> None:
        self._session = session
        self._deadline = deadline
        self._row = row
        self._allowed_secrets = allowed_secrets
        self._latest_observation: dict[str, Any] | None = None
        self._recent_observations: deque[dict[str, Any]] = deque(maxlen=8)
        self._dispatch_action = dispatch_action
        self._stop_recording = stop_recording if stop_recording is not None else lambda: None
        self._observe = observe if observe is not None else lambda pixels: session._observe(deadline, fallback=pixels)
        self.step = step
        self.attempt = attempt
        self.target = target
        self._model_resolved = False
        self._cached_model: Executor | None = None
        self.provider_options: dict[str, Any] = dict(provider_options or {})
        self.replayed_prefix = replayed_prefix
        self.ledger = ledger_text
        self.agent_context = session._ledger.redact(session.config.context) or None
        self.budgets = ExecutorBudgets(
            session=session, row=row, deadline=deadline,
            max_actions=max_actions, max_model_calls=max_model_calls, kind=step.kind,
            stop_recording=self._stop_recording,
        )
        self.actions = ExecutorActions(self)

    @property
    def model(self) -> Executor | None:
        """Lazily resolve the session decision model on first access."""
        if not self._model_resolved:
            self._cached_model = decision_model(self._session, judgment=self.step.kind == "assert")
            self._model_resolved = True
        return self._cached_model

    def observe(self, *, tree: bool = False, pixels: bool = False) -> dict[str, Any]:
        """Capture a fresh redacted observation with optional node tree and masked pixels."""
        obs = self._observe(pixels)
        self._latest_observation = obs
        self._recent_observations.append(obs)
        result: dict[str, Any] = {
            "revision": obs.get("id", ""),
            "text": obs.get("tree", ""),
            "truncated": bool(obs.get("truncated", False)),
            "viewport": deepcopy(obs.get("viewport")),
            "url": obs.get("url", ""),
        }
        if obs.get("tree_unavailable"):
            result["tree_unavailable"] = True
        if obs.get("tab_count", 1) > 1:
            result["tabs"] = {"count": obs["tab_count"], "active": obs.get("active_tab", 1)}
        if tree:
            result["nodes"] = deepcopy(obs.get("nodes", []))
            result["frames"] = deepcopy(obs.get("frames", []))
        if pixels:
            if not isinstance(self._session.engine, BrowserEngine):
                result["pixels_withheld"] = "UNSUPPORTED_CAPABILITY"
                self._session._event("policy", time.monotonic(), event="vision.pixels", outcome="UNSUPPORTED_CAPABILITY")
            elif not self._session._vision_allowed():
                result["pixels_withheld"] = "MASKING_UNPROVEN"
                self._session._event("policy", time.monotonic(), event="vision.pixels", outcome="MASKING_UNPROVEN")
            else:
                png = self._session._read_browser(
                    self._deadline, lambda left: self._session.engine._vision_image(timeout=left),
                )
                result["pixels"] = png
        return result

    def read_style(self, target_id: str, properties: Sequence[str]) -> dict[str, str]:
        """Read allow-listed computed CSS properties for a node in the newest observation."""
        ref = self.actions._ref(target_id)
        engine = self._session._require_browser("read_style")
        return self._session._read_browser(
            self._deadline,
            lambda left: engine.read_style(ref, properties, timeout=left, strict=True),
        )

    def read(self, target_id: str, *, style: Sequence[str]) -> dict[str, dict[str, str]]:
        """Read allow-listed styles under the newest observation."""
        return {"style": self.read_style(target_id, style)}

    def attach_turns(self, turns: Sequence[StepTurn]) -> None:
        """Store the latest model turns with bounded, redacted calls and outcomes."""
        self._deadline.remaining()
        if isinstance(turns, (str, bytes)) or not isinstance(turns, Sequence):
            raise E2EError("INVALID_ARGUMENT", "attach_turns requires a sequence of StepTurn values")
        redacted = []
        redact = self._session._ledger.redact_cut
        for turn in turns[-12:]:
            if not isinstance(turn, StepTurn) or type(turn.index) is not int or turn.index < 1:
                raise E2EError("INVALID_ARGUMENT", "attach_turns requires StepTurn values with positive indices")
            if not isinstance(turn.outcome, str) or not isinstance(turn.calls, (tuple, list)):
                raise E2EError("INVALID_ARGUMENT", "StepTurn requires text calls and outcome")
            if not all(isinstance(call, str) for call in turn.calls[:8]):
                raise E2EError("INVALID_ARGUMENT", "StepTurn calls must be text")
            redacted.append(StepTurn(
                index=turn.index,
                calls=tuple(truncate_utf8(redact(call), 240) for call in turn.calls[:8]),
                outcome=truncate_utf8(redact(turn.outcome), 800),
            ))
        self._row.turns = redacted

    def attach_transcript(self, text: str) -> Path | None:
        """Persist a redacted executor transcript log when ``artifacts_dir`` is configured."""
        if not isinstance(text, str):
            raise E2EError("INVALID_ARGUMENT", "transcript must be a string")
        safe = self._session._ledger.redact_cut(text)
        self._session._event("transcript", time.monotonic(), bytes=len(safe.encode()))
        if not self._session.artifacts_dir:
            return None
        out = self._session.artifacts_dir / f"step-{self.step.index}-transcript.log"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(safe, encoding="utf-8")
        return out

    def attach_screenshot(self, png_bytes: bytes, label: str = "evidence") -> str | None:
        """Persist screenshot bytes under ``artifacts_dir/screenshots`` and record an event."""
        if not isinstance(png_bytes, (bytes, bytearray)):
            raise E2EError("INVALID_ARGUMENT", "attach_screenshot requires PNG bytes")
        safe_label = _SAFE_LABEL.sub("_", str(label)).strip("._")[:64] or "evidence"
        if not self._session.artifacts_dir:
            return None
        out = self._session.artifacts_dir / "screenshots" / f"step-{self.step.index}-{safe_label}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(bytes(png_bytes))
        self._session._event("screenshot", time.monotonic(), label=safe_label, path=str(out))
        return str(out)


def _validate_verdict(
    verdict: Any, *, kind: Literal["act", "assert"], budgets: ExecutorBudgets | None = None,
) -> StepVerdict:
    return validate_verdict(verdict, StepVerdict, kind=kind, budgets=budgets)


def _format_ledger(prior_steps: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    index = 0
    for item in prior_steps:
        if "notice" in item:
            lines.append(str(item["notice"]))
            continue
        index += 1
        status = item.get("status", "passed")
        explanation = f" — {item['explanation']}" if item.get("explanation") else ""
        lines.append(f"{index}. [{status}] {item['api']}: {item['instruction']}{explanation}")
    return "\n".join(lines)


def execute_step_callback(
    agent: Any,
    executor: StepExecutor,
    *,
    step: ExecutorStep,
    row: Any,
    deadline: Any,
    max_actions: int,
    max_model_calls: int,
    allowed_secrets: set[str],
    replayed_prefix: ReplayedPrefix | None = None,
    dispatch_action: Callable[[dict[str, Any], dict[str, Any] | None], Any] | None = None,
    stop_recording: Callable[[], None] | None = None,
    observe: Callable[[bool], dict[str, Any]] | None = None,
) -> str:
    session = agent._s
    attempt = ExecutorAttempt(
        test_id=session._identity["test"],
        attempt_id=session._attempt_id,
        index=session._cache_config.attempt,
        memory=session._executor_memory,
        cancelled=lambda: session._closed or session.cancellation.event.is_set(),
        title_path=(session._identity["test"],),
    )
    verbs = WEB_EXECUTOR_VERBS
    if not isinstance(session.engine, BrowserEngine):
        verbs = verbs - {"hit_test", "tap_at", "hover_at", "drag_at"}
    context = StepExecutorContext(
        session=session, step=step, attempt=attempt,
        target=ExecutorTargetInfo(name=session.engine.name, verbs=verbs),
        deadline=deadline, row=row,
        max_actions=max_actions, max_model_calls=max_model_calls,
        allowed_secrets=allowed_secrets, replayed_prefix=replayed_prefix,
        ledger_text=_format_ledger(agent._prior_steps()),
        dispatch_action=dispatch_action, stop_recording=stop_recording, observe=observe,
    )
    verdict = _validate_verdict(executor.run_step(context), kind=step.kind, budgets=context.budgets)
    if context.budgets.hard_stop is not None and verdict.status == "passed":
        raise context.budgets.hard_stop
    deadline.remaining()
    row.explanation = session._ledger.redact_cut(verdict.summary)
    if verdict.status == "blocked":
        raise E2EError(verdict.error_code or "AUTOMATION_BLOCKED", row.explanation)
    if verdict.status == "failed":
        if step.kind == "assert":
            raise AssertionFailed(verdict.error_code or "ASSERTION_FAILED", row.explanation)
        raise E2EError(verdict.error_code or "ACTION_FAILED", row.explanation)
    return row.explanation


def executor_step(
    session: Any,
    row: Any,
    params: dict[str, Any],
    allowed_secrets: set[str],
    *,
    kind: Literal["act", "assert"],
    vision: VisionMode | None = None,
) -> ExecutorStep:
    secrets = tuple(
        {"name": name, "purpose": session._ledger.secrets[name].purpose}
        for name in sorted(allowed_secrets)
    )
    return ExecutorStep(
        kind=kind, index=row.index, instruction=row.instruction, params=params, secrets=secrets, vision=vision,
    )


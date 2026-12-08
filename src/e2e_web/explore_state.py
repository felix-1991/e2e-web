"""State, bounds, progress events, and dataclasses for autonomous exploratory testing."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import time
from typing import Any, Literal
from uuid import uuid4

from .errors import E2EError

DEFAULT_EXPLORE_GOAL = "Explore the app and find bugs"
DEFAULT_CHANGE_GOAL = "Explore what this change affects and find bugs in it"

STEP_BOUNDS = (1, 100)
DEFAULT_MAX_STEPS = 8
DEFAULT_EXPLORE_TIMEOUT = 600.0
CONSECUTIVE_FAILURE_LIMIT = 3

MAX_GOAL_CHARS = 2_000
MAX_TITLE_CHARS = 200
MAX_INSTRUCTION_CHARS = 2_000
MAX_SUMMARY_CHARS = 4_000
MAX_DETAIL_CHARS = 2_000
MAX_REPRODUCTION_STEPS = 20
MAX_REPRODUCTION_CHARS = 500
MAX_PATH_CHARS = 2_048

ExploreEndReason = Literal["done", "step-budget", "time-budget", "consecutive-failures", "aborted", "skipped"]
ExploreFindingKind = Literal["issue", "warning"]
ExploreStepStatus = Literal["passed", "failed", "blocked", "timed-out", "exhausted"]


def clip_text(text: str, limit: int) -> str:
    """Trim and clip free text to at most ``limit`` characters."""
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)] + "…"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class ExploreBudgets:
    """Step count and wall-clock limits for one exploration run."""

    max_steps: int = DEFAULT_MAX_STEPS
    timeout: float = DEFAULT_EXPLORE_TIMEOUT


@dataclass(frozen=True)
class ExploreChange:
    """Git diff summary used to focus exploration on recent changes."""

    ref: str
    merge_base: str
    files: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    diff_excerpt: str = ""
    complete: bool = True


@dataclass(frozen=True)
class OpenedStep:
    """Lightweight descriptor emitted when an exploration charter begins."""

    index: int
    title: str
    instruction: str


@dataclass(frozen=True)
class ExploreFinding:
    """One product defect recorded during exploration."""

    id: str
    index: int
    step: int
    title: str
    kind: ExploreFindingKind
    severity: int
    expected: str
    actual: str
    reproduction: tuple[str, ...]
    reported_at: str
    path: str | None = None
    observation_revision: str | None = None
    screenshot: str | None = None


@dataclass(frozen=True)
class ExploreStep:
    """One executed exploration charter and its outcome."""

    index: int
    title: str
    instruction: str
    status: ExploreStepStatus
    started_at: str
    duration: float
    summary: str = ""
    error_code: str | None = None


@dataclass(frozen=True)
class ExploreResult:
    """Final snapshot returned by ``Agent.explore()``."""

    goal: str
    ended: ExploreEndReason
    summary: str
    steps: tuple[ExploreStep, ...]
    findings: tuple[ExploreFinding, ...]
    budgets: ExploreBudgets
    change: ExploreChange | None = None


@dataclass
class _OpenStep:
    index: int
    title: str
    instruction: str
    started_at: str
    started_monotonic: float


class ExploreState:
    """Mutable coordinator state shared by the planner, finding tool, and progress listeners."""

    def __init__(
        self,
        goal: str,
        budgets: ExploreBudgets,
        *,
        change: ExploreChange | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.goal = clip_text(goal, MAX_GOAL_CHARS)
        self.budgets = budgets
        self.change = change
        self._clock = clock or time.monotonic
        self.steps: list[ExploreStep] = []
        self.findings: list[ExploreFinding] = []
        self._ended: ExploreEndReason = "aborted"
        self._summary: str = ""
        self._open: _OpenStep | None = None
        self._listeners: list[Callable[[dict[str, Any]], None]] = []

    @property
    def ended(self) -> ExploreEndReason:
        return self._ended

    @property
    def summary(self) -> str:
        return self._summary

    @property
    def issues(self) -> tuple[ExploreFinding, ...]:
        """Return findings whose kind is ``'issue'``."""
        return tuple(finding for finding in self.findings if finding.kind == "issue")

    def consecutive_failures(self) -> int:
        """Count trailing non-productive failed/blocked steps, skipping exhausted and finding-producing steps."""
        productive = {finding.step for finding in self.findings}
        count = 0
        for step in reversed(self.steps):
            if step.status == "passed":
                break
            if step.status == "exhausted" or step.index in productive:
                continue
            count += 1
        return count

    def subscribe(self, listener: Callable[[dict[str, Any]], None]) -> None:
        """Register a non-blocking callback for exploration progress events."""
        self._listeners.append(listener)

    def _notify(self, event: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:
                self._listeners.remove(listener)

    def start(self) -> None:
        self._notify(
            {
                "phase": "started",
                "goal": self.goal,
                "budgets": {"max_steps": self.budgets.max_steps, "timeout": self.budgets.timeout},
            }
        )

    def planning(self, *, closing: bool = False) -> None:
        self._notify({"phase": "planning", "closing": closing})

    def begin_step(self, title: str, instruction: str) -> OpenedStep:
        if self._open is not None:
            raise E2EError("ACTION_FAILED", f"exploration step {self._open.index} is still open")
        self._open = _OpenStep(
            index=len(self.steps) + 1,
            title=clip_text(title, MAX_TITLE_CHARS),
            instruction=clip_text(instruction, MAX_INSTRUCTION_CHARS),
            started_at=_utc_now(),
            started_monotonic=self._clock(),
        )
        opened = OpenedStep(
            index=self._open.index,
            title=self._open.title,
            instruction=self._open.instruction,
        )
        self._notify({"phase": "step-started", "step": opened})
        return opened

    def end_step(
        self,
        status: ExploreStepStatus,
        *,
        summary: str = "",
        error_code: str | None = None,
    ) -> ExploreStep:
        if self._open is None:
            raise E2EError("ACTION_FAILED", "no exploration step is open")
        current = self._open
        self._open = None
        step = ExploreStep(
            index=current.index,
            title=current.title,
            instruction=current.instruction,
            status=status,
            started_at=current.started_at,
            duration=max(0.0, self._clock() - current.started_monotonic),
            summary=clip_text(summary, MAX_SUMMARY_CHARS) if summary else "",
            error_code=error_code,
        )
        self.steps.append(step)
        self._notify({"phase": "step-finished", "step": step})
        return step

    def add_finding(
        self,
        *,
        title: str,
        kind: ExploreFindingKind,
        severity: int,
        expected: str,
        actual: str,
        reproduction: Sequence[str],
        path: str | None = None,
        observation_revision: str | None = None,
        screenshot: str | None = None,
    ) -> ExploreFinding:
        step_index = self._open.index if self._open is not None else len(self.steps)
        steps = tuple(clip_text(item, MAX_REPRODUCTION_CHARS) for item in reproduction[:MAX_REPRODUCTION_STEPS] if item.strip())
        finding = ExploreFinding(
            id=uuid4().hex,
            index=len(self.findings),
            step=step_index,
            title=clip_text(title, MAX_TITLE_CHARS),
            kind=kind,
            severity=severity,
            expected=clip_text(expected, MAX_DETAIL_CHARS),
            actual=clip_text(actual, MAX_DETAIL_CHARS),
            reproduction=steps,
            reported_at=_utc_now(),
            path=clip_text(path, MAX_PATH_CHARS) if path else None,
            observation_revision=observation_revision,
            screenshot=screenshot,
        )
        self.findings.append(finding)
        self._notify({"phase": "finding", "finding": finding})
        return finding

    def finish(self, ended: ExploreEndReason, summary: str = "") -> ExploreResult:
        self._ended = ended
        self._summary = clip_text(summary, MAX_SUMMARY_CHARS) if summary else ""
        result = self.snapshot()
        self._notify({"phase": "finished", "result": result})
        return result

    def snapshot(self) -> ExploreResult:
        return ExploreResult(
            goal=self.goal,
            ended=self._ended,
            summary=self._summary,
            steps=tuple(self.steps),
            findings=tuple(self.findings),
            budgets=self.budgets,
            change=self.change,
        )

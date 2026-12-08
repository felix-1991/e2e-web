"""Autonomous exploratory testing: planner loop, finding tool, and charter execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from ._utils import Deadline, positive
from .agent_support import BLOCKABLE_CODES
from .errors import E2EError, StepTimeout
from .explore_change import format_change_context, read_explore_change
from .explore_plan import (
    CONTINUE_STEP,
    EXPLORE_RULES,
    FINDING_TOOL_NAME,
    PLAN_SCHEMA,
    SKIPPABLE_PLAN_SCHEMA,
    SURVEY_STEP,
    plan_next,
    repair_plan,
    signed_in_context,
)
from .explore_state import (
    CONSECUTIVE_FAILURE_LIMIT,
    DEFAULT_CHANGE_GOAL,
    DEFAULT_EXPLORE_GOAL,
    DEFAULT_EXPLORE_TIMEOUT,
    DEFAULT_MAX_STEPS,
    MAX_GOAL_CHARS,
    STEP_BOUNDS,
    ExploreBudgets,
    ExploreChange,
    ExploreEndReason,
    ExploreResult,
    ExploreState,
    ExploreStepStatus,
)
from .step_executor import decision_model, is_step_executor
from .tools import ToolContext
from .types import Tool, VisionMode

__all__ = [
    "EXPLORE_RULES",
    "FINDING_SCHEMA",
    "FINDING_TOOL_NAME",
    "PLAN_SCHEMA",
    "SKIPPABLE_PLAN_SCHEMA",
    "create_finding_tool",
    "plan_next",
    "repair_plan",
    "run_explore",
]

_PLANNER_SHORTCOMINGS = frozenset({"MODEL_OUTPUT_INVALID", "ASSERTION_INCONCLUSIVE"})

FINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["title", "kind", "severity", "expected", "actual", "reproduction"],
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "minLength": 4, "maxLength": 200},
        "kind": {"type": "string", "enum": ["issue", "warning"]},
        "severity": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        "expected": {"type": "string", "minLength": 1, "maxLength": 2000},
        "actual": {"type": "string", "minLength": 1, "maxLength": 2000},
        "reproduction": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "items": {"type": "string", "minLength": 1, "maxLength": 500},
        },
    },
}


def create_finding_tool(state: ExploreState) -> Tool:
    """Create the read-only ``report_finding`` harness tool bound to ``state``."""
    reported = [0]

    def handle(arguments: dict[str, Any], context: ToolContext | None = None) -> str:
        reported[0] += 1
        path: str | None = None
        observation_revision: str | None = None
        screenshot: str | None = None
        if context is not None:
            try:
                obs = context.observe(pixels=True)
                path = obs.get("url") or obs.get("path")
                raw_rev = obs.get("revision")
                observation_revision = str(raw_rev) if raw_rev is not None else None
                pixels = obs.get("pixels")
                if pixels:
                    screenshot = context.attach_screenshot(pixels, f"finding-{reported[0]}")
            except Exception:
                pass
        finding = state.add_finding(
            title=arguments["title"],
            kind=arguments["kind"],
            severity=arguments["severity"],
            expected=arguments["expected"],
            actual=arguments["actual"],
            reproduction=arguments["reproduction"],
            path=path,
            observation_revision=observation_revision,
            screenshot=screenshot,
        )
        return (
            f"Finding {finding.index + 1} recorded ({finding.kind}, severity {finding.severity}): "
            f"{finding.title}. Do not report it again; continue the charter or conclude the step."
        )

    return Tool(
        name=FINDING_TOOL_NAME,
        description=(
            "Report one product defect evidenced on the current screen: expected behavior, "
            "observed screen state, severity (1-5), and concise reproduction steps."
        ),
        schema=FINDING_SCHEMA,
        handler=handle,
        mutates=False,
    )


def _safe_remaining(deadline: Deadline) -> float:
    try:
        return max(0.0, deadline.remaining())
    except StepTimeout:
        return 0.0


def _time_bounds(timeout: float) -> tuple[float, float, float, float]:
    """Return ``(finish_reserve, min_step, min_plan_timeout, plan_timeout)`` in seconds."""
    if timeout >= 180.0:
        return (60.0, 45.0, 30.0, 90.0)
    return (
        min(60.0, timeout * 0.15),
        min(45.0, timeout * 0.15),
        min(30.0, max(0.05, timeout * 0.1)),
        min(90.0, max(5.0, timeout * 0.5)),
    )


def _validate_explore_options(
    goal: str | None,
    *,
    max_steps: int,
    timeout: float,
    changed_since: str | None,
    cwd: str | Path | None,
    redact: Callable[[str], str],
) -> tuple[str, ExploreBudgets, ExploreChange | None]:
    if type(max_steps) is not int or not STEP_BOUNDS[0] <= max_steps <= STEP_BOUNDS[1]:
        raise E2EError("INVALID_ARGUMENT", f"max_steps must be an integer between {STEP_BOUNDS[0]} and {STEP_BOUNDS[1]}")
    positive(timeout, "explore timeout")
    change = read_explore_change(changed_since, cwd=cwd, redact=redact) if changed_since is not None else None
    if goal is None:
        chosen_goal = DEFAULT_CHANGE_GOAL if change is not None else DEFAULT_EXPLORE_GOAL
    elif not isinstance(goal, str) or not goal.strip():
        raise E2EError("INVALID_ARGUMENT", "explore goal must be a non-empty string")
    else:
        chosen_goal = redact(goal.strip())
        if len(chosen_goal) > MAX_GOAL_CHARS:
            raise E2EError("INVALID_ARGUMENT", f"explore goal exceeds {MAX_GOAL_CHARS} characters")
    return chosen_goal, ExploreBudgets(max_steps=max_steps, timeout=float(timeout)), change


def _default_closing_summary(state: ExploreState, ended: ExploreEndReason) -> str:
    return f"Exploration ended ({ended}) after {len(state.steps)} step(s) with {len(state.findings)} finding(s)."


def _step_params(state: ExploreState, credentials: Mapping[str, Any] | None) -> dict[str, Any] | None:
    params: dict[str, Any] = {}
    if state.findings:
        params["reportedFindings"] = [finding.title for finding in state.findings]
    if credentials:
        params["credentials"] = dict(credentials)
    return params or None


def _step_status(exc: E2EError) -> ExploreStepStatus:
    if isinstance(exc, StepTimeout) or exc.code in {"STEP_BUDGET_EXHAUSTED", "STEP_TIMEOUT"}:
        return "exhausted"
    if exc.code == "CANCELLED" or exc.code in BLOCKABLE_CODES:
        return "blocked"
    return "failed"


def _must_finish(
    state: ExploreState,
    remaining: float,
    finish_reserve: float,
    min_step: float,
) -> tuple[ExploreEndReason, str] | None:
    if len(state.steps) >= state.budgets.max_steps:
        return ("step-budget", f"the step limit of {state.budgets.max_steps} is reached")
    streak = state.consecutive_failures()
    if streak >= CONSECUTIVE_FAILURE_LIMIT:
        return ("consecutive-failures", f"{streak} steps failed in a row without a finding; exploration is stuck")
    if remaining < finish_reserve + min_step:
        return ("time-budget", "the time budget is nearly spent")
    return None


def _execute_charter(
    agent: Any,
    state: ExploreState,
    title: str,
    instruction: str,
    budget: float,
    *,
    credentials: Mapping[str, Any] | None,
    max_actions: int | None,
    max_model_calls: int | None,
    vision: VisionMode | None,
) -> None:
    opened = state.begin_step(title, instruction)
    params = _step_params(state, credentials)
    try:
        result = agent.act(
            opened.instruction,
            params=params,
            timeout=budget,
            max_actions=max_actions,
            max_model_calls=max_model_calls,
            cache=False,
            vision=vision,
        )
        state.end_step("passed", summary=result.summary)
    except E2EError as exc:
        state.end_step(_step_status(exc), summary=str(exc), error_code=exc.code)
        if exc.code == "CANCELLED":
            raise


def _request_plan(
    agent: Any,
    state: ExploreState,
    deadline: Deadline,
    *,
    stop: tuple[ExploreEndReason, str] | None,
    skippable: bool,
    min_plan_timeout: float,
    plan_timeout: float,
    accounts: Sequence[dict[str, str]] | None,
    signed_in_session: str | None,
    vision: VisionMode | None,
) -> dict[str, Any]:
    remaining = _safe_remaining(deadline)
    budget = max(min_plan_timeout, min(plan_timeout, remaining))
    return plan_next(
        agent,
        state,
        remaining,
        budget,
        closing=stop is not None,
        reason=stop[1] if stop is not None else None,
        skippable=skippable,
        accounts=accounts,
        signed_in_session=signed_in_session,
        vision=vision,
    )


def _run_explore_loop(
    agent: Any,
    state: ExploreState,
    deadline: Deadline,
    *,
    step_timeout: float,
    change_skippable: bool,
    credentials: Mapping[str, Any] | None,
    accounts: Sequence[dict[str, str]] | None,
    signed_in_session: str | None,
    max_actions: int | None,
    max_model_calls: int | None,
    vision: VisionMode | None,
) -> ExploreResult:
    finish_reserve, min_step, min_plan_timeout, plan_timeout = _time_bounds(state.budgets.timeout)
    planner_failures = 0
    while True:
        remaining = _safe_remaining(deadline)
        stop = _must_finish(state, remaining, finish_reserve, min_step)
        if stop is not None and remaining < min_plan_timeout:
            return state.finish(stop[0], _default_closing_summary(state, stop[0]))
        try:
            decision = _request_plan(
                agent, state, deadline, stop=stop,
                skippable=change_skippable and not state.steps and stop is None,
                min_plan_timeout=min_plan_timeout, plan_timeout=plan_timeout,
                accounts=accounts, signed_in_session=signed_in_session, vision=vision,
            )
            planner_failures = 0
        except E2EError as exc:
            if isinstance(exc, StepTimeout):
                ended: ExploreEndReason = stop[0] if stop is not None else "time-budget"
                return state.finish(ended, _default_closing_summary(state, ended))
            if exc.code not in _PLANNER_SHORTCOMINGS:
                raise
            if stop is not None:
                return state.finish(stop[0], _default_closing_summary(state, stop[0]))
            planner_failures += 1
            if planner_failures > 1:
                return state.finish("aborted", _default_closing_summary(state, "aborted"))
            decision = SURVEY_STEP if not state.steps else CONTINUE_STEP
        if decision["kind"] == "done":
            return state.finish(stop[0] if stop is not None else "done", decision["summary"])
        if decision["kind"] == "skip":
            return state.finish("skipped", decision["summary"])
        if stop is not None:
            return state.finish(stop[0], _default_closing_summary(state, stop[0]))
        room = _safe_remaining(deadline) - finish_reserve
        if room < min_step:
            return state.finish("time-budget", _default_closing_summary(state, "time-budget"))
        _execute_charter(
            agent, state, decision["title"], decision["instruction"], min(step_timeout, room),
            credentials=credentials, max_actions=max_actions, max_model_calls=max_model_calls, vision=vision,
        )


def _merge_explore_context(base_context: str, change: ExploreChange | None, signed_in_session: str | None) -> str:
    parts = [base_context.strip(), EXPLORE_RULES]
    if signed_in_session:
        parts.append(signed_in_context(signed_in_session))
    change_block = format_change_context(change)
    if change_block:
        parts.append(change_block)
    return "\n\n".join(part for part in parts if part)


def run_explore(
    agent: Any,
    goal: str | None = None,
    *,
    max_steps: int = DEFAULT_MAX_STEPS,
    timeout: float = DEFAULT_EXPLORE_TIMEOUT,
    step_timeout: float = 240.0,
    max_actions: int | None = None,
    max_model_calls: int | None = None,
    changed_since: str | None = None,
    cwd: str | Path | None = None,
    vision: VisionMode | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    credentials: Mapping[str, Any] | None = None,
    accounts: Sequence[dict[str, str]] | None = None,
    signed_in_session: str | None = None,
) -> ExploreResult:
    """Run an autonomous exploratory session: plan charters, execute via ``act``, and record findings."""
    session = agent._s
    session._ensure_open()
    if FINDING_TOOL_NAME in session.tools:
        raise E2EError("INVALID_ARGUMENT", f"tool name {FINDING_TOOL_NAME!r} is reserved for explore()")
    redact = session._ledger.redact_fragments
    chosen_goal, budgets, change = _validate_explore_options(
        goal, max_steps=max_steps, timeout=timeout, changed_since=changed_since, cwd=cwd, redact=redact,
    )
    positive(step_timeout, "step_timeout")
    state = ExploreState(chosen_goal, budgets, change=change)
    if on_progress is not None:
        state.subscribe(on_progress)

    previous_config = session.config
    previous_executor = session.executor
    swapped_executor = decision_model(session, judgment=False) if is_step_executor(previous_executor) else None
    merged_context = _merge_explore_context(previous_config.context, change, signed_in_session)
    deadline = session._deadline(budgets.timeout)
    session.tools[FINDING_TOOL_NAME] = create_finding_tool(state)
    session.config = replace(previous_config, context=merged_context)
    if swapped_executor is not None:
        session.executor = swapped_executor
    state.start()
    try:
        return _run_explore_loop(
            agent, state, deadline, step_timeout=step_timeout,
            change_skippable=bool(change is not None and change.complete and goal is None),
            credentials=credentials, accounts=accounts, signed_in_session=signed_in_session,
            max_actions=max_actions, max_model_calls=max_model_calls, vision=vision,
        )
    finally:
        session.tools.pop(FINDING_TOOL_NAME, None)
        session.config = previous_config
        session.executor = previous_executor

"""Connect a whole-step executor to the shared act trace and replay pipeline."""

from __future__ import annotations

from typing import Any

from .agent_live_trace import finalize_live_action, record_cache_arrival
from .agent_replay import ActState
from .agent_support import FOCUS_ONLY_KEYS
from .errors import E2EError
from .step_executor import ReplayedPrefix, StepExecutor, execute_step_callback, executor_step


def _replayed_prefix(state: ActState) -> ReplayedPrefix | None:
    cache = state.row.cache
    if cache.get("mode") != "handoff":
        return None
    actions = (
        item["action"]["op"]
        for item in state.history
        if item.get("source") == "replay" and item.get("dispatched", True)
    )
    return ReplayedPrefix(
        replayed_actions=tuple(actions),
        total_actions=cache["total_actions"],
        stop_reason=cache["reason"],
        uncertain_action=cache.get("uncertain_action"),
    )


class ExecutorAct:
    """Track live actions after a cache miss or partial replay."""

    def __init__(self, agent: Any, state: ActState, constants: dict[str, Any]) -> None:
        self.agent = agent
        self.state = state
        self.constants = constants
        self.arrivals = list(state.prefix_arrivals)
        self.previous_url = state.prefix_view["url"]
        self._last_observed_action_at: float | None = None

    def observe(self, pixels: bool) -> dict[str, Any]:
        """Wait for the preceding action's visible effect before returning evidence."""
        state = self.state
        if (state.after_action is None or state.last_op in {"resize_viewport", "switch_tab", "close_tab"}
                or state.last_action_at == self._last_observed_action_at):
            return self.agent._s._observe(state.deadline, fallback=pixels)
        view = self.agent._observe_after_action(
            state.deadline, state.after_action, fallback=pixels, op=state.last_op,
            focus_key=bool(FOCUS_ONLY_KEYS.fullmatch((state.last_key or "").strip())),
            committed_at=state.last_action_at,
        )
        self._last_observed_action_at = state.last_action_at
        return view

    def stop_recording(self) -> None:
        self.state.cacheable = False
        if self.state.end_mismatch_heal is not None:
            self.state.handoff_repaired = True

    def dispatch(self, action: dict[str, Any], observation: dict[str, Any] | None) -> Any:
        agent, state = self.agent, self.state
        sent = state.row.actions
        if sent >= state.actions_limit:
            raise E2EError("STEP_BUDGET_EXHAUSTED", "action budget exhausted")
        if observation is None or not any(
            action.get(key, {}).get("by") == "ref" for key in ("target", "to", "container")
        ):
            observation = agent._s._observe(state.deadline)
        agent._last_observation = observation
        self.previous_url, origin, route, recorded_url = record_cache_arrival(
            agent, state, action, tool=None, mutates=True, record_arrivals=self.arrivals,
            previous_record_url=self.previous_url,
        )
        try:
            result, one_time_code = agent._dispatch(
                action, state.row, state.deadline, "executor", state.allowed_secrets,
            )
        except Exception:
            if state.row.actions != sent:
                self.stop_recording()
            raise
        finalize_live_action(
            agent, state, action, tool=None, mutates=True, one_time_code=one_time_code,
            action_origin=origin, action_route=route, recorded_url=recorded_url,
            result=result, constants=self.constants,
        )
        return result


def run_executor_act(
    agent: Any, executor: StepExecutor, state: ActState, *, constants: dict[str, Any],
) -> list[dict[str, Any]]:
    """Invoke the executor with the same budgets and pending trace as a built-in act."""
    live = ExecutorAct(agent, state, constants)
    step = executor_step(agent._s, state.row, state.params, state.allowed_secrets, kind="act")
    state.summary = execute_step_callback(
        agent, executor, step=step, row=state.row, deadline=state.deadline,
        max_actions=state.actions_limit, max_model_calls=state.model_limit,
        allowed_secrets=state.allowed_secrets, replayed_prefix=_replayed_prefix(state),
        dispatch_action=live.dispatch, stop_recording=live.stop_recording, observe=live.observe,
    )
    return live.arrivals

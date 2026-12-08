"""Live-loop decision validation, wind-down, loop guards, and sequence dispatch for Agent.act."""

from __future__ import annotations

from collections import Counter, deque
from typing import Any

from ._utils import digest
from .actions import TAB_OPS, VISUAL_OPS, press_sequence
from .agent_replay import ActState
from .errors import AssertionFailed, E2EError
from .models import _MAX_BATCH_ACTIONS


def _compute_wind_down(state: ActState, *, queue: deque[Any], force_finish: bool) -> tuple[str | None, bool]:
    turns_left = state.model_limit - state.row.model_calls
    time_left = state.deadline.remaining()
    if state.single_action and state.consumed_replay and state.row.actions >= state.actions_limit:
        return "Check the outcome of the action that already ran and conclude.", True
    if not state.single_action and state.row.model_calls > 0:
        low_clock = time_left < min(3.0, state.step_timeout / 10)
        if force_finish or (not queue and (turns_left <= 2 or low_clock)):
            return 'Conclude from the current evidence with {"done":true,"summary":"..."} or {"blocked":"..."}.', True
        if turns_left <= 5 or time_left < min(60.0, state.step_timeout / 4):
            return f"Budget running low ({turns_left} model turn(s), {int(time_left)}s left).", False
    return None, False


def _validate_decision(
    agent: Any,
    state: ActState,
    answer: dict[str, Any],
    queue: deque[Any],
) -> tuple[dict[str, Any] | None, Any]:
    s = agent._s
    if set(answer) == {"actions"}:
        batch = answer["actions"]
        if state.single_action or not isinstance(batch, list) or not 1 <= len(batch) <= _MAX_BATCH_ACTIONS:
            raise E2EError("MODEL_OUTPUT_INVALID", "an action batch must contain 1 to 8 actions")
        actions = [agent._validate_model_action(raw) for raw in batch]
        batch_amount = sum(
            len(press_sequence(item))
            for item in actions
            if item["op"] not in {"observe", "screenshot"} and (item["op"] != "tool" or s.tools[item["name"]].mutates)
        )
        if state.row.actions + batch_amount > state.actions_limit:
            raise E2EError("STEP_BUDGET_EXHAUSTED", "action batch exceeds the remaining action budget")
        action, *tail = actions
        queue.extend(tail)
        return action, agent._last_observation
    if set(answer) == {"action"}:
        action = agent._validate_model_action(answer["action"])
        if state.single_action and action.get("times", 1) > 1:
            raise E2EError("MODEL_OUTPUT_INVALID", "act_once allows only one key press")
        return action, None
    if answer.get("done") is True and set(answer) <= {"done", "summary"} and isinstance(answer.get("summary", ""), str):
        if state.single_action and not state.consumed_replay:
            raise E2EError("MODEL_OUTPUT_INVALID", "act_once needs an action before completion")
        return None, None
    if set(answer) == {"failed"} and isinstance(answer["failed"], str) and answer["failed"]:
        return None, None
    if (
        set(answer) <= {"blocked", "error_code"}
        and isinstance(answer.get("blocked"), str)
        and answer["blocked"]
        and ("error_code" not in answer or isinstance(answer["error_code"], str))
    ):
        return None, None
    raise E2EError("MODEL_OUTPUT_INVALID", "return exactly one action, done with optional string summary, or blocked reason")


def _next_model_turn(
    agent: Any,
    state: ActState,
    *,
    queue: deque[dict[str, Any]],
    batch_observation: Any,
    initial_observation: Any,
    capture_requested: bool,
    wind_down: str | None,
    force_conclude: bool,
) -> tuple[dict[str, Any] | None, Any]:
    s = agent._s
    if queue and not force_conclude:
        view = (
            agent._observe_after_action(state.deadline, state.after_action, fallback=bool(state.vision), op=state.last_op)
            if state.after_action and agent._hook_scope[2]
            else s._observe(state.deadline, fallback=bool(state.vision))
        )
        agent._flush_hooks(state.deadline)
        pending = agent._rebase_batch_action(queue.popleft(), batch_observation, view)
        if pending is None or view.get("dialogs") or view.get("downloads"):
            queue.clear()
            state.after_action = None
            state.history.append({"notice": "The page changed during the action batch. Review the current screen."})
            return None, view
        agent._last_observation = view
        return {"action": pending}, None
    answer = agent._ask(
        "act",
        state.instruction,
        state.params,
        state.row,
        state.deadline,
        state.model_limit,
        history=state.history,
        vision=state.vision,
        single_action=state.single_action,
        capture_requested=capture_requested,
        after_action=state.after_action,
        after_op=state.last_op,
        after_key=state.last_key,
        observation=initial_observation,
        wind_down=wind_down,
        force_conclude=force_conclude,
    )
    return answer, None


def _handle_screenshot_request(agent: Any, state: ActState, *, screenshot_corrected: bool) -> tuple[bool, bool]:
    s = agent._s
    if not s._vision_allowed():
        raise E2EError("POLICY_DENIED", "screenshots disabled while secrets are registered on an engine without masking")
    if state.vision != "on_demand":
        message = (
            "Use the attached image and current visual.id when available."
            if state.vision
            else "Use a node ref from the latest text observation."
        )
        if screenshot_corrected:
            raise E2EError("MODEL_OUTPUT_INVALID", f"Repeated unavailable screenshot request. {message}")
        feedback = (
            f"Screenshot requests are unavailable in this step. {message} "
            "Return blocked with a reason if the target cannot be located."
        )
        state.history.append({"error": {"code": "MODEL_OUTPUT_INVALID", "message": feedback}, "dispatched": False})
        return False, True
    state.history.append({"notice": "Viewport screenshot attached to the next observation."})
    return True, screenshot_corrected


def _check_repeated_satisfied_fill(agent: Any, state: ActState, action: dict[str, Any], last_fill: Any, warned_fill: bool):
    target = action.get("target", {})
    if action["op"] != "fill" or target.get("by") != "ref" or target["observation"] != agent._last_observation.get("id"):
        return None, False, warned_fill
    fill = (target["value"], action["value"])
    if fill != last_fill:
        return fill, False, warned_fill
    node = next((n for n in agent._last_observation.get("nodes", []) if n.get("id") == target["value"]), {})
    if node.get("editable") and node.get("value") == action["value"] and node.get("value_exact") is True:
        if warned_fill:
            raise E2EError("STEP_NO_CONCLUSION", "repeated fill on an already satisfied input")
        state.history.append(
            {"notice": "Input already has the requested value. Check the candidates or proceed.", "dispatched": False}
        )
        state.after_action = agent._last_observation
        return fill, True, True
    return fill, False, warned_fill


def _action_loop_keys(agent: Any, action: dict[str, Any]) -> tuple[str, str]:
    stable_action = dict(action)
    for ref_field in ("target", "to", "container"):
        if (target := action.get(ref_field)) and target["by"] == "ref":
            stable_action[ref_field] = {k: v for k, v in target.items() if k != "observation"}
    keyboard_state = [
        (node.get("id"), node.get("focused"), node.get("active_descendant"), node.get("selection"))
        for node in agent._last_observation.get("nodes", [])
        if node.get("focused") or node.get("active_descendant") or node.get("selection")
    ]
    return digest(stable_action), digest((agent._observation_shape(agent._last_observation, scroll=True), keyboard_state))


def _append_action_history(agent: Any, state: ActState, action: dict[str, Any], result: Any, *, one_time_code: bool) -> None:
    s = agent._s
    history_action = dict(action, value="<masked>") if one_time_code else action
    entry: dict[str, Any] = {"action": history_action, "result": result}
    target = action.get("target", {})
    if target.get("by") == "ref" and not one_time_code and action["op"] != "fill_secret":
        node = next((n for n in agent._last_observation.get("nodes", []) if n.get("id") == target["value"]), None)
        if node:
            entry["observed_target"] = {
                "role": node.get("role"),
                "name": s._ledger.redact_cut(node.get("name", ""))[:160],
            }
    state.history.append(entry)


def _dispatch_live_sequence(
    agent: Any,
    state: ActState,
    *,
    action: dict[str, Any],
    sequence: list[dict[str, Any]],
    marker: str,
    screen: str,
    failures: int,
    failed_actions: Counter,
    queue: deque[dict[str, Any]],
    constants: dict[str, Any],
) -> tuple[bool, Any, bool, int]:
    s = agent._s
    sent, one_time_code, result = 0, False, None
    try:
        for item in sequence:
            result, one_time_code = agent._dispatch(
                item, state.row, state.deadline, "model", state.allowed_secrets,
                mask_value=one_time_code, record_relative=state.cacheable,
            )
            sent += 1
        return True, result, one_time_code, 0
    except E2EError as exc:
        queue.clear()
        if getattr(exc, "_from_hook", False):
            raise
        fresh_decision = exc.code == "NODE_STALE" and exc.details == "cdp-recovered"
        retryable = exc.code in constants["recoverable_action_codes"] and not sent and (not state.single_action or fresh_decision)
        if not retryable:
            raise
        failures += 1
        failed_actions[marker, screen] += 1
        if failures >= constants["max_action_failures"] or failed_actions[marker, screen] >= constants["max_same_action_failures"]:
            raise
        state.cacheable = False
        state.after_action = None
        failure: dict[str, Any] = {"error": {"code": exc.code, "message": s._ledger.redact(str(exc))[:512]}}
        if exc.code == "ACTION_MAY_HAVE_COMMITTED":
            failure["action"] = {k: action[k] for k in ("op", "target", "to", "container") if k in action}
            failure["notice"] = "The action may already have taken effect. Check the screen before repeating it."
        else:
            failure["dispatched"] = False
            if failures == 3:
                failure["notice"] = "Multiple actions have failed in a row. Try a different approach or report what blocks progress."
        state.history.append(failure)
        return False, None, False, failures


def _interpret_live_answer(
    agent: Any,
    state: ActState,
    answer: dict[str, Any],
    *,
    queue: deque[dict[str, Any]],
    force_conclude: bool,
    forced_turns: int,
    screenshot_corrected: bool,
    refusals: int,
    constants: dict[str, Any],
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None, int]:
    """Validate and classify a model decision; return (status, action, batch_obs, refusals)."""
    s = agent._s
    if set(answer) == {"continue_text"} and isinstance(answer["continue_text"], str):
        if forced_turns >= 2:
            raise E2EError("STEP_NO_CONCLUSION", "the model did not return a conclusion")
        state.history.append({"notice": "Use a supplied tool or return a JSON conclusion."})
        return "continue", None, None, refusals
    if force_conclude and ("action" in answer or "actions" in answer):
        if screenshot_corrected and answer.get("action") == {"op": "screenshot"}:
            raise E2EError("MODEL_OUTPUT_INVALID", "repeated unavailable screenshot request")
        queue.clear()
        state.history.append({"notice": "The action was not dispatched. Conclude from the current evidence.", "dispatched": False})
        if forced_turns >= 2 or state.row.model_calls >= state.model_limit:
            raise E2EError("STEP_NO_CONCLUSION", "the model did not conclude within the remaining turns")
        return "continue", None, None, refusals
    try:
        action, new_batch_obs = _validate_decision(agent, state, answer, queue)
    except E2EError as exc:
        if exc.code == "STEP_BUDGET_EXHAUSTED":
            raise
        queue.clear()
        refusals += 1
        if refusals >= 3:
            raise
        state.history.append({"error": {"code": exc.code, "message": s._ledger.redact(str(exc))[:512]}, "dispatched": False})
        return "continue", None, None, refusals
    if answer.get("failed"):
        raise AssertionFailed("ASSERTION_FAILED", str(answer["failed"]))
    if answer.get("blocked"):
        requested_code = answer.get("error_code")
        code = requested_code if requested_code in constants["blockable_codes"] else "AUTOMATION_UNSUPPORTED"
        raise E2EError(code, str(answer["blocked"]))
    if answer.get("done") is True:
        if s._recover_browser(state.deadline):
            state.history.append({"notice": "Browser reconnected. Check the current outcome before completing."})
            return "continue", None, new_batch_obs, 0
        state.summary = s._ledger.redact_cut(str(answer.get("summary", "step completed")))[:1000]
        return "done", None, new_batch_obs, 0
    return "act", action, new_batch_obs, 0


def _check_loop_guard(
    agent: Any,
    state: ActState,
    loop: Any,
    action: dict[str, Any],
    *,
    queue: deque[dict[str, Any]],
    constants: dict[str, Any],
) -> tuple[str | None, str | None, bool, bool]:
    marker, screen = _action_loop_keys(agent, action)
    try:
        warning = loop.check(action["op"], marker, screen)
    except E2EError as exc:
        if exc.code != "STEP_NO_CONCLUSION" or state.single_action or state.row.model_calls >= state.model_limit:
            raise
        queue.clear()
        state.history.append({"notice": str(exc), "dispatched": False})
        return None, None, True, True
    if action["op"] in constants["waiting_ops"] | VISUAL_OPS | TAB_OPS | {"navigate", "back", "forward", "reload", "tool"}:
        queue.clear()
    if warning:
        state.history.append({"notice": warning})
    return marker, screen, False, False

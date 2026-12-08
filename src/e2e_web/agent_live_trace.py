"""Shared live action trace accounting for both agent execution paths."""

from __future__ import annotations

import time
from typing import Any

from .actions import TAB_OPS, VISUAL_OPS
from .agent_loop import _append_action_history
from .agent_recording import compute_recorded_navigate_url, record_live_action
from .agent_replay import ActState
from .cache import complete_view


def record_cache_arrival(
    agent: Any,
    state: ActState,
    action: dict[str, Any],
    *,
    tool: Any,
    mutates: bool,
    record_arrivals: list[dict[str, Any]],
    previous_record_url: str,
) -> tuple[str, str | None, str | None, str | None]:
    s = agent._s
    browser = state.browser
    if not complete_view(agent._last_observation) or (not browser and action["op"] in TAB_OPS | VISUAL_OPS):
        state.cacheable = False
    if state.cacheable and browser and (tool is None or mutates) and not state.gap_recorded:
        current_url = agent._last_observation["url"]
        if state.recorded and current_url != previous_record_url:
            record_arrivals.append(agent._last_observation)
        previous_record_url = current_url
        state.tab_states.append(browser._tabs.fingerprint())
        state.track_tabs |= agent._last_observation.get("tab_count", 1) > 1 or action["op"] in TAB_OPS
    action_origin = s._current_origin(state.deadline, action=action) if state.cacheable else None
    action_route = state.action_route_identity(s, browser.current_url) if state.cacheable and browser else None
    recorded_url = compute_recorded_navigate_url(s, state, action)
    return previous_record_url, action_origin, action_route, recorded_url


def finalize_live_action(
    agent: Any,
    state: ActState,
    action: dict[str, Any],
    *,
    tool: Any,
    mutates: bool,
    one_time_code: bool,
    action_origin: str | None,
    action_route: str | None,
    recorded_url: str | None,
    result: Any,
    constants: dict[str, Any],
) -> None:
    state.last_op = action["op"]
    if state.end_mismatch_heal is not None and mutates and action["op"] != "wait":
        state.handoff_repaired = True
    state.last_key = action.get("value") if action["op"] in {"press", "press_at"} else None
    state.last_action_at = time.monotonic()
    state.settle_budget = max(state.settle_budget, constants["settle_seconds"].get(action["op"], 0.35))
    if mutates and action["op"] not in {"wait", "resize_viewport", "switch_tab", "close_tab"}:
        state.after_action = agent._last_observation
    record_live_action(
        agent, state, action=action, tool=tool, mutates=mutates, one_time_code=one_time_code,
        action_origin=action_origin, action_route=action_route, recorded_url=recorded_url,
    )
    _append_action_history(agent, state, action, result, one_time_code=one_time_code)

"""Live action trace recording, templating, and pending-cache staging for Agent act steps."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

from ._utils import has_template_marker, template
from .actions import VISUAL_OPS, recordable_action
from .cache import (
    SCHEMA,
    app_relative,
    complete_view,
    delta,
    delta_evidenced,
    describe_structured_delta,
    end_baseline,
    input_targets,
    only_fills,
    origin,
    route,
    same_route,
)
from .cache_delta import structured_delta_evidenced


def compute_recorded_navigate_url(session: Any, state: Any, action: dict[str, Any]) -> str | None:
    """Resolve an app-relative navigation URL when recording a cacheable navigate action."""
    if not (state.cacheable and state.browser and action["op"] == "navigate"):
        return None
    destination = state.browser.resolve_navigation(action["url"])
    supplied = urlsplit(action["url"])
    relative = not supplied.netloc and not supplied.scheme
    app = session._app_origin or (origin(destination) if relative else None)
    recorded_url = app_relative(destination, app) if app else destination
    if recorded_url != destination and state.browser.resolve_navigation(recorded_url) != destination:
        return destination
    return recorded_url


def _classify_derived_reason(
    agent: Any,
    state: Any,
    *,
    action: dict[str, Any],
    tool: Any,
    mutates: bool,
    one_time_code: bool,
) -> str | None:
    if one_time_code:
        return "one-time-code"
    if tool is not None and mutates:
        return "tool"
    if action["op"] in {"fill", "type", "type_at"}:
        return agent._derived_reason(action, state.instruction, state.params)
    return None


def _record_gap_marker(
    agent: Any,
    state: Any,
    *,
    reason: str,
    one_time_code: bool,
    action_origin: str | None,
    action_route: str | None,
) -> None:
    state.recorded.append({"op": "gap", "reason": reason})
    state.action_origins.append(action_origin)
    state.action_routes.append(action_route)
    state.gap_recorded = True
    state.gap_view = agent._last_observation
    if one_time_code:
        state.otp_gap_view = state.gap_view


def record_live_action(
    agent: Any,
    state: Any,
    *,
    action: dict[str, Any],
    tool: Any,
    mutates: bool,
    one_time_code: bool,
    action_origin: str | None,
    action_route: str | None,
    recorded_url: str | None,
) -> None:
    """Append one completed live action (or gap marker) to ``state.recorded``."""
    s = agent._s
    derived = _classify_derived_reason(
        agent, state, action=action, tool=tool, mutates=mutates, one_time_code=one_time_code,
    )
    if derived:
        state.row.cache["derived"] = derived
    if tool is not None and not mutates:
        return
    if state.gap_recorded:
        if one_time_code:
            state.otp_gap_view = state.gap_view
            state.recorded[-1]["reason"] = "one-time-code"
        return
    if derived and state.cacheable and state.recorded and not state.track_tabs:
        _record_gap_marker(
            agent, state, reason=derived, one_time_code=one_time_code,
            action_origin=action_origin, action_route=action_route,
        )
        return
    if one_time_code or derived or not recordable_action(action) or (
        action["op"] == "upload" and not state.upload_is_bound(action)
    ):
        state.cacheable = False
        return
    if not state.cacheable:
        return
    recorder = getattr(s.engine, "record_action", None)
    recording = recorder(action) if callable(recorder) else action
    if recording is None:
        state.cacheable = False
        return
    if recorded_url is not None:
        recording = dict(recording, url=recorded_url)
    _append_or_fold_recording(agent, state, recording, action_origin=action_origin, action_route=action_route)


def _append_or_fold_recording(
    agent: Any,
    state: Any,
    recording: dict[str, Any],
    *,
    action_origin: str | None,
    action_route: str | None,
) -> None:
    if (
        not state.track_tabs
        and state.action_origins
        and state.action_origins[-1] == action_origin
        and state.action_routes[-1] == action_route
        and agent._fold_scroll(state.recorded, recording)
    ):
        if state.browser:
            state.tab_states.pop()
        return
    state.recorded.append(recording)
    state.action_origins.append(action_origin)
    state.action_routes.append(action_route)


def _redact_and_template_trace(
    session: Any,
    state: Any,
    trace: dict[str, Any],
    after: dict[str, Any],
    *,
    skip_keys: frozenset[str],
) -> dict[str, Any]:
    safe_trace = session._ledger.redact(trace)
    if any(safe_trace[f] != trace[f] for f in ("start", "end", "actions")) or any(
        "<secret:" in view.get("url", "") for view in (state.before, after)
    ):
        safe_trace["truncated"] = True
    trace = safe_trace
    template_fields = ("start", "end", "appeared", "gone", "end_anchors", "gone_anchors")
    if has_template_marker({f: trace[f] for f in (*template_fields, "actions") if f in trace}):
        trace["truncated"] = True
    elif state.slots:
        for field_name in template_fields:
            if field_name in trace:
                trace[field_name] = template(trace[field_name], state.slots)
        trace["actions"] = template(trace["actions"], state.slots, skip_keys=skip_keys)
    return trace


def build_trace_entry(
    agent: Any,
    state: Any,
    after: dict[str, Any],
    *,
    prefix_only: bool,
    appeared: list[str],
    gone: list[str],
    end_anchors: list[dict[str, Any]],
    gone_anchors: list[dict[str, Any]],
    end_origin: str | None,
    end_pixels: str | None,
    settled_at: float,
    committed_at: float,
    skip_keys: frozenset[str],
) -> dict[str, Any]:
    """Assemble, redact, and template one cacheable trace entry."""
    s = agent._s
    trace: dict[str, Any] = {
        "schema": SCHEMA,
        "key": state.key,
        "provenance": state.provenance,
        "keyedBy": state.key_context,
        "start": route(state.before["url"]),
        "end": route(after["url"]),
        "appeared": [] if prefix_only else appeared,
        "gone": [] if prefix_only else gone,
        "actions": state.recorded,
        "summary": f"recorded prefix before {state.recorded[-1]['reason']}" if prefix_only else state.summary,
    }
    if not prefix_only and (end_anchors or gone_anchors):
        trace["end_anchors"] = end_anchors
        trace["gone_anchors"] = gone_anchors
    verbatim = agent._verbatim_actions(state.recorded)
    if verbatim is None:
        trace["truncated"] = True
    else:
        trace["actions"] = verbatim
    trace = _redact_and_template_trace(s, state, trace, after, skip_keys=skip_keys)
    if state.browser:
        trace["action_routes"] = state.action_routes
    if end_pixels:
        trace["end_pixels"] = end_pixels
    if state.browser and state.track_tabs:
        trace["tab_states"] = state.tab_states
    trace["end_wait_ms"] = min(120_000, int(max(0.0, settled_at - committed_at) * 1000) + 10000)
    trace.update(start_origin=state.start_origin, end_origin=end_origin, action_origins=state.action_origins)
    if s._app_origin:
        trace["app_origin"] = s._app_origin
    return trace


def _apply_end_mismatch_heal(session: Any, state: Any, record_arrivals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if state.end_mismatch_heal is None:
        return record_arrivals
    if state.handoff_repaired:
        session._evict(state.key)
        return record_arrivals
    heal = state.end_mismatch_heal
    state.recorded = heal["actions"]
    state.action_origins = heal["action_origins"]
    state.action_routes = heal["action_routes"]
    state.tab_states = heal["tab_states"]
    state.track_tabs = heal["track_tabs"]
    state.last_action_at = time.monotonic()
    state.cacheable = True
    return heal["screens"]


def _observe_settled_end(agent: Any, state: Any) -> dict[str, Any]:
    if state.after_action:
        return agent._observe_after_action(
            state.deadline, state.after_action, fallback=bool(state.vision),
            op=state.last_op, recording_end=state.cacheable,
        )
    if state.cacheable:
        return agent._settle_observe(state.deadline, fallback=bool(state.vision), wait=state.settle_budget)
    return agent._s._observe(state.deadline, fallback=bool(state.vision))


def _resolve_end_pixels(
    session: Any,
    state: Any,
    visual_actions: list[dict[str, Any]],
    *,
    relative: bool,
) -> tuple[str | None, bool]:
    if not visual_actions or relative:
        return None, False
    for item in visual_actions:
        item.pop("point_anchors", None)
    end_pixels = None
    if state.cacheable and session._vision_allowed() and state.otp_gap_view is None:
        end_pixels = session._read_browser(state.deadline, lambda left: state.browser.current_pixel_signature(timeout=left))
    pixels_changed = bool(end_pixels and end_pixels != visual_actions[0]["screenshot"])
    return end_pixels, pixels_changed


def _has_semantic_effect(
    state: Any,
    baseline: dict[str, Any],
    after: dict[str, Any],
    appeared: Any,
    gone: Any,
    structured: Any,
) -> bool:
    if not state.cacheable:
        return False
    text_evidenced = bool(
        (appeared or gone)
        and delta_evidenced(
            baseline, after, () if state.single_action else input_targets(state.recorded),
            recorded={"appeared": appeared, "gone": gone}, allow_echo=only_fills(state.recorded),
        )
    )
    struct_evidenced = bool(
        (structured.appeared or structured.gone)
        and structured_delta_evidenced(structured.appeared, structured.gone, baseline.get("nodes"))
    )
    return text_evidenced or struct_evidenced


def stage_cache_recording(
    agent: Any,
    state: Any,
    record_arrivals: list[dict[str, Any]],
    *,
    skip_keys: frozenset[str],
) -> None:
    """Observe the settled end screen and stage a pending cache write (or evict stale entries)."""
    s = agent._s
    browser = state.browser
    record_arrivals = _apply_end_mismatch_heal(s, state, record_arrivals)
    committed_at = state.last_action_at if state.last_action_at is not None else time.monotonic()
    if state.single_action and not state.cacheable:
        return
    after = _observe_settled_end(agent, state)
    settled_at = time.monotonic()
    prefix_only = state.otp_gap_view is not None or (state.gap_recorded and state.recorded[-1]["reason"] == "tool")
    if prefix_only:
        after = state.gap_view
    baseline = state.before if prefix_only else end_baseline(record_arrivals, after["url"], state.before)
    route_changed = not same_route(baseline["url"], after["url"])
    appeared, gone = delta(baseline, after, route_moved=route_changed)
    structured = describe_structured_delta(baseline.get("nodes", ()), after.get("nodes", ()), route_moved=route_changed)
    end_origin = state.action_origins[-1] if prefix_only else (s._current_origin(state.deadline) if state.cacheable else None)
    state.track_tabs |= after.get("tab_count", 1) > 1
    if state.cacheable and browser and state.track_tabs:
        if len(state.tab_states) == len(state.recorded) + 1:
            state.tab_states.append(browser._tabs.fingerprint())
        else:
            state.cacheable = False
    tab_change = bool(browser and state.track_tabs and state.tab_states and state.tab_states[0] != state.tab_states[-1])
    visual_actions = [item for item in state.recorded if item["op"] in VISUAL_OPS]
    route_effect = route_changed or (baseline is state.before and state.start_origin != end_origin)
    semantic_effect = _has_semantic_effect(state, baseline, after, appeared, gone, structured)
    relative = bool(
        visual_actions and not state.gap_recorded and (semantic_effect or tab_change or route_effect)
        and all(item.get("point_anchors") for item in visual_actions)
    )
    end_pixels, pixels_changed = _resolve_end_pixels(s, state, visual_actions, relative=relative)
    if (
        state.cacheable and state.recorded and complete_view(after)
        and (not visual_actions or relative or end_pixels)
        and (not state.gap_recorded or not state.track_tabs)
        and (prefix_only or semantic_effect or pixels_changed or tab_change or route_effect)
    ):
        trace = build_trace_entry(
            agent, state, after, prefix_only=prefix_only, appeared=appeared, gone=gone,
            end_anchors=structured.appeared, gone_anchors=structured.gone,
            end_origin=end_origin, end_pixels=end_pixels, settled_at=settled_at,
            committed_at=committed_at, skip_keys=skip_keys,
        )
        s._pending.append({"key": state.key, "entry": trace, "row": state.row, "replayed": False, "confirmed": False})
    elif (
        (not state.keep_recording or (state.cacheable and state.replayed_prefix))
        and s._mode == "read-write" and state.replayable_tab and state.complete_start and complete_view(after)
    ):
        s._evict(state.key)

"""Cached replay loading, step-by-step execution, end verification, and handoff state."""

from __future__ import annotations

from typing import Any

from ._utils import truncate_utf8
from .actions import VISUAL_OPS, press_sequence
from .agent_replay_load import (
    ActState,
    check_rekeyed_strict_entry as _check_rekeyed_strict_entry,
    load_cached_entry,
    replay_start_matches as _replay_start_matches,
)
from .cache import (
    delta_evidenced,
    describe_mismatch,
    end_baseline,
    input_targets,
    matches_end,
    only_fills,
    opens_with_navigate,
    route,
    same_route,
)
from .cache_delta import structured_delta_evidenced
from .errors import E2EError, ReplayStale
from .types import ActResult


def _replay_end_evidenced(
    state: ActState,
    entry: dict[str, Any],
    screens: list[dict[str, Any]],
    baseline: dict[str, Any],
    after: dict[str, Any],
    *,
    tabs: Any,
    pixel_end: bool,
    pixels_match: bool,
    end_origin: str | None,
) -> bool:
    targets = () if state.single_action else input_targets(entry["actions"])
    first_pixel = next((item["screenshot"] for item in entry["actions"] if item["op"] in VISUAL_OPS), None)
    round_trip_moved = bool(screens) and not same_route(screens[-1].get("url", ""), after.get("url", ""))
    has_structured = bool(entry.get("end_anchors") or entry.get("gone_anchors"))
    return bool(
        (pixel_end and pixels_match and first_pixel != entry["end_pixels"])
        or (tabs and tabs[0] != tabs[-1])
        or round_trip_moved
        or (baseline is state.before and state.start_origin != end_origin and entry["start_origin"] != entry["end_origin"])
        or delta_evidenced(baseline, after, targets, recorded=entry, allow_echo=only_fills(entry["actions"]))
        or (
            has_structured
            and structured_delta_evidenced(
                entry.get("end_anchors", ()), entry.get("gone_anchors", ()), baseline.get("nodes"),
            )
        )
    )


def _verify_replay_end(
    agent: Any,
    state: ActState,
    entry: dict[str, Any],
    screens: list[dict[str, Any]],
) -> tuple[ActResult | None, str]:
    s = agent._s
    browser = state.browser
    tabs = entry.get("tab_states")
    pixel_end = bool(entry.get("end_pixels"))
    pixels_match = not pixel_end

    def replay_end_visible(view: dict[str, Any]) -> bool:
        nonlocal pixels_match
        if not matches_end(entry, end_baseline(screens, view["url"], state.before), view) or (
            tabs and browser._tabs.fingerprint() != tabs[-1]
        ):
            return False
        if pixel_end:
            pixels_match = (
                s._read_browser(state.deadline, lambda left: browser.current_pixel_signature(timeout=left))
                == entry["end_pixels"]
            )
        return pixels_match

    end_wait = max(0.35, entry.get("end_wait_ms", 0) / 1000)
    if not state.single_action and not s._cache_config.strict:
        end_wait = min(end_wait, max(0.35, state.deadline.remaining() - min(20.0, state.step_timeout * 0.3)))
    after = agent._poll_observation(state.deadline, replay_end_visible, wait=end_wait, backoff=True)
    agent._flush_hooks(state.deadline)
    if browser._tabs.fingerprint() != tabs[-1] if tabs else after.get("active_tab", 1) != 1:
        raise ReplayStale("REPLAY_STALE", "the recording left the initial tab")
    baseline = end_baseline(screens, after["url"], state.before)
    end_origin = s._current_origin(state.deadline)
    if not s._same_origin(entry["end_origin"], entry.get("app_origin"), end_origin):
        raise ReplayStale("REPLAY_STALE", "recorded ending origin changed; reset the page before retrying")
    evidenced = _replay_end_evidenced(
        state, entry, screens, baseline, after,
        tabs=tabs, pixel_end=pixel_end, pixels_match=pixels_match, end_origin=end_origin,
    )
    end_matched = matches_end(entry, baseline, after)
    if end_matched and pixels_match and evidenced:
        state.row.cache["mode"] = "replay"
        state.row.explanation = entry.get("summary", "replayed verified actions")
        s._pending.append({"key": state.key, "entry": entry, "row": state.row, "replayed": True, "confirmed": False})
        return ActResult(entry.get("summary", "replayed verified actions"), state.row.actions, 0, state.row.cache), ""
    where = f" on {entry['end']}" if entry.get("end") else ""
    if end_matched and pixels_match and not evidenced:
        detail = (
            f"every recorded action ran, but the recorded outcome already showed{where} "
            "before the replay acted there, so nothing proves the replay produced it"
        )
    else:
        why = describe_mismatch(entry, baseline, after) if not end_matched else "recorded pixels did not match"
        detail = f"every recorded action ran, but the recorded end-state delta did not show{where}" + (f": {why}" if why else "")
    return None, detail


def _prepare_replay_action_guard(
    session: Any,
    state: ActState,
    entry: dict[str, Any],
    *,
    index: int,
    action: dict[str, Any],
    expected_origin: str | None,
    moved_first: bool,
    source_independent: bool,
    tabs: list[str] | None,
):
    browser = state.browser
    if session._recover_browser(state.deadline):
        raise E2EError("NODE_STALE", "browser reconnected before the next recorded action")
    if tabs:
        if not session._read_browser(state.deadline, lambda left: browser._tabs.wait_for_fingerprint(tabs[index + 1], left)):
            raise ReplayStale("REPLAY_STALE", "recorded tab identity or URL changed before action")
    elif browser and browser.active_tab != 1:
        raise ReplayStale("REPLAY_STALE", "recording left the initial tab")
    source_override = entry["start_origin"] if index == 0 and source_independent else None
    current_origin = session._current_origin(
        state.deadline, refresh=True, action=action, recorded_app=entry.get("app_origin"), source_override=source_override
    )
    if not session._same_origin(expected_origin, entry.get("app_origin"), current_origin):
        raise ReplayStale("REPLAY_STALE", "origin changed during replay; reset the page before retrying")
    if not browser:
        return None
    position = browser._replay_position()
    descriptors = [action.get(k, {}) for k in ("target", "to", "container")]
    descriptors.extend(anchor["target"] for anchor in action.get("point_anchors", ()))
    framed = any(target.get("frame") for target in descriptors)
    frame_positions = browser._replay_frame_positions() if framed else None
    _, url, _ = position
    if index == 0 and (position != state.start_position or (framed and frame_positions != state.start_frames)):
        raise ReplayStale("REPLAY_STALE", "starting page changed since observation")
    if not (index == 0 and moved_first) and state.action_route_identity(session, url) != entry["action_routes"][index]:
        raise ReplayStale("REPLAY_STALE", "page route changed before a recorded action")

    def check_page(pos=position, is_framed=framed, fpos=frame_positions):
        if browser._replay_position() != pos or (is_framed and browser._replay_frame_positions() != fpos):
            raise ReplayStale("REPLAY_STALE", "page changed while preparing a recorded action")

    return check_page


def _classify_replay_error(
    state: ActState,
    exc: E2EError,
    entry: dict[str, Any],
    index: int,
    action: dict[str, Any],
) -> tuple[str, str, str]:
    if isinstance(exc, ReplayStale):
        reason = "viewport-changed" if action["op"] in VISUAL_OPS else "route-changed"
        return reason, "The replay stopped when the page, tab, origin, or viewport changed.", str(exc)
    if exc.code == "LOCATOR_AMBIGUOUS":
        state.history.append({"source": "replay", "action": action, "dispatched": False, "error": {"code": exc.code}})
        return (
            "target-ambiguous",
            "The next recorded action had multiple matches and was not dispatched.",
            f"at action {index + 1} of {len(entry['actions'])}, {action['op']}: multiple elements matched",
        )
    if exc.code == "ACTION_MAY_HAVE_COMMITTED":
        state.row.cache["uncertain_action"] = f"recorded action {index + 1}"
        affected = {k: action[k] for k in ("op", "target", "to", "container") if k in action}
        state.history.append({"source": "replay", "action": affected, "error": {"code": exc.code}})
        state.cacheable = False
        return (
            "action-uncertain",
            "The next recorded action may have committed before it failed. Check the current screen before repeating it.",
            f"at action {index + 1} of {len(entry['actions'])}, {action['op']}: action may have committed",
        )
    reason = "target-not-found" if exc.code in {"LOCATOR_NOT_FOUND", "NODE_STALE"} else "action-failed"
    if exc.code == "ACTION_FAILED":
        state.cacheable = False
    return (
        reason,
        f"The next recorded action could not be replayed ({reason}).",
        f"at action {index + 1} of {len(entry['actions'])}, {action['op']}: {str(exc)}",
    )


def _finalize_replay_handoff(
    agent: Any,
    state: ActState,
    *,
    entry: dict[str, Any],
    reason: str,
    notice: str,
    detail: str | None,
    planned_actions: int,
    screens: list[dict[str, Any]],
    replay_view: dict[str, Any],
    tabs: Any,
) -> None:
    s = agent._s
    state.keep_recording = reason in {"target-not-found", "target-ambiguous", "action-failed", "action-uncertain", "gap"}
    if s._cache_config.strict and reason != "gap":
        if reason in {"viewport-changed", "route-changed"}:
            raise ReplayStale("REPLAY_STALE", detail or "recorded page or route changed")
        if reason == "target-ambiguous":
            msg = (
                detail
                if detail and "ambiguous" in detail.lower()
                else (f"{detail} (ambiguous target)" if detail else "recorded target is ambiguous on this screen")
            )
            raise ReplayStale("REPLAY_STALE", msg)
        if reason == "action-uncertain":
            raise ReplayStale("REPLAY_STALE", detail or "recorded action may have committed; verify the outcome")
        if reason in {"target-not-found", "action-failed"}:
            raise ReplayStale("REPLAY_STALE", detail or f"recorded action could not be replayed ({reason})")
        raise ReplayStale("REPLAY_STALE", detail or "recorded end-state delta did not hold")

    state.row.cache.update(mode="handoff", reason=reason)
    if detail:
        state.row.cache["detail"] = truncate_utf8(s._ledger.redact(detail), 600)
    if state.replayed_prefix > 0 or reason in {"action-uncertain", "gap", "end-mismatch"}:
        state.history.append({"notice": notice + " Continue from the current screen; do not repeat completed actions."})
    state.cacheable = False
    state.row.cache.update(replay_prefix=state.replayed_prefix, total_actions=planned_actions)
    state.consumed_replay = bool(state.replayed_prefix or reason == "action-uncertain")
    can_heal = s._mode == "read-write" and state.replayable_tab and state.complete_start

    if can_heal and reason in {"target-not-found", "target-ambiguous", "action-failed", "route-changed", "viewport-changed"}:
        state.recorded = list(entry["actions"][: state.replayed_prefix])
        state.action_origins = list(entry["action_origins"][: state.replayed_prefix])
        state.action_routes = list(entry.get("action_routes", [])[: state.replayed_prefix])
        state.tab_states = list(tabs[: state.replayed_prefix + 1]) if tabs else state.tab_states
        state.track_tabs = bool(tabs) or state.track_tabs
        state.prefix_arrivals = screens
        state.prefix_view = replay_view
        state.cacheable = True
    elif not state.consumed_replay and reason in {"target-not-found", "action-failed"}:
        state.cacheable = s._mode == "read-write" and state.complete_start
        state.row.cache["replay_prefix"] = 0
    elif reason == "end-mismatch" and state.consumed_replay and can_heal:
        state.end_mismatch_heal = {
            "actions": list(entry["actions"]),
            "action_origins": list(entry["action_origins"]),
            "action_routes": list(entry.get("action_routes", [])),
            "screens": list(screens),
            "tab_states": list(tabs[:-1]) if tabs else list(state.tab_states),
            "track_tabs": bool(tabs) or state.track_tabs,
        }
    elif not state.keep_recording:
        s._evict(state.key)


def _validate_replay_uploads(session: Any, state: ActState, entry: dict[str, Any]) -> None:
    for upload in (item for item in entry["actions"] if item["op"] == "upload"):
        if not state.upload_is_bound(upload):
            raise ReplayStale("REPLAY_STALE", "recorded upload requires paths supplied in this step's params")
        session.engine._resolve_upload_files(upload["value"])


def _replay_one_recorded_action(
    agent: Any,
    state: ActState,
    entry: dict[str, Any],
    *,
    index: int,
    action: dict[str, Any],
    expected_origin: Any,
    moved_first: bool,
    source_independent: bool,
    tabs: Any,
    replay_view: dict[str, Any],
    screens: list[dict[str, Any]],
) -> tuple[bool, tuple[str, str, str] | None, dict[str, Any]]:
    s, browser = agent._s, state.browser
    revision = s._connection_revision
    check_page = _prepare_replay_action_guard(
        s, state, entry, index=index, action=action, expected_origin=expected_origin,
        moved_first=moved_first, source_independent=source_independent, tabs=tabs,
    )
    if action.get("op") == "gap":
        return False, (
            "gap",
            "The recorded prefix was replayed; the next value is this run's own data.",
            f"at action {index + 1} of {len(entry['actions'])}, gap: {action.get('reason', 'derived')}",
        ), replay_view
    if action["op"] in VISUAL_OPS:
        action = s._read_browser(state.deadline, lambda left, act=action: browser.replay_pixels(act, timeout=left))
    if s._connection_revision != revision:
        raise E2EError("NODE_STALE", "browser reconnected while preparing a recorded action")
    if not agent._dispatch_replay(
        action, state.row, state.deadline, state.allowed_secrets, recover_missing=True, check_page=check_page,
    ):
        if check_page:
            check_page()
        if not s._same_origin(
            expected_origin, entry.get("app_origin"),
            s._current_origin(state.deadline, refresh=True, action=action, recorded_app=entry.get("app_origin")),
        ) or (browser and (browser._tabs.fingerprint() != tabs[index + 1] if tabs else browser.active_tab != 1)):
            raise ReplayStale("REPLAY_STALE", "origin or tab changed during relocation")
        state.history.append({"action": action, "source": "replay", "dispatched": False})
        return False, (
            "target-not-found",
            "The next recorded target was missing. That action was not dispatched.",
            f"at action {index + 1} of {len(entry['actions'])}, {action['op']}: target not found",
        ), replay_view
    state.history.append({"action": action, "source": "replay"})
    state.replayed_prefix += 1
    if browser is not None and index + 1 < len(entry["actions"]):
        settled = agent._observe_after_action(state.deadline, replay_view, fallback=bool(state.vision), op=action["op"])
        for event_name in ("dialogs", "downloads"):
            if settled.get(event_name):
                state.replay_events.setdefault(event_name, []).extend(settled[event_name])
        if settled["url"] != replay_view["url"]:
            screens.append(settled)
        replay_view = settled
        agent._flush_hooks(state.deadline)
    return True, None, replay_view


def try_cached_replay(agent: Any, state: ActState, entry: dict[str, Any]) -> ActResult | None:
    """Attempt full or partial deterministic replay; return ActResult if completely verified."""
    s = agent._s
    ok, moved_first, source_independent = _replay_start_matches(agent, state, entry)
    if not ok:
        if s._cache_config.strict:
            raise ReplayStale("REPLAY_STALE", "recorded starting origin or route changed")
        state.row.cache["reason"] = "wrong-context"
        state.row.cache["detail"] = truncate_utf8(
            s._ledger.redact(f"recorded starting on {entry['start']}, the step began on {route(state.before.get('url', ''))}"),
            600,
        )
        return None
    planned_actions = sum(len(press_sequence(item)) for item in entry["actions"] if item["op"] != "gap")
    if planned_actions > state.actions_limit:
        raise E2EError("STEP_BUDGET_EXHAUSTED", "recording exceeds action budget")

    tabs = entry.get("tab_states")
    reason, notice, detail = "end-mismatch", "Recorded actions already ran. End-state check failed.", None
    screens: list[dict[str, Any]] = []
    replay_view = state.before
    index, action = 0, entry["actions"][0]
    try:
        _validate_replay_uploads(s, state, entry)
        for index, (action, expected_origin) in enumerate(zip(entry["actions"], entry["action_origins"], strict=True)):
            continued, halt, replay_view = _replay_one_recorded_action(
                agent, state, entry, index=index, action=action, expected_origin=expected_origin,
                moved_first=moved_first, source_independent=source_independent,
                tabs=tabs, replay_view=replay_view, screens=screens,
            )
            if not continued and halt is not None:
                reason, notice, detail = halt
                break
        else:
            replayed_result, detail = _verify_replay_end(agent, state, entry, screens)
            if replayed_result is not None:
                return replayed_result
    except E2EError as exc:
        if getattr(exc, "_from_hook", False) or exc.code in {
            "STEP_TIMEOUT", "CANCELLED", "POLICY_DENIED", "STEP_BUDGET_EXHAUSTED", "BROWSER_CONNECTION_FAILED",
        }:
            raise
        reason, notice, detail = _classify_replay_error(state, exc, entry, index, action)
        state.row.cache["reason"] = reason

    _finalize_replay_handoff(
        agent, state, entry=entry, reason=reason, notice=notice, detail=detail,
        planned_actions=planned_actions, screens=screens, replay_view=replay_view, tabs=tabs,
    )
    return None

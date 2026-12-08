"""Replay target relocation, scroll folding, and replay action dispatch for Agent."""

from __future__ import annotations

import time
from typing import Any

from .actions import VISUAL_OPS, press_sequence
from .agent_support import (
    MAX_RELOCATION_WAIT,
    RELOCATION_RETRY_DELAYS,
    TRANSIENT_SESSION_ERRORS,
)
from .browser import BrowserEngine
from .errors import E2EError, StepTimeout


def relocate_with_backoff(
    agent: Any,
    deadline: Any,
    lookup: Any,
    *,
    semantic: bool,
    check_page=None,
    allow_ambiguous: bool = False,
):
    """Retry a replay target lookup with bounded backoff while handling CDP reconnects."""
    s = agent._s
    engine = s.engine
    started = time.monotonic()
    attempt = 0
    while True:
        if attempt:
            if not semantic or not RELOCATION_RETRY_DELAYS:
                return None
            delay = RELOCATION_RETRY_DELAYS[min(attempt - 1, len(RELOCATION_RETRY_DELAYS) - 1)]
            if time.monotonic() - started + delay > MAX_RELOCATION_WAIT or deadline.remaining() <= delay + 0.05:
                return None
            time.sleep(delay)
        attempt += 1
        if check_page:
            check_page()
        try:
            timeout = agent._action_budget(deadline)
            return lookup(min(timeout, 5) if semantic else timeout)
        except Exception as exc:
            if s._recover_browser(deadline):
                raise E2EError("NODE_STALE", "browser reconnected during target lookup") from None
            if not isinstance(exc, E2EError):
                raise engine.translate(exc) from None
            if check_page:
                check_page()
            if exc.code == "LOCATOR_NOT_FOUND" or (allow_ambiguous and exc.code == "LOCATOR_AMBIGUOUS"):
                continue
            raise


def fold_scroll(recorded: list[dict[str, Any]], current: dict[str, Any]) -> bool:
    """Merge consecutive identical directional scroll actions."""
    if not recorded or recorded[-1]["op"] != "scroll" or current["op"] != "scroll" or "direction" not in current:
        return False
    previous = recorded[-1]
    excluded = {"times", "spans"}
    if {k: v for k, v in previous.items() if k not in excluded} != {k: v for k, v in current.items() if k not in excluded}:
        return False
    total = previous.get("times", 1) + current.get("times", 1)
    folded = dict(previous, times=total)
    if "spans" in previous and "spans" in current:
        folded["spans"] = min(previous["spans"], current["spans"])
    else:
        folded.pop("spans", None)
    recorded[-1] = folded
    return True


def replay_visual_anchors(agent: Any, action: dict, row: Any, deadline: Any, allowed_secrets: set, check_page) -> bool:
    s = agent._s
    engine = s.engine
    anchors = action["point_anchors"]
    retried = False

    def retry_probe(timeout: float) -> bool:
        nonlocal retried
        end = time.monotonic() + timeout
        handles = []
        try:
            for anchor in anchors:
                handles.append(engine._pin_replay_target(anchor["target"], timeout=max(0.001, end - time.monotonic())))
            return True
        except E2EError:
            retried = True
            raise
        finally:
            for pinned in handles:
                pinned.handle.dispose()

    if not agent._relocate_with_backoff(deadline, retry_probe, semantic=True, check_page=check_page):
        return False
    if retried:
        action = s._read_browser(deadline, lambda left: engine.replay_pixels(action, timeout=left))
    agent._dispatch(action, row, deadline, "replay", allowed_secrets, check_page=check_page)
    return True


def replay_drag_pair(agent: Any, action: dict, row: Any, deadline: Any, allowed_secrets: set, check_page) -> bool:
    engine = agent._s.engine
    source_desc, dest_desc = action["target"], action["to"]
    semantic = source_desc["by"] == "semantic" or dest_desc["by"] == "semantic"

    def pin_pair(timeout: float):
        end = time.monotonic() + timeout
        try:
            source = engine._pin_replay_target(source_desc, timeout=timeout)
        except E2EError as exc:
            if exc.code == "LOCATOR_AMBIGUOUS" and "position" in source_desc:
                raise E2EError("LOCATOR_NOT_FOUND", str(exc)) from None
            raise
        try:
            destination = engine._pin_replay_target(dest_desc, timeout=max(0.001, end - time.monotonic()))
        except E2EError as exc:
            source.handle.dispose()
            if exc.code == "LOCATOR_AMBIGUOUS" and "position" in dest_desc:
                raise E2EError("LOCATOR_NOT_FOUND", str(exc)) from None
            raise
        except BaseException:
            source.handle.dispose()
            raise
        return source, destination

    pair = agent._relocate_with_backoff(deadline, pin_pair, semantic=semantic, check_page=check_page)
    if pair is None:
        return False
    resolved, resolved_destination = pair
    try:
        agent._dispatch(
            action, row, deadline, "replay", allowed_secrets,
            resolved=resolved, resolved_destination=resolved_destination, check_page=check_page,
        )
    finally:
        resolved_destination.handle.dispose()
        resolved.handle.dispose()
    return True


def replay_targeted_action(
    agent: Any,
    action: dict,
    field: str,
    spans: float,
    row: Any,
    deadline: Any,
    allowed_secrets: set,
    check_page,
) -> bool:
    engine = agent._s.engine
    descriptor = action.get(field)
    if not descriptor:
        agent._dispatch(action, row, deadline, "replay", allowed_secrets, check_page=check_page)
        return True
    if action["op"] == "scroll" and action.get("times", 1) > 1 and field == "target":
        repeats = int(action["times"])
        single = {k: v for k, v in action.items() if k != "times"}
        for step_idx in range(repeats):
            if step_idx > 0:
                time.sleep(min(0.1, max(0.0, deadline.remaining() / 2)))
            if not replay_targeted_action(agent, single, field, spans, row, deadline, allowed_secrets, check_page):
                return False
        return True
    resolved = agent._relocate_with_backoff(
        deadline,
        lambda timeout: engine._pin_replay_target(descriptor, timeout=timeout),
        semantic=descriptor["by"] == "semantic",
        check_page=check_page,
        allow_ambiguous="position" in descriptor,
    )
    if resolved is None:
        if action["op"] in {"scroll_find", "scroll"} and spans >= 0.5:
            stripped = {key: value for key, value in action.items() if key != field}
            agent._dispatch(stripped, row, deadline, "replay", allowed_secrets, check_page=check_page)
            return True
        return False
    try:
        agent._dispatch(action, row, deadline, "replay", allowed_secrets, resolved=resolved, check_page=check_page)
    finally:
        resolved.handle.dispose()
    return True


def dispatch_replay(
    agent: Any,
    action: dict,
    row: Any,
    deadline: Any,
    allowed_secrets: set,
    *,
    recover_missing: bool,
    check_page=None,
) -> bool:
    engine = agent._s.engine
    spans = action.get("spans", 0)
    if "spans" in action:
        action = {key: value for key, value in action.items() if key != "spans"}
    sequence = press_sequence(action)
    if len(sequence) > 1:
        if not agent._dispatch_replay(
            sequence[0], row, deadline, allowed_secrets, recover_missing=recover_missing, check_page=check_page
        ):
            return False
        try:
            for press in sequence[1:]:
                agent._dispatch(press, row, deadline, "replay", allowed_secrets, check_page=check_page)
        except E2EError as exc:
            if exc.code in TRANSIENT_SESSION_ERRORS or isinstance(exc, StepTimeout):
                raise
            raise E2EError("ACTION_MAY_HAVE_COMMITTED", "some keys in the recorded sequence were dispatched") from None
        return True
    native_perform = getattr(engine.perform, "__func__", None) is BrowserEngine.perform
    if not (recover_missing and native_perform):
        agent._dispatch(action, row, deadline, "replay", allowed_secrets, check_page=check_page)
        return True
    op = action["op"]
    if op in VISUAL_OPS and action.get("point_anchors"):
        return agent._replay_visual_anchors(action, row, deadline, allowed_secrets, check_page)
    if op == "drag":
        return agent._replay_drag_pair(action, row, deadline, allowed_secrets, check_page)
    if op == "scroll_find":
        return agent._replay_targeted_action(action, "container", spans, row, deadline, allowed_secrets, check_page)
    if action.get("target"):
        return agent._replay_targeted_action(action, "target", spans, row, deadline, allowed_secrets, check_page)
    agent._dispatch(action, row, deadline, "replay", allowed_secrets, check_page=check_page)
    return True

"""Bounded scroll-find and directional scrolling helpers for BrowserEngine."""

from __future__ import annotations

import time
from typing import Any

from . import semantics
from .errors import E2EError, StepTimeout

_SCROLL_AXES = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
_MOMENTUM_RATIOS = {None: 0.8, "none": 0.5, "slow": 0.75, "fast": 1.5}


def _resolve_scroll_container(
    engine: Any,
    action: dict[str, Any],
    *,
    end: float,
    container_target: Any,
    axis_x: int,
    axis_y: int,
) -> tuple[dict[str, Any], Any, bool, Any]:
    target = action["target"]
    container = action.get("container")
    if container is None:
        return target, None, True, None

    frame = container.get("frame", [])
    if container["by"] == "ref":
        node = engine._nodes.get(container["value"])
        frame = node["frame"] if node else []
    frame = [frame] if isinstance(frame, str) else frame
    requested = target.get("frame", frame)
    if frame and "frame" not in target:
        target = dict(target, frame=frame)

    owns_handle = container_target is None
    if container_target is not None:
        handle = container_target.handle
    else:
        element = engine.target(container, timeout=max(0.001, end - time.monotonic()))
        handle = (
            element.handle
            if isinstance(element, semantics.ElementTarget)
            else element.element_handle(timeout=max(1, (end - time.monotonic()) * 1000))
        )

    requested_list = [requested] if isinstance(requested, str) else requested
    if frame != requested_list:
        scope = engine._frame_scope(requested_list, end=end)
        if scope != handle.owner_frame():
            if owns_handle and handle is not None:
                handle.dispose()
            raise E2EError("INVALID_ARGUMENT", "search target and container must be in the same frame")

    resolved_scroller = handle.evaluate_handle(semantics.SCROLLABLE_CONTAINER, dict(x=axis_x, y=axis_y))
    scroller = resolved_scroller.as_element()
    if scroller is None:
        resolved_scroller.dispose()
        scroller = handle
    return target, handle, owns_handle, scroller


def _wait_scroll_moved(scroll_scope: Any, previous_position: Any, *, end: float, first_stall: bool) -> bool:
    settle_end = min(end, time.monotonic() + (1.0 if first_stall else 0.25))
    while True:
        if scroll_scope.evaluate(semantics.SCROLL_STATE) != previous_position:
            return True
        remaining = settle_end - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


def _advance_scroll_step(
    engine: Any,
    scroller: Any,
    *,
    axis_x: int,
    axis_y: int,
    end: float,
    check_page: Any,
    container_target: Any,
) -> bool:
    if scroller is None:
        size = engine._current_viewport()
        engine._wheel_rendered(axis_x * size["width"] * 0.8, axis_y * size["height"] * 0.8, end=end)
        return True
    if not scroller.evaluate("el => el.isConnected"):
        if container_target is not None:
            raise E2EError("ACTION_FAILED", "scroll container was detached during search")
        return False
    engine._element_wheel(scroller, axis_x, axis_y, end=end, ratio=0.8, check_page=check_page)
    return True


def _try_reveal_target(
    engine: Any,
    target: dict[str, Any],
    *,
    handle: Any,
    remaining: float,
    end: float,
    attempt: int,
    check_page: Any,
) -> bool:
    match = None
    try:
        match = engine.target(target, timeout=remaining, within=handle)
        if match.is_visible() and (
            handle is None
            or match.evaluate(semantics.CONTAINS, handle, timeout=max(1, (end - time.monotonic()) * 1000))
        ):
            if check_page:
                check_page()
            match.scroll_into_view_if_needed(timeout=max(1, (end - time.monotonic()) * 1000))
            return True
    except E2EError as exc:
        if attempt and exc.code == "NODE_STALE":
            raise E2EError("ACTION_FAILED", "target became stale after scrolling") from None
        if exc.code != "LOCATOR_NOT_FOUND":
            raise
    finally:
        if isinstance(match, semantics.ElementTarget):
            match.handle.dispose()
    return False


def scroll_find(
    engine: Any,
    action: dict[str, Any],
    *,
    end: float,
    check_page: Any = None,
    container_target: Any = None,
) -> None:
    """Scroll viewport or a resolved container until a target becomes visible."""
    page = engine.page
    axis_x, axis_y = _SCROLL_AXES[action["direction"]]
    target, handle, owns_handle, scroller = _resolve_scroll_container(
        engine, action, end=end, container_target=container_target, axis_x=axis_x, axis_y=axis_y,
    )
    still_pages = stalled_container = 0

    def release_container() -> None:
        nonlocal scroller, handle
        if scroller is not None and scroller is not handle:
            scroller.dispose()
        if owns_handle and handle is not None:
            handle.dispose()
        scroller = handle = None

    try:
        scroll_scope = page if scroller is None else scroller
        for attempt in range(action["steps"] + 1):
            if page.is_closed():
                raise E2EError("NODE_STALE", "tab closed during scroll search")
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise StepTimeout("STEP_TIMEOUT", "scroll search deadline elapsed")
            if _try_reveal_target(engine, target, handle=handle, remaining=remaining, end=end, attempt=attempt, check_page=check_page):
                return None
            if still_pages >= 3 or attempt == action["steps"]:
                break
            position = scroll_scope.evaluate(semantics.SCROLL_STATE)
            if check_page:
                check_page()
            if not _advance_scroll_step(
                engine, scroller, axis_x=axis_x, axis_y=axis_y, end=end,
                check_page=check_page, container_target=container_target,
            ):
                release_container()
                scroll_scope = page
                still_pages = 0
                continue
            if _wait_scroll_moved(scroll_scope, position, end=end, first_stall=(still_pages == 0)):
                still_pages = stalled_container = 0
            else:
                still_pages += 1
                if scroller is not None and container_target is None:
                    stalled_container += 1
                    if stalled_container >= 2:
                        release_container()
                        scroll_scope = page
                        still_pages = stalled_container = 0
        raise E2EError("LOCATOR_NOT_FOUND", "bounded scroll search did not find target")
    finally:
        release_container()


def scroll_direction(
    engine: Any,
    action: dict[str, Any],
    *,
    end: float,
    container: Any = None,
    check_page: Any = None,
) -> None:
    """Scroll by whole screens in one direction, at the viewport or a container."""
    sign_x, sign_y = _SCROLL_AXES[action["direction"]]
    times = action.get("times", 1)
    ratio = _MOMENTUM_RATIOS[action.get("momentum")]
    owns_container = container is None
    if owns_container and "target" in action:
        container = engine.target(action["target"], timeout=engine._remaining_ms(end) / 1000)
    try:
        for attempt in range(times):
            engine._remaining_ms(end)
            if check_page:
                check_page()
            if container is not None:
                engine._scroll_target(container, sign_x, sign_y, end=end, ratio=ratio, check_page=check_page)
            else:
                size = engine._current_viewport()
                engine._wheel_rendered(sign_x * size["width"] * ratio, sign_y * size["height"] * ratio, end=end)
            if attempt + 1 < times:
                time.sleep(min(0.1, engine._remaining_ms(end) / 1000))
    finally:
        if owns_container and isinstance(container, semantics.ElementTarget):
            container.handle.dispose()
    return None

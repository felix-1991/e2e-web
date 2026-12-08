"""Action dispatch, scrolling, dragging, and visual coordinate execution for BrowserEngine."""

from __future__ import annotations

from contextlib import ExitStack
import hashlib
import re
import time
from typing import Any

from playwright.sync_api import Error as PlaywrightError

from . import semantics
from ._playwright import _bounded_playwright, replace_keyboard_text
from .actions import TAB_OPS, VISUAL_OPS, validate_action
from .browser_forms import upload_files_to_target
from .browser_scroll import scroll_direction, scroll_find
from .browser_visual_actions import drag_points, perform_visual_action
from .errors import E2EError, StepTimeout
from .url_policy import navigation_url

_NAV_METHODS = {"back": "go_back", "forward": "go_forward", "reload": "reload"}
_NON_NATIVE_FILL_RE = re.compile(r"not an? <?(?:input|textarea)|not editable", re.IGNORECASE)


def _perform_upload(engine: Any, target: Any, action: dict[str, Any], *, ms: float, end: float) -> Any:
    return upload_files_to_target(engine, target, action["value"], end=end)


def _perform_text_input(engine: Any, target: Any, action: dict[str, Any], *, ms: float, end: float) -> Any:
    op = action["op"]
    method = {"fill": "fill", "type": "press_sequentially", "press": "press"}[op]
    try:
        return getattr(target, method)(action["value"], timeout=ms)
    except PlaywrightError as exc:
        if op != "fill" or not _NON_NATIVE_FILL_RE.search(str(exc)):
            raise
        engine._ensure_control_semantics(target, end=end)
        if target.evaluate(semantics.FOCUSED_INPUT, timeout=engine._remaining_ms(end)) != "keyboard":
            raise
        target.click(timeout=engine._actionable_ms(end))
        replace_keyboard_text(engine.page.keyboard, action["value"], end=end)
        return (
            "Target is not a native input; clicked to focus and typed through the keyboard. "
            "Verify the result from the app's reaction or a screenshot."
        )


def _perform_click_variant(engine: Any, target: Any, action: dict[str, Any], *, ms: float, end: float) -> Any:
    op = action["op"]
    if op == "click":
        options = {"modifiers": action["modifiers"]} if "modifiers" in action else {}
        with engine._element(target, end=end) as element:
            if _bounded_playwright(
                element, "evaluate", "el => el.matches('input[type=checkbox],input[type=radio]')", None, end=end,
            ):
                return engine._click_control(element, end=end, **options)
            return element.click(timeout=engine._actionable_ms(end), **options)

    method = target.dblclick if op == "double_click" else target.click
    options: dict[str, Any] = {}
    if "modifiers" in action:
        options["modifiers"] = action["modifiers"]
    if op == "right_click":
        options["button"] = "right"
    if op == "long_press":
        duration = action.get("duration_ms", 500)
        if ms <= duration:
            raise StepTimeout("STEP_TIMEOUT", "remaining timeout is too short for a long press")
        options["delay"] = duration
    return method(timeout=ms, **options)


def _perform_viewport_or_tab(engine: Any, action: dict[str, Any], *, end: float) -> tuple[bool, Any]:
    op = action["op"]
    if op == "resize_viewport":
        width, height = action.get("width"), action.get("height")
        if any(type(side) is not int or not 200 <= side <= 4096 for side in (width, height)):
            raise E2EError("INVALID_ARGUMENT", "viewport width and height must be integers from 200 to 4096")
        engine._visual = engine._observation_id = None
        engine._remaining_ms(end)
        size = {"width": width, "height": height}
        engine._requested_viewport = dict(size)
        engine.page.set_viewport_size(size)
        return True, size
    if op in TAB_OPS:
        engine._remaining_ms(end)
        if op == "switch_tab":
            engine._tabs.switch(action["tab"])
        else:
            if action["tab"] == engine._tabs.active and engine._video is not None and len(engine._tabs.entries) > 1:
                engine._video.pause(end=end)
            engine._tabs.close(action["tab"])
        engine._apply_viewport()
        engine._visual = engine._observation_id = None
        return True, engine._tabs.summary()
    return False, None


def _perform_untargeted(
    engine: Any,
    action: dict[str, Any],
    *,
    timeout: float,
    ms: float,
    end: float,
    input_target: Any,
    check_page: Any,
    record_relative: bool,
) -> tuple[bool, Any]:
    op = action["op"]
    if op in VISUAL_OPS:
        return True, engine._perform_visual(action, timeout=timeout, record_relative=record_relative)
    if op == "scroll_find":
        return True, engine._scroll_find(action, end=end, check_page=check_page, container_target=input_target)
    if op == "navigate":
        return True, engine.navigate(action["url"], wait_until="load", timeout=timeout)
    if op in _NAV_METHODS:
        with engine._navigating():
            response = getattr(engine.page, _NAV_METHODS[op])(wait_until="load", timeout=ms)
        navigation_url(engine.page.url)
        return True, {"url": engine.page.url, "status": response.status if response else None}
    handled, result = _perform_viewport_or_tab(engine, action, end=end)
    if handled:
        return True, result
    if op == "scroll" and "direction" in action:
        return True, engine._scroll_direction(action, end=end, container=input_target, check_page=check_page)
    if op == "scroll" and "target" not in action:
        return True, engine._wheel_rendered(action["x"], action["y"], end=end)
    if op == "dialog":
        engine._dialog_policy = {"action": action["action"], **({"text": action["text"]} if "text" in action else {})}
        return True, None
    if op == "observe":
        return True, engine.observe(timeout=timeout)
    if op == "wait":
        if action["seconds"] >= timeout:
            raise StepTimeout("STEP_TIMEOUT", "requested wait exceeds remaining timeout")
        engine.page.wait_for_timeout(action["seconds"] * 1000)
        return True, None
    if op in {"tool", "fill_secret"}:
        raise E2EError("POLICY_DENIED", "harness must resolve tools and secrets")
    if op == "type" and "target" not in action:
        return True, engine._type_focused(
            action["value"],
            replace=action.get("replace", False),
            end=end,
            element=input_target.handle if input_target else None,
        )
    if op == "press" and "target" not in action:
        if input_target is not None:
            return True, input_target.press(action["value"], timeout=engine._remaining_ms(end))
        engine._remaining_ms(end)
        return True, engine.page.keyboard.press(action["value"])
    return False, None


def _perform_targeted_op(
    engine: Any,
    target: Any,
    action: dict[str, Any],
    *,
    ms: float,
    end: float,
    check_page: Any,
    destination_target: Any,
) -> tuple[Any, Any]:
    op = action["op"]
    destination = None
    if op == "scroll":
        return engine._scroll_target(target, action["x"], action["y"], end=end, check_page=check_page), destination
    if op == "scroll_to":
        return target.scroll_into_view_if_needed(timeout=ms), destination
    if op == "upload":
        return _perform_upload(engine, target, action, ms=ms, end=end), destination
    if op == "drag":
        if destination_target is not None:
            destination = destination_target
        else:
            remaining = engine._remaining_ms(end) / 1000
            destination = (
                engine._pin_replay_target(action["to"], timeout=remaining)
                if check_page
                else engine.target(action["to"], timeout=remaining)
            )
        if check_page:
            check_page()
        if not isinstance(target, semantics.ElementTarget) and not isinstance(destination, semantics.ElementTarget):
            return target.drag_to(destination, timeout=engine._actionable_ms(end)), destination
        return engine._drag_elements(target, destination, end=end), destination
    if op == "select":
        with engine._element(target, end=end) as element:
            return engine._select(semantics.ElementTarget(element), action["value"], end=end, check_page=check_page), destination
    if op in {"check", "uncheck"}:
        return engine._set_checked(target, op == "check", end=end), destination
    if op in {"fill", "type", "press"}:
        return _perform_text_input(engine, target, action, ms=ms, end=end), destination
    if op == "focus" and isinstance(target, semantics.ElementTarget):
        return target.focus(), destination
    if op == "blur":
        if not target.evaluate(semantics.BLUR, timeout=ms):
            raise E2EError("NODE_STALE", "blur target detached before dispatch")
        return None, destination
    if op in {"click", "double_click", "right_click", "long_press"}:
        return _perform_click_variant(engine, target, action, ms=ms, end=end), destination
    return getattr(target, op)(timeout=ms), destination


def _handle_closed_tab_after_commit(
    engine: Any,
    acted_page: Any,
    op: str,
    action: dict[str, Any],
    exc: Exception,
    may_have_committed: Any,
) -> bool:
    browser = acted_page.context.browser
    direct_input = op in VISUAL_OPS or (op == "press" and "target" not in action)
    if (
        acted_page.is_closed()
        and (may_have_committed(exc) or direct_input)
        and (browser is None or browser.is_connected())
        and any(not p.is_closed() for p, _ in engine._tabs.entries.values() if p is not acted_page)
    ):
        engine._tabs.refresh()
        engine._observation_id = engine._visual = None
        return True
    return False


def perform_action(
    engine: Any,
    action: dict[str, Any],
    *,
    timeout: float,
    input_target: Any = None,
    check_page: Any = None,
    record_relative: bool = False,
    destination_target: Any = None,
    may_have_committed: Any,
) -> Any:
    """Validate and execute one deterministic or agent action on the active page."""
    action = validate_action(action)
    end = time.monotonic() + timeout
    op, ms = action["op"], max(1, timeout * 1000)
    acted_page = engine.page
    target = destination = None
    try:
        handled, result = _perform_untargeted(
            engine, action, timeout=timeout, ms=ms, end=end,
            input_target=input_target, check_page=check_page, record_relative=record_relative,
        )
        if handled:
            return result
        target = input_target
        if target is None:
            target = (
                engine._pin_replay_target(action["target"], timeout=timeout)
                if check_page
                else engine.target(action["target"], timeout=timeout)
            )
        if check_page:
            check_page()
        if end - time.monotonic() <= 0:
            raise StepTimeout("STEP_TIMEOUT", "action deadline elapsed")
        result, destination = _perform_targeted_op(
            engine, target, action, ms=engine._actionable_ms(end), end=end,
            check_page=check_page, destination_target=destination_target,
        )
        return result
    except E2EError:
        raise
    except Exception as exc:
        if _handle_closed_tab_after_commit(engine, acted_page, op, action, exc, may_have_committed):
            return None
        raise engine.translate(exc, deadline_passed=time.monotonic() >= end) from None
    finally:
        if destination_target is None and isinstance(destination, semantics.ElementTarget):
            destination.handle.dispose()
        if input_target is None and isinstance(target, semantics.ElementTarget):
            target.handle.dispose()


def drag_elements(engine: Any, source: Any, destination: Any, *, end: float) -> None:
    """Drag between two element targets, scrolling minimally so both remain on screen."""
    viewport = engine._current_viewport(end=end)

    def center(target: Any) -> tuple[float, float]:
        box = target.bounding_box(timeout=engine._remaining_ms(end))
        if not box or box["width"] <= 0 or box["height"] <= 0:
            raise E2EError("NODE_STALE", "drag target is no longer visible")
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def on_screen(point: tuple[float, float]) -> bool:
        return 0 <= point[0] < viewport["width"] and 0 <= point[1] < viewport["height"]

    source.hover(timeout=engine._actionable_ms(end))
    if not on_screen(center(destination)):
        destination.evaluate(
            "el => el.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'})",
            timeout=engine._remaining_ms(end),
        )
        if on_screen(center(source)):
            source.hover(timeout=engine._actionable_ms(end))
    start, finish = center(source), center(destination)
    if not on_screen(start) or not on_screen(finish):
        raise E2EError("ACTION_FAILED", "drag source and destination cannot be shown in one viewport")
    drag_points(engine, start, finish, end=end)


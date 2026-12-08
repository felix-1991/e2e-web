"""Visual coordinate action execution and timed pointer drags for BrowserEngine."""

from __future__ import annotations

from contextlib import ExitStack, suppress
import hashlib
import time
from typing import Any

from . import semantics
from ._playwright import _bounded_playwright, dispatch_input
from .actions import POINT_CLICKS, POINT_DRAGS, RELATIVE_POINT_OPS
from .errors import E2EError, ReplayStale, StepTimeout

_SENSITIVE_FIELD_CHECK = (
    "el => el.matches('input[type=password i],[autocomplete~=current-password i],"
    "[autocomplete~=new-password i],[autocomplete~=\"one-time-code\" i]')"
)
_FOCUSABLE_CHECK = "el => el.tabIndex >= 0 || el.isContentEditable"


def _check_visual_text_target(
    engine: Any,
    css_x: int,
    css_y: int,
    *,
    end: float,
    replay: bool,
) -> None:
    with engine._at_point(css_x, css_y, end=end) as element:
        if element is not None and _bounded_playwright(element, "evaluate", _SENSITIVE_FIELD_CHECK, None, end=end):
            engine._recorded_pixels = engine._recorded_points = None
            raise E2EError("POLICY_DENIED", "use an authorized field target to enter sensitive text")
        if element is None or not _bounded_playwright(element, "evaluate", _FOCUSABLE_CHECK, None, end=end):
            engine._recorded_pixels = None
            if replay:
                raise ReplayStale("REPLAY_STALE", "recorded input point is no longer a replayable field")


def _perform_visual_element_op(
    engine: Any,
    op: str,
    action: dict[str, Any],
    css_x: int,
    css_y: int,
    *,
    end: float,
    check_position: Any,
) -> Any:
    with engine._at_point(css_x, css_y, end=end) as element:
        if op == "select_at":
            if element is None or not _bounded_playwright(
                element, "evaluate", "el => el.matches('select')", None, end=end,
            ):
                raise E2EError("LOCATOR_NOT_FOUND", "no native select at screenshot point")
            check_position()
            return engine._select(semantics.ElementTarget(element), action["value"], end=end)
        if op == "type_at":
            input_kind = (
                _bounded_playwright(element, "evaluate", semantics.FOCUSED_INPUT, None, end=end)
                if element is not None else None
            )
            if input_kind == "editable":
                check_position()
                return element.fill(action["value"], timeout=engine._remaining_ms(end))
            if input_kind == "keyboard":
                check_position()
                dispatch_input(engine.page.mouse, "click", css_x, css_y, end=end)
                check_position(clicked=True)
                return engine._type_focused(action["value"], replace=True, end=end)
            raise E2EError("LOCATOR_NOT_FOUND", "no editable input at screenshot point")
        if element is None:
            raise E2EError("LOCATOR_NOT_FOUND", "no interactive area at screenshot point")
        if _bounded_playwright(element, "evaluate", _FOCUSABLE_CHECK, None, end=end):
            check_position()
            return element.press(action["value"], timeout=engine._remaining_ms(end))
    check_position()
    dispatch_input(engine.page.mouse, "click", css_x, css_y, end=end)
    check_position(clicked=True)
    return dispatch_input(engine.page.keyboard, "press", action["value"], end=end)


def _dispatch_visual_mouse(
    engine: Any,
    op: str,
    action: dict[str, Any],
    css_x: int,
    css_y: int,
    points: list[tuple[int, int]],
    *,
    end: float,
    check_position: Any,
) -> None:
    check_position()
    if op == "hover_at":
        dispatch_input(engine.page.mouse, "move", css_x, css_y, end=end)
    elif op in POINT_DRAGS:
        engine._drag_points(*points, end=end, duration_ms=action.get("duration_ms", 250 if op == "swipe_at" else None))
    elif op in POINT_CLICKS:
        duration = action.get("duration_ms", 500) if op == "long_press_at" else 0
        if duration >= engine._remaining_ms(end):
            raise StepTimeout("STEP_TIMEOUT", "not enough time for the coordinate press")
        dispatch_input(
            engine.page.mouse, "click",
            css_x,
            css_y,
            button="right" if op == "right_click_at" else "left",
            click_count=2 if op == "double_click_at" else 1,
            delay=duration,
            end=end,
        )
    else:
        dispatch_input(engine.page.mouse, "click", css_x, css_y, end=end)
        if op == "type_at":
            check_position(clicked=True)
            engine._type_focused(action["value"], replace=False, end=end)


def _image_to_css(visual: dict[str, Any], px: int, py: int) -> tuple[int, int]:
    clamped_x = min(max(0, px), max(0, visual["width"] - 1))
    clamped_y = min(max(0, py), max(0, visual["height"] - 1))
    scale = visual.get("scale") or 1
    return (
        min(max(0, round(clamped_x / scale)), max(0, visual["css_width"] - 1)),
        min(max(0, round(clamped_y / scale)), max(0, visual["css_height"] - 1)),
    )


def _replay_anchored_visual(
    engine: Any,
    op: str,
    action: dict[str, Any],
    visual: dict[str, Any],
    *,
    end: float,
    check_position: Any,
) -> tuple[bool, Any, tuple[int, int] | None]:
    with ExitStack() as stack:
        relocated, verify_hits = engine._locate_points(action["point_anchors"], visual, end=end, stack=stack)
        check_position()
        if op in POINT_DRAGS:
            dispatch_input(engine.page.mouse, "move", *relocated[0], end=end)
            verify_hits()
            check_position()
            result = engine._drag_points(
                *relocated,
                moved=True,
                end=end,
                duration_ms=action.get("duration_ms", 250 if op == "swipe_at" else None),
            )
            return True, result, None
        if op == "hover_at":
            return True, dispatch_input(engine.page.mouse, "move", *relocated[0], end=end), None
        return False, None, relocated[0]


def perform_visual_action(
    engine: Any,
    action: dict[str, Any],
    *,
    timeout: float,
    replay: bool = False,
    record_relative: bool = False,
) -> Any:
    """Execute one coordinate-based visual action bound to the latest screenshot."""
    end = time.monotonic() + timeout
    visual = engine._visual
    engine._visual = None
    engine._recorded_points = engine._recorded_pixels = None
    if not visual or action["screenshot"] != visual["id"] or engine._visual_position() != visual["position"]:
        raise E2EError("NODE_STALE", "coordinate action requires the latest screenshot")

    def check_position(*, clicked: bool = False) -> None:
        if engine._visual_position() != visual["position"]:
            if clicked:
                raise E2EError("ACTION_MAY_HAVE_COMMITTED", "the coordinate click changed the page before keyboard input")
            raise E2EError("NODE_STALE", "page changed while preparing the coordinate action")
        engine._remaining_ms(end)

    current = engine._vision_image(timeout=timeout)
    if hashlib.sha256(current).hexdigest() != visual["digest"]:
        raise E2EError("NODE_STALE", "screen changed since screenshot; observe again")
    check_position()

    op = action["op"]
    css_x, css_y = _image_to_css(visual, action["x"], action["y"])
    points = (
        [(css_x, css_y), _image_to_css(visual, action["to_x"], action["to_y"])]
        if op in POINT_DRAGS
        else [(css_x, css_y)]
    )
    engine._recorded_pixels = engine._pixel_signature(visual)

    if replay and action.get("point_anchors"):
        done, result, relocated = _replay_anchored_visual(engine, op, action, visual, end=end, check_position=check_position)
        if done:
            return result
        if relocated is not None:
            css_x, css_y = relocated

    if record_relative and op in RELATIVE_POINT_OPS and not engine._observation_truncated:
        anchors = [engine._record_point(point, end=end) for point in points]
        if all(anchors):
            engine._recorded_points = anchors
    if op in {"type_at", "press_at"}:
        _check_visual_text_target(engine, css_x, css_y, end=end, replay=replay)
    if op in {"select_at", "press_at"} or (op == "type_at" and action.get("replace")):
        return _perform_visual_element_op(engine, op, action, css_x, css_y, end=end, check_position=check_position)

    _dispatch_visual_mouse(engine, op, action, css_x, css_y, points, end=end, check_position=check_position)
    return None


def drag_points(
    engine: Any,
    source: tuple[float, float],
    destination: tuple[float, float],
    *,
    moved: bool = False,
    end: float,
    duration_ms: int | None = None,
) -> None:
    """Drag between two CSS viewport points with optional timed swipe interpolation."""
    mouse = engine.page.mouse
    if duration_ms is not None and duration_ms >= engine._remaining_ms(end):
        raise StepTimeout("STEP_TIMEOUT", "not enough time for the coordinate gesture")
    if not moved:
        dispatch_input(mouse, "move", *source, end=end)
    engine._remaining_ms(end)
    try:
        dispatch_input(mouse, "down", end=end)
        if duration_ms is None:
            dispatch_input(mouse, "move", *destination, steps=10, end=end)
        else:
            start = time.monotonic()
            steps = max(2, min(120, round(duration_ms / 16)))
            for step in range(1, steps + 1):
                fraction = step / steps
                wake = start + duration_ms * fraction / 1000
                time.sleep(max(0, min(wake, end) - time.monotonic()))
                dispatch_input(
                    mouse, "move",
                    source[0] + (destination[0] - source[0]) * fraction,
                    source[1] + (destination[1] - source[1]) * fraction,
                    end=end,
                )
        dispatch_input(mouse, "move", *destination, end=end)
        dispatch_input(mouse, "up", end=end)
    except BaseException as exc:
        with suppress(Exception):
            dispatch_input(mouse, "up", end=time.monotonic() + 0.1)
        if isinstance(exc, StepTimeout):
            raise E2EError("ACTION_MAY_HAVE_COMMITTED", "drag timed out after the pointer sequence started") from None
        raise

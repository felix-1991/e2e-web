"""Deterministic pointer, touch, swipe, and scroll-until-visible helpers for WebScreen and WebLocator."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import time
from typing import Any

from ._playwright import dispatch_input
from .browser_actions import drag_points
from .errors import E2EError, StepTimeout
from .locator_expectations import LocatorMatch
from .poll_samples import sleep_poll

VALID_MODIFIERS = frozenset({"Alt", "Control", "ControlOrMeta", "Meta", "Shift"})
VALID_DIRECTIONS = frozenset({"up", "down", "left", "right"})
VALID_MOMENTUMS = frozenset({"none", "slow", "fast"})
_DIRECTION_AXES: dict[str, tuple[int, int]] = {
    "up": (0, -1),
    "down": (0, 1),
    "left": (-1, 0),
    "right": (1, 0),
}
_MOMENTUM_RATIOS: dict[str, float] = {"none": 0.5, "slow": 0.75, "fast": 1.5}


def _finite_non_negative(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise E2EError("INVALID_ARGUMENT", f"{label} requires finite non-negative coordinates")
    return float(value)


def parse_point(x_or_point: Any, y: float | None = None, *, label: str = "point") -> tuple[float, float]:
    """Normalize ``(x, y)``, ``((x, y),)``, or ``({"x": x, "y": y},)`` to a finite non-negative tuple."""
    if y is not None:
        return _finite_non_negative(x_or_point, label), _finite_non_negative(y, label)
    if isinstance(x_or_point, Mapping):
        if "x" not in x_or_point or "y" not in x_or_point:
            raise E2EError("INVALID_ARGUMENT", f"{label} mapping must contain 'x' and 'y'")
        return _finite_non_negative(x_or_point["x"], label), _finite_non_negative(x_or_point["y"], label)
    if isinstance(x_or_point, (tuple, list)) and len(x_or_point) == 2:
        return _finite_non_negative(x_or_point[0], label), _finite_non_negative(x_or_point[1], label)
    raise E2EError("INVALID_ARGUMENT", f"{label} requires (x, y) coordinates or {{'x': x, 'y': y}}")


def validate_modifiers(modifiers: Sequence[str] | None, api: str) -> list[str] | None:
    """Validate distinct key modifier names for deterministic click variants."""
    if modifiers is None:
        return None
    if isinstance(modifiers, (str, bytes)) or not isinstance(modifiers, Sequence):
        raise E2EError("INVALID_ARGUMENT", f"{api}() modifiers must be a sequence of key modifiers")
    seen: list[str] = []
    for item in modifiers:
        if not isinstance(item, str) or item not in VALID_MODIFIERS:
            allowed = ", ".join(sorted(VALID_MODIFIERS))
            raise E2EError("INVALID_ARGUMENT", f"{api}() modifier {item!r} is not one of {allowed}")
        if item in seen:
            raise E2EError("INVALID_ARGUMENT", f"{api}() names modifier {item!r} more than once")
        seen.append(item)
    return seen or None


def validate_long_press_duration(duration: float | None) -> float:
    """Validate long-press hold duration in seconds (0.1s to 10.0s, default 0.5s)."""
    if duration is None:
        return 0.5
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration):
        raise E2EError("INVALID_ARGUMENT", "long_press duration must be a finite number of seconds")
    if not 0.1 <= duration <= 10.0:
        raise E2EError("INVALID_ARGUMENT", f"long_press duration must be between 0.1 and 10.0 seconds, got {duration}")
    return float(duration)


def validate_swipe_duration(duration: float | None) -> int | None:
    """Validate swipe path duration in seconds (0.016s to 10.0s) and return milliseconds."""
    if duration is None:
        return None
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration):
        raise E2EError("INVALID_ARGUMENT", "swipe duration must be a finite number of seconds")
    if not 0.016 <= duration <= 10.0:
        raise E2EError("INVALID_ARGUMENT", f"swipe duration must be between 0.016 and 10.0 seconds, got {duration}")
    return round(duration * 1000)


def validate_direction(direction: Any) -> str:
    if not isinstance(direction, str) or direction not in VALID_DIRECTIONS:
        raise E2EError("INVALID_ARGUMENT", "direction must be one of 'up', 'down', 'left', 'right'")
    return direction


def validate_momentum(momentum: Any) -> str:
    if not isinstance(momentum, str) or momentum not in VALID_MOMENTUMS:
        raise E2EError("INVALID_ARGUMENT", "momentum must be one of 'none', 'slow', 'fast'")
    return momentum


def perform_point_tap(engine: Any, x: float, y: float, *, double: bool = False, end: float) -> None:
    """Click or double-click a viewport point in CSS pixels."""
    dispatch_input(engine.page.mouse, "dblclick" if double else "click", round(x), round(y), end=end)


def perform_viewport_swipe(engine: Any, direction: str, momentum: str, *, end: float) -> None:
    """Scroll the active viewport by one screen-sized wheel gesture in ``direction``."""
    axis_x, axis_y = _DIRECTION_AXES[validate_direction(direction)]
    ratio = _MOMENTUM_RATIOS[validate_momentum(momentum)]
    size = engine._current_viewport(end=end)
    engine._wheel_rendered(axis_x * size["width"] * ratio, axis_y * size["height"] * ratio, end=end)


def perform_path_swipe(
    engine: Any,
    start: tuple[float, float],
    finish: tuple[float, float],
    *,
    duration_ms: int | None,
    end: float,
) -> None:
    """Drag the pointer from ``start`` to ``finish`` in CSS pixels."""
    drag_points(
        engine,
        (round(start[0]), round(start[1])),
        (round(finish[0]), round(finish[1])),
        end=end,
        duration_ms=duration_ms,
    )


def perform_element_swipe(engine: Any, locator: Any, direction: str, momentum: str, *, end: float) -> None:
    """Scroll an element container by a wheel gesture sized to its own bounding box."""
    axis_x, axis_y = _DIRECTION_AXES[validate_direction(direction)]
    ratio = _MOMENTUM_RATIOS[validate_momentum(momentum)]
    engine._scroll_target(locator, axis_x, axis_y, end=end, ratio=ratio)


def scroll_until_locator_visible(
    engine: Any,
    target: Any,
    *,
    scope_locator: Any = None,
    direction: str = "down",
    momentum: str = "slow",
    end: float,
) -> None:
    """Repeatedly swipe the viewport (or ``scope_locator``) until ``target_locator`` is visible."""
    direction = validate_direction(direction)
    momentum = validate_momentum(momentum)
    condition = LocatorMatch.create("to_be_visible", (), ignore_case=None)
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise E2EError("LOCATOR_NOT_FOUND", "target did not become visible while scrolling")
        try:
            if target._sample(condition, engine, remaining)[0] is True:
                locator = target._resolve(engine, end=end)
                locator.scroll_into_view_if_needed(timeout=engine._remaining_ms(end))
                return
            if scope_locator is None:
                perform_viewport_swipe(engine, direction, momentum, end=end)
            else:
                perform_element_swipe(engine, scope_locator, direction, momentum, end=end)
        except StepTimeout as exc:
            raise E2EError("LOCATOR_NOT_FOUND", "target did not become visible while scrolling") from exc
        sleep_poll(target._session, min(0.05, end - time.monotonic()))

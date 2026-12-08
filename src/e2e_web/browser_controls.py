"""Guarded deterministic keyboard, mouse, and computed-style helpers."""

from __future__ import annotations

from collections.abc import Sequence
import math
import re
import time
from typing import Any

from ._playwright import dispatch_input
from .errors import E2EError
from .types import Secret

COMPUTED_STYLE_PROPERTIES: tuple[str, ...] = (
    "color",
    "background-color",
    "font-size",
    "font-weight",
    "font-style",
    "text-align",
    "text-decoration-line",
    "display",
    "visibility",
    "opacity",
)
_COMPUTED_STYLE_SET = frozenset(COMPUTED_STYLE_PROPERTIES)
_CSS_PROPERTY_NAME = re.compile(r"^[a-z-][a-z0-9-]*$|^--[A-Za-z0-9_-]+$")


def validate_computed_style_properties(
    properties: Sequence[str],
    *,
    strict: bool = False,
) -> list[str]:
    """Validate and deduplicate requested CSS property names."""
    if isinstance(properties, (str, bytes)) or not isinstance(properties, Sequence) or not properties:
        raise E2EError("INVALID_ARGUMENT", "properties must be a non-empty sequence of CSS property names")
    seen: set[str] = set()
    requested: list[str] = []
    for prop in properties:
        if not isinstance(prop, str) or not _CSS_PROPERTY_NAME.fullmatch(prop):
            raise E2EError("INVALID_ARGUMENT", f"invalid CSS property name: {prop!r}")
        if strict and prop not in _COMPUTED_STYLE_SET:
            allowed = ", ".join(COMPUTED_STYLE_PROPERTIES)
            raise E2EError("INVALID_ARGUMENT", f"style must list only supported properties: {allowed}")
        if prop not in seen:
            seen.add(prop)
            requested.append(prop)
    return requested


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise E2EError("INVALID_ARGUMENT", f"{label} must be a non-empty string")
    return value


def _require_finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise E2EError("INVALID_ARGUMENT", f"{label} must be a finite number")
    return float(value)


class BrowserKeyboard:
    """Viewport-level keyboard facade wired into session steps, recovery, and error latching."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def press(self, key: str, *, timeout: float | None = None) -> None:
        """Send one key press to whatever holds focus."""
        validated = _require_non_empty_str(key, "keyboard.press key")
        self._session._deterministic(
            "keyboard.press",
            lambda engine, left: dispatch_input(engine.page.keyboard, "press", validated, end=time.monotonic() + left),
            timeout=timeout,
            retry=False,
            label=validated,
        )

    def down(self, key: str, *, timeout: float | None = None) -> None:
        """Hold one key down until ``up()`` releases it."""
        validated = _require_non_empty_str(key, "keyboard.down key")
        self._session._deterministic(
            "keyboard.down",
            lambda engine, left: dispatch_input(engine.page.keyboard, "down", validated, end=time.monotonic() + left),
            timeout=timeout,
            retry=False,
            label=validated,
        )

    def up(self, key: str, *, timeout: float | None = None) -> None:
        """Release a held key."""
        validated = _require_non_empty_str(key, "keyboard.up key")
        self._session._deterministic(
            "keyboard.up",
            lambda engine, left: dispatch_input(engine.page.keyboard, "up", validated, end=time.monotonic() + left),
            timeout=timeout,
            retry=False,
            label=validated,
        )

    def type(self, text: str, *, timeout: float | None = None) -> None:
        """Type plain text into whatever currently holds focus."""
        if isinstance(text, Secret):
            raise E2EError("INVALID_ARGUMENT", "keyboard.type does not accept a Secret; use fill_secret() instead")
        if not isinstance(text, str):
            raise E2EError("INVALID_ARGUMENT", "keyboard.type text must be a string")
        self._session._deterministic(
            "keyboard.type",
            lambda engine, left: dispatch_input(engine.page.keyboard, "type", text, end=time.monotonic() + left),
            timeout=timeout,
            retry=False,
            label=f"{len(text)} chars",
        )


_MOUSE_BUTTONS = frozenset({"left", "right", "middle"})


def _require_mouse_options(button: str, click_count: int) -> dict[str, Any]:
    if button not in _MOUSE_BUTTONS:
        raise E2EError("INVALID_ARGUMENT", "mouse button must be 'left', 'right', or 'middle'")
    if type(click_count) is not int or click_count < 1:
        raise E2EError("INVALID_ARGUMENT", "mouse click_count must be a positive integer")
    return {"button": button, "click_count": click_count}


class BrowserMouse:
    """Viewport-level mouse facade wired into session steps, recovery, and error latching."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def move(self, x: float, y: float, *, steps: int | None = None, timeout: float | None = None) -> None:
        """Move the pointer to CSS viewport coordinates ``(x, y)``."""
        px = _require_finite_number(x, "mouse.move x")
        py = _require_finite_number(y, "mouse.move y")
        kwargs: dict[str, Any] = {}
        if steps is not None:
            if type(steps) is not int or steps < 1:
                raise E2EError("INVALID_ARGUMENT", "mouse.move steps must be a positive integer")
            kwargs["steps"] = steps
        self._session._deterministic(
            "mouse.move",
            lambda engine, left: dispatch_input(engine.page.mouse, "move", px, py, end=time.monotonic() + left, **kwargs),
            timeout=timeout,
            retry=False,
        )

    def wheel(self, delta_x: float, delta_y: float, *, timeout: float | None = None) -> None:
        """Dispatch a mouse wheel event by ``(delta_x, delta_y)`` CSS pixels."""
        dx = _require_finite_number(delta_x, "mouse.wheel delta_x")
        dy = _require_finite_number(delta_y, "mouse.wheel delta_y")
        self._session._deterministic(
            "mouse.wheel",
            lambda engine, left: dispatch_input(engine.page.mouse, "wheel", dx, dy, end=time.monotonic() + left),
            timeout=timeout,
            retry=False,
        )

    def down(
        self,
        *,
        button: str = "left",
        click_count: int = 1,
        timeout: float | None = None,
    ) -> None:
        """Press a mouse button (defaults to primary left button)."""
        kwargs = _require_mouse_options(button, click_count)
        self._session._deterministic(
            "mouse.down",
            lambda engine, left: dispatch_input(engine.page.mouse, "down", end=time.monotonic() + left, **kwargs),
            timeout=timeout,
            retry=False,
        )

    def up(
        self,
        *,
        button: str = "left",
        click_count: int = 1,
        timeout: float | None = None,
    ) -> None:
        """Release a mouse button (defaults to primary left button)."""
        kwargs = _require_mouse_options(button, click_count)
        self._session._deterministic(
            "mouse.up",
            lambda engine, left: dispatch_input(engine.page.mouse, "up", end=time.monotonic() + left, **kwargs),
            timeout=timeout,
            retry=False,
        )

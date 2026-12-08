"""Viewport point validation and observed targets for a whole-step executor."""

from __future__ import annotations

import math
import time
from typing import Any

from .browser_elements import _bounded_playwright
from .errors import E2EError

_OBSERVED_ANCESTOR = """(el, ids) => {
    const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
    const listed = new Set(ids);
    for (let node = el; node; node = semantic.flatParentOf(node)) {
        const id = semantic.idOf(node);
        if (listed.has(id)) return id;
    }
    return null;
}"""


def viewport_point(x: float, y: float, viewport: dict[str, Any]) -> tuple[float, float]:
    if any(type(value) not in (float, int) or not math.isfinite(value) for value in (x, y)):
        raise E2EError("INVALID_ARGUMENT", "viewport coordinates must be finite numbers")
    return (
        min(max(x, 0), max(viewport["width"] - 1, 0)),
        min(max(y, 0), max(viewport["height"] - 1, 0)),
    )


def describe_hit(engine: Any, point: tuple[float, float], observation: dict[str, Any], *, end: float) -> dict[str, Any]:
    engine.check_observed_page(observation["id"])
    listed = {node["id"]: node for node in observation.get("nodes", ())}
    with engine._at_point(*point, end=end) as element:
        under = _ancestor_id(element, list(listed), end=end)
    with engine._point_owner(point, end=end) as owner:
        control = _ancestor_id(owner, list(listed), end=end)
    if listed.get(control, {}).get("disabled"):
        control = None
    engine.check_observed_page(observation["id"])
    label = listed.get(control or under, {}).get("name")
    summary = f"Point ({point[0]:g}, {point[1]:g})"
    if label:
        summary = f"{summary} on {label}"
    return {"point": {"x": point[0], "y": point[1]}, "control": control, "under": under, "summary": summary}


def _ancestor_id(element: Any, listed: list[str], *, end: float) -> str | None:
    if element is None:
        return None
    return _bounded_playwright(element, "evaluate", _OBSERVED_ANCESTOR, listed, end=end)


def inspect_point(engine: Any, x: float, y: float, observation: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    point = viewport_point(x, y, observation["viewport"])
    return describe_hit(engine, point, observation, end=time.monotonic() + timeout)

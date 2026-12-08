"""Resolve screenshot targets and dynamic masks under one browser deadline."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import math
import time
from typing import Any

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeout

from . import semantics
from ._playwright import _bounded_playwright
from ._utils import png_size
from .errors import E2EError, StepTimeout
from .visual_baselines import fill_png_boxes, parse_hex_color
from .web_locator import WebLocator


def validate_mask_locators(
    session: Any,
    mask: Sequence[Any] | None,
    mask_color: str,
) -> tuple[tuple[Any, ...], tuple[int, int, int]]:
    """Validate screenshot ``mask`` locators and ``#rrggbb`` ``mask_color``."""
    rgb = parse_hex_color(mask_color)
    if mask is None:
        return (), rgb
    if isinstance(mask, (str, bytes)) or not isinstance(mask, Sequence):
        raise E2EError("INVALID_ARGUMENT", "mask must be a sequence of locators")
    validated: list[Any] = []
    for item in mask:
        if isinstance(item, WebLocator):
            if item._session is not session:
                raise E2EError("INVALID_ARGUMENT", "mask locators must belong to the assertion's Web session")
            validated.append(item)
            continue
        if callable(getattr(item, "bounding_box", None)) and callable(getattr(item, "count", None)):
            validated.append(item)
            continue
        raise E2EError("INVALID_ARGUMENT", "each mask entry must be a WebLocator or Playwright Locator")
    return tuple(validated), rgb


def _is_locator_visible(locator: Any, *, end: float) -> bool:
    if not isinstance(locator, Locator):
        return True
    try:
        return bool(_bounded_playwright(
            locator,
            "evaluate",
            "el => { const s = globalThis[Symbol.for('e2e.web.semantic.v1')]; "
            "return s?.renderedVisible ? s.renderedVisible(el) : (s?.visible ? s.visible(el) : true); }",
            None,
            end=end,
        ))
    except Exception:
        return bool(_bounded_playwright(locator, "is_visible", timeout=None, end=end))


def _scale_boxes_to_png(
    raw: bytes, boxes: list[dict[str, float]], css_size: tuple[float, float] | None,
) -> list[dict[str, float]]:
    if not boxes or css_size is None or css_size[0] <= 0 or css_size[1] <= 0:
        return boxes
    try:
        pw, ph = png_size(raw[:24])
    except Exception:
        return boxes
    sx, sy = pw / css_size[0], ph / css_size[1]
    if abs(sx - 1.0) < 0.01 and abs(sy - 1.0) < 0.01:
        return boxes
    return [
        {"x": b["x"] * sx, "y": b["y"] * sy, "width": b["width"] * sx, "height": b["height"] * sy}
        for b in boxes
    ]


def _collect_mask_boxes(
    session: Any,
    resolved_target: Any,
    mask_locators: tuple[Any, ...],
    *,
    clip: dict[str, float] | None = None,
    end: float,
) -> list[dict[str, float]]:
    if not mask_locators:
        return []
    origin = clip
    if origin is None and callable(getattr(resolved_target, "bounding_box", None)):
        origin = resolved_target.bounding_box(timeout=_milliseconds_left(end))
    origin_x, origin_y = (origin["x"], origin["y"]) if origin is not None else (0.0, 0.0)
    page = resolved_target.page if isinstance(resolved_target, Locator) else resolved_target
    boxes: list[dict[str, float]] = []
    for mask_item in mask_locators:
        locator = mask_item
        if isinstance(mask_item, WebLocator):
            locator = mask_item._resolve(session._require_browser("to_have_screenshot"), end=end)
        if isinstance(locator, Locator) and isinstance(page, Page) and locator.page is not page:
            raise E2EError("INVALID_ARGUMENT", "mask locators must belong to the screenshot's page")
        count = _bounded_playwright(locator, "count", end=end)
        for index in range(count):
            match = locator.nth(index)
            if not _is_locator_visible(match, end=end):
                continue
            box = match.bounding_box(timeout=_milliseconds_left(end))
            if box is None or box["width"] <= 0 or box["height"] <= 0:
                continue
            boxes.append({
                "x": float(box["x"]) - origin_x,
                "y": float(box["y"]) - origin_y,
                "width": float(box["width"]),
                "height": float(box["height"]),
            })
    return boxes


def _milliseconds_left(end: float) -> float:
    from .browser import BrowserEngine

    return BrowserEngine._remaining_ms(end)


def make_screenshot_capture(
    session: Any,
    resolve_target: Callable[[float], Any],
    *,
    viewport_subject: bool,
    mask_locators: tuple[Any, ...],
    mask_rgb: tuple[int, int, int],
) -> Callable[[Any], bytes | None]:
    """Capture and mask a CSS-pixel image, keeping track of the subject's initial scroll."""
    from .browser import BrowserEngine

    scrolled_position = None

    def capture(left: float) -> bytes | None:
        nonlocal scrolled_position
        end = time.monotonic() + left
        target = resolve_target(end)
        engine = session.engine
        if viewport_subject and isinstance(engine, BrowserEngine) and isinstance(target, Locator):
            page = target.page
            position = engine._visual_position()
            try:
                clip, scrolled = _locator_clip(target, engine, scroll=position != scrolled_position, end=end)
                if scrolled:
                    scrolled_position = position
                if clip is None:
                    return None
                boxes = _collect_mask_boxes(session, page, mask_locators, clip=clip, end=end)
                raw = engine.screenshot(target=page, timeout=_milliseconds_left(end) / 1000, clip=clip)
            except PlaywrightTimeout as exc:
                raise StepTimeout("STEP_TIMEOUT", "screenshot deadline elapsed") from exc
            if engine._visual_position() != position:
                return None
            scaled = _scale_boxes_to_png(raw, boxes, (clip["width"], clip["height"]))
            return fill_png_boxes(raw, scaled, mask_rgb) if scaled else raw
        left = _milliseconds_left(end) / 1000
        if isinstance(engine, BrowserEngine):
            if target is engine.page:
                raw = engine.screenshot(timeout=left)
            elif isinstance(target, (Locator, Page)):
                raw = engine.screenshot(target=target, timeout=left)
            else:
                raw = _fallback_screenshot(target, left)
        else:
            raw = _fallback_screenshot(target, left)
        if not mask_locators:
            return raw
        boxes = _collect_mask_boxes(session, target, mask_locators, end=end)
        return fill_png_boxes(raw, boxes, mask_rgb) if boxes else raw

    return lambda deadline: session._read_browser(deadline, capture)


def _locator_clip(
    locator: Locator, engine: Any, *, scroll: bool, end: float,
) -> tuple[dict[str, float] | None, bool]:
    count = _bounded_playwright(locator, "count", end=end)
    if count > 1:
        raise E2EError("LOCATOR_AMBIGUOUS", "screenshot locator matched multiple elements")
    if not count or not _is_locator_visible(locator, end=end):
        return None, False
    if scroll:
        locator.scroll_into_view_if_needed(timeout=_milliseconds_left(end))
    box = locator.bounding_box(timeout=_milliseconds_left(end))
    if box is None:
        return None, scroll
    viewport = engine._current_viewport(end=end)
    left, top = max(0, math.floor(box["x"])), max(0, math.floor(box["y"]))
    right = min(viewport["width"], math.ceil(box["x"] + box["width"]))
    bottom = min(viewport["height"], math.ceil(box["y"] + box["height"]))
    if right <= left or bottom <= top:
        return None, scroll
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}, scroll


def _fallback_screenshot(target: Any, timeout: float) -> bytes:
    screenshot_fn = getattr(target, "screenshot", None)
    if not callable(screenshot_fn):
        raise E2EError("INVALID_ARGUMENT", "to_have_screenshot requires a Playwright Page or Locator")
    return screenshot_fn(timeout=max(1, timeout * 1000))



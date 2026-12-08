"""Masked screenshot capture, caret hiding, vision tokens, and relative point anchors."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager, suppress
import hashlib
import re
import time
from typing import Any
import uuid

from playwright.sync_api import Error as PlaywrightError, Locator, TimeoutError as PlaywrightTimeout

from . import semantics
from ._playwright import _bounded_playwright, dispose_handle
from ._utils import png_size
from .browser_locators import SEMANTIC_IDENTITY
from .browser_observation import readable_frame
from .errors import E2EError, StepTimeout
from .image import MAX_SCREENSHOT_LONG_SIDE, downscale_png
from .shadow import ClosedRoots

_FOCUS_STYLE = (
    "@layer e2e_capture { :where(input,textarea,select):where(:focus-visible) { outline-style: solid } }"
)
_NAVIGATION_RACE = re.compile(
    r"execution context was destroyed|because of a navigation|navigating and changing the content|"
    r"frame (?:was |got )?detached|node is detached from document",
    re.IGNORECASE,
)
_NAVIGATION_EVENT_GRACE = 0.25
_SEMANTIC_ID = "el => globalThis[Symbol.for('e2e.web.semantic.v1')].idOf(el)"


def _hide_frame_caret(frame: Any, capture_stack: ExitStack, *, end: float) -> None:
    caret_end = min(end, time.monotonic() + 1.0)
    try:
        undo = _bounded_playwright(
            frame,
            "evaluate_handle",
            f"() => ({semantics.HIDE_CARET})()",
            None,
            end=caret_end,
        )
    except (PlaywrightError, StepTimeout):
        return

    def restore_caret(handle: Any = undo) -> None:
        cleanup_end = max(end, time.monotonic() + 1.0)
        with suppress(PlaywrightError, StepTimeout):
            _bounded_playwright(handle, "evaluate", "show => show()", None, end=cleanup_end)
        with suppress(PlaywrightError, StepTimeout):
            _bounded_playwright(handle, "dispose", end=cleanup_end)

    capture_stack.callback(restore_caret)


def _prepare_frame_masks(
    engine: Any,
    page: Any,
    roots: ClosedRoots,
    capture_stack: ExitStack,
    *,
    selector: str,
    end: float,
) -> list[Any]:
    masks: list[Any] = []
    for frame in page.frames:
        if frame.parent_frame is not None and not frame.url:
            owner = None
            try:
                owner = _bounded_playwright(frame, "frame_element", end=end)
                if not readable_frame(frame, owner, end=end):
                    continue
            except (PlaywrightError, StepTimeout):
                pass
            finally:
                if owner is not None:
                    with suppress(PlaywrightError, StepTimeout):
                        _bounded_playwright(owner, "dispose", end=end)
        if roots.prepare(frame, end=end, verify_masks=not engine.masked_vision):
            raise E2EError("POLICY_DENIED", "cannot mask a secure field in a closed root on this borrowed page")
        masks.append(frame.locator(selector))
        engine._remaining_ms(end)
        _hide_frame_caret(frame, capture_stack, end=end)
    return masks


def capture_screenshot(
    engine: Any, *, timeout: float, target: Any = None, clip: dict[str, float] | None = None,
) -> bytes:
    """Capture a viewport or element PNG with secure fields masked and carets hidden."""
    end = time.monotonic() + timeout
    target = engine.page if target is None else target
    page = target.page if isinstance(target, Locator) else target
    if page is not engine.page and all(page is not tab_page for tab_page, _ in engine._tabs.entries.values()):
        raise E2EError("INVALID_ARGUMENT", "the screenshot target must belong to a tab in this session")
    clip_options = {"clip": clip} if clip is not None else {}
    selector = "e2e_private=fields" if engine.masked_vision else semantics.SECURE_FIELD_SELECTOR
    changed = False

    def frame_changed(_: Any) -> None:
        nonlocal changed
        changed = True

    with ExitStack() as listeners:
        for event in ("framenavigated", "frameattached", "framedetached"):
            page.on(event, frame_changed)
            listeners.callback(page.remove_listener, event, frame_changed)
        while True:
            engine._remaining_ms(end)
            changed = False
            try:
                with ExitStack() as capture_stack:
                    roots = capture_stack.enter_context(ClosedRoots(page, engine.test_id_attribute))
                    masks = _prepare_frame_masks(engine, page, roots, capture_stack, selector=selector, end=end)
                    image = target.screenshot(
                        timeout=engine._remaining_ms(end),
                        scale="css",
                        animations="disabled",
                        caret="initial",
                        mask=masks,
                        mask_color="#000000",
                        style=_FOCUS_STYLE,
                        **clip_options,
                    )
                    if not changed and not roots.changed(end=end):
                        return image
            except PlaywrightTimeout:
                raise StepTimeout("STEP_TIMEOUT", "screenshot deadline elapsed") from None
            except PlaywrightError as exc:
                if page.is_closed() or not _NAVIGATION_RACE.search(str(exc)):
                    raise
                if not changed and (grace := min(_NAVIGATION_EVENT_GRACE, end - time.monotonic())) > 0:
                    page._sync(asyncio.sleep(grace))
                if not changed:
                    raise


def capture_vision_token(engine: Any, *, timeout: float) -> tuple[bytes, dict[str, Any]]:
    """Issue a one-use screenshot token with image-pixel coordinates and scale."""
    end = time.monotonic() + timeout
    engine._visual = None
    captured = None
    for _ in range(3):
        position = engine._visual_position()
        data = engine.screenshot(timeout=engine._remaining_ms(end) / 1000)
        if engine._visual_position() != position:
            continue
        if captured == (position, data):
            break
        captured = position, data
    if captured is None:
        raise E2EError("NODE_STALE", "page changed while capturing the screenshot")
    position, data = captured
    data = downscale_png(data, MAX_SCREENSHOT_LONG_SIDE)
    width, height = png_size(data[:24])
    size = _bounded_playwright(
        engine.page, "evaluate", "({width:innerWidth,height:innerHeight})", None, end=end,
    )
    if engine._visual_position() != position:
        raise E2EError("NODE_STALE", "page changed while capturing the screenshot")
    scale = width / size["width"] if size.get("width") else 1
    engine._visual = {
        "id": uuid.uuid4().hex,
        "digest": hashlib.sha256(data).hexdigest(),
        "position": position,
        "url": engine.page.url,
        "frame_urls": [url for _, url, _ in position[1]],
        "width": width,
        "height": height,
        "css_width": size["width"],
        "css_height": size["height"],
        "scale": scale,
    }
    return data, {k: engine._visual[k] for k in ("id", "width", "height", "scale")}


@contextmanager
def element_at_point(engine: Any, x: float, y: float, *, end: float):
    """Hit-test CSS viewport coordinates through nested iframes and closed shadow roots."""
    page = engine.page
    frame, point = page.main_frame, {"x": x, "y": y}
    with ExitStack() as stack:
        roots = stack.enter_context(ClosedRoots(page, engine.test_id_attribute))
        for _ in range(engine.observation.max_depth + 1):
            roots.prepare(frame, end=end)
            semantics.install(
                frame,
                timeout=engine._remaining_ms(end) / 1000,
                test_id_attribute=engine.test_id_attribute,
            )
            handle = _bounded_playwright(frame, "evaluate_handle", semantics.ELEMENT_AT, point, end=end)
            stack.callback(dispose_handle, handle, end=end)
            element = handle.as_element()
            child = _bounded_playwright(element, "content_frame", end=end) if element is not None else None
            if child is None:
                yield element
                return
            point = _bounded_playwright(element, "evaluate", semantics.FRAME_POINT, point, end=end)
            if point is None:
                break
            frame = child
        yield None


@contextmanager
def point_owner(engine: Any, point: tuple[float, float], *, end: float):
    """Resolve the semantic owning control behind a CSS viewport point."""
    with element_at_point(engine, *point, end=end) as hit:
        if hit is None:
            yield None
            return
        owner = _bounded_playwright(
            hit, "evaluate_handle", "el => globalThis[Symbol.for('e2e.web.semantic.v1')].pointOwner(el)", None, end=end,
        )
        try:
            yield owner.as_element()
        finally:
            dispose_handle(owner, end=end)


def record_point_anchor(engine: Any, point: tuple[float, float], *, end: float) -> dict[str, Any] | None:
    """Record element-relative coordinates when a viewport point hits a uniquely relocatable control."""
    with point_owner(engine, point, end=end) as element:
        if element is None:
            return None
        node_id = _bounded_playwright(element, "evaluate", _SEMANTIC_ID, None, end=end)
        node = engine._nodes.get(node_id)
        if not node or node.get("secure") or not (
            node.get("name") or node.get("test_id") or node.get("placeholder") or node.get("text")
        ):
            return None
        live = _bounded_playwright(element, "evaluate", semantics.DESCRIBE, None, end=end)
        if live.get("secure") or any(
            live.get(key) != node.get(key) for key in ("role", "name", "test_id", *SEMANTIC_IDENTITY, "description")
        ):
            return None
        recorded = engine.record_action({"op": "click", "target": {"by": "ref", "value": node_id}})
        if not recorded:
            return None
        box = _bounded_playwright(element, "bounding_box", end=end)
        if not box or min(box["width"], box["height"]) <= 0:
            return None
        x = (point[0] - box["x"]) / box["width"]
        y = (point[1] - box["y"]) / box["height"]
        if 0 <= x <= 1 and 0 <= y <= 1:
            return {"target": recorded["target"], "x": x, "y": y}
        return None


def locate_point_anchors(
    engine: Any,
    anchors: list[dict[str, Any]],
    visual: dict[str, Any],
    *,
    end: float,
    stack: ExitStack,
) -> tuple[list[tuple[int, int]], Any]:
    """Pin point anchors and return relocated CSS points plus a hit-verification callback."""
    points: list[tuple[int, int]] = []
    owners: list[tuple[Any, Any]] = []
    for anchor in anchors:
        target = engine.target(anchor["target"], timeout=engine._remaining_ms(end) / 1000)
        element = target.handle
        stack.callback(dispose_handle, element, end=end)
        box = _bounded_playwright(element, "bounding_box", end=end)
        if not box or min(box["width"], box["height"]) <= 0:
            raise E2EError("LOCATOR_NOT_FOUND", "recorded point target has no usable box")
        point = (box["x"] + anchor["x"] * box["width"], box["y"] + anchor["y"] * box["height"])
        if not (0 <= point[0] < visual["css_width"] and 0 <= point[1] < visual["css_height"]):
            raise E2EError("LOCATOR_NOT_FOUND", "recorded point is outside the current viewport")
        points.append(
            (
                min(max(0, round(point[0])), max(0, visual["css_width"] - 1)),
                min(max(0, round(point[1])), max(0, visual["css_height"] - 1)),
            )
        )
        owners.append(
            (
                _bounded_playwright(element, "owner_frame", end=end),
                _bounded_playwright(element, "evaluate", _SEMANTIC_ID, None, end=end),
            )
        )

    def verify_hits() -> None:
        for point, (frame, node_id) in zip(points, owners, strict=True):
            with point_owner(engine, point, end=end) as hit:
                if (
                    hit is None
                    or _bounded_playwright(hit, "owner_frame", end=end) != frame
                    or _bounded_playwright(hit, "evaluate", _SEMANTIC_ID, None, end=end) != node_id
                ):
                    raise E2EError("LOCATOR_NOT_FOUND", "recorded point is covered or now hits a different control")

    verify_hits()
    return points, verify_hits

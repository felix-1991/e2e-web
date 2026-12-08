"""Semantic observation capture, tree formatting, iframe walking, and pixel fallback."""

from __future__ import annotations

from contextlib import suppress
import json
import time
from typing import Any
import uuid

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from . import semantics
from ._playwright import _bounded_playwright
from ._utils import canonical
from .errors import E2EError, StepTimeout
from .shadow import ClosedRoots
from .url_policy import frame_on_site

FRAME_CAPTURE_SECONDS = 3.0
DOCUMENT_CAPTURE_SECONDS = 15.0
PIXEL_FALLBACK_RESERVE_SECONDS = 2.0
PIXEL_CAPTURE_TIMEOUT_SECONDS = 10.0


def readable_frame(frame: Any, owner: Any, *, end: float) -> bool:
    """Touch the initial document so Chromium creates its script context."""
    try:
        return bool(frame.url) or _bounded_playwright(
            owner, "evaluate", "el => 'contentDocument' in el && el.contentDocument !== null", None, end=end,
        )
    except (PlaywrightError, StepTimeout):
        return True


def _format_node_line(node: dict[str, Any], indent: str) -> list[str]:
    line = indent + "- " + node["role"] + " " + json.dumps(node["name"], ensure_ascii=False)
    if node.get("description"):
        line += " description=" + json.dumps(node["description"], ensure_ascii=False)
    if node.get("text"):
        line += " text=" + json.dumps(node["text"], ensure_ascii=False)
    if "level" in node:
        line += f" [level={node['level']}]"
    for state in ("expanded", "pressed"):
        value = node[state]
        if value is not None:
            line += f" [{state}={str(value).lower()}]"
    for state in ("disabled", "readonly", "indeterminate", "secure"):
        if node.get(state):
            line += f" [{state}]"
    if node.get("purpose"):
        line += " [purpose=" + node["purpose"] + "]"
    for flag in ("aria-required", "aria-invalid"):
        if node.get("attributes", {}).get(flag) == "true":
            line += " [" + flag[5:] + "]"
    if node.get("value_text"):
        line += " [value_text=" + json.dumps(node["value_text"], ensure_ascii=False) + "]"
    if node.get("message"):
        line += " [message=" + json.dumps(node["message"], ensure_ascii=False) + "]"
    if "options" in node:
        lines = [line + ":"]
        for option in node["options"]:
            group = f" [group={json.dumps(option['group'], ensure_ascii=False)}]" if "group" in option else ""
            lines.append(
                indent
                + "  - option "
                + json.dumps(option["name"], ensure_ascii=False)
                + (" [selected]" if option["selected"] else "")
                + (" [disabled]" if option["disabled"] else "")
                + group
            )
        if node["options_truncated"]:
            lines.append(indent + "  … (options truncated)")
        return lines
    value = node["value"]
    if value and value.splitlines() != [value]:
        value = json.dumps(value, ensure_ascii=True)
    return [
        line
        + (": " + value if value else "")
        + (" [checked]" if node["checked"] else "")
        + (" [selected]" if node["selected"] else "")
    ]


def format_semantic_tree(nodes: list[dict[str, Any]]) -> tuple[str, bool]:
    """Render observed document nodes into indented semantic text lines."""
    tree_lines: list[str] = []
    depths: dict[str, int] = {}
    depth_truncated = False
    for node in nodes:
        depth = depths.get(node["parent_id"], -1) + 1
        depths[node["id"]] = depth
        if node.pop("native_option", False):
            continue
        if depth > 64:
            depth_truncated = True
        indent = "  " * min(depth, 64)
        tree_lines.extend(_format_node_line(node, indent))
    return "\n".join(tree_lines), depth_truncated


def _child_frame_selector(
    scope: Any, frame: Any, boundary_id: str, indices: dict[str, int],
) -> str | None:
    if boundary_id in indices:
        return f"iframe >> nth={indices[boundary_id]}"
    siblings = scope.child_frames
    return f"e2e-frame={siblings.index(frame)}" if frame in siblings else None


def _enqueue_child_frames(
    engine: Any,
    scope: Any,
    path: list[str],
    identities: list[dict[str, str]],
    space: Any,
    frame_ids: list[str],
    *,
    frames: list[dict[str, Any]],
    queue: list[tuple[Any, list[str], list[dict[str, str]], Any, str | None]],
    documents: dict[Any, tuple[str, int]],
    end: float,
    detached_re: Any,
    publish_refs: bool,
) -> bool:
    truncated = False
    try:
        indices = _bounded_playwright(scope.locator("iframe"), "evaluate_all", semantics.FRAME_IDS, None, end=end)
    except StepTimeout:
        return True
    capacity = max(0, engine.observation.max_frames - len(frames) - len(queue))
    for boundary_id in frame_ids:
        frame_end = min(end - 0.05, time.monotonic() + FRAME_CAPTURE_SECONDS)
        remaining = frame_end - time.monotonic()
        if remaining <= 0:
            return True
        element = None
        try:
            target = semantics.resolve(
                scope, boundary_id, timeout=remaining, searched=not publish_refs,
            )
            if target is None:
                truncated = True
                continue
            element = target.handle
            child_frame = _bounded_playwright(element, "content_frame", end=frame_end)
            if (
                child_frame is None
                or not frame_on_site(child_frame.url, engine.app_site_url)
                or not readable_frame(child_frame, element, end=frame_end)
            ):
                continue
            if len(path) >= engine.observation.max_depth or capacity == 0:
                return True
            selector = _child_frame_selector(scope, child_frame, boundary_id, indices)
            if selector is None:
                truncated = True
                continue
            info = _bounded_playwright(element, "evaluate", semantics.FRAME_INFO, space, end=frame_end)
        except (PlaywrightTimeout, StepTimeout, PlaywrightError):
            truncated = True
            continue
        finally:
            if element is not None:
                with suppress(PlaywrightError, StepTimeout):
                    _bounded_playwright(element, "dispose", end=end)
        capacity -= 1
        documents[child_frame] = child_frame.url, engine._navigation_versions.get(child_frame, 0)
        queue.append((child_frame, [*path, selector], [*identities, info["identity"]], info["space"], boundary_id))
    return truncated


def enforce_observation_budget(observation: dict[str, Any], max_bytes: int) -> None:
    """Trim the serialized observation envelope to fit within ``max_bytes``."""
    while len(canonical(observation).encode()) > max_bytes:
        observation["truncated"] = True
        if observation["tree"]:
            observation["tree"] = observation["tree"][: len(observation["tree"]) // 2]
        elif observation["frames"]:
            observation["frames"].pop()
        elif observation["nodes"]:
            observation["nodes"].pop()
        elif observation["tabs"]:
            observation["tabs"].pop()
        else:
            raise E2EError("OBSERVATION_TOO_LARGE", "observation metadata exceeds byte budget")


def _try_pixel_fallback(
    engine: Any,
    page: Any,
    *,
    observation_id: str,
    end: float,
    cause: Exception,
) -> dict[str, Any]:
    """Degrade to a masked-pixel-only snapshot when semantic capture times out."""
    remaining = end - time.monotonic()
    if remaining <= 0.05:
        raise cause
    try:
        viewport = engine._current_viewport(end=end)
    except Exception:
        viewport = page.viewport_size or {"width": 1280, "height": 720}
    try:
        png = engine.screenshot(timeout=min(PIXEL_CAPTURE_TIMEOUT_SECONDS, remaining))
    except Exception:
        raise cause from None
    url = page.url
    try:
        title = _bounded_playwright(page, "title", end=min(end, time.monotonic() + 0.1))
    except (PlaywrightError, StepTimeout):
        title = ""
    tabs = engine._tabs.summary()
    observation = {
        "id": observation_id,
        "url": engine.redact_observation(url)[:2048],
        "title": engine.redact_observation(title)[:512],
        "viewport": viewport,
        "tree": "",
        "frames": [],
        "nodes": [],
        "truncated": True,
        "tree_unavailable": True,
        "masking_proven": bool(engine.masked_vision),
        "visited": 0,
        **tabs,
    }
    engine._observation_id = observation_id
    engine._observation_page = page
    engine._observation_url = url
    engine._observation_navigation = engine._navigation_versions.get(page.main_frame, 0)
    engine._nodes = {}
    engine._scopes = {}
    engine._observation_truncated = True
    engine._fallback_pixels = png
    return engine.redact_observation(observation)


def _scan_one_scope(
    engine: Any,
    closed_roots: ClosedRoots,
    *,
    scope: Any,
    path: list[str],
    space: Any,
    count: int,
    elements: int,
    remaining: float,
    publish_refs: bool,
) -> dict[str, Any]:
    capture_end = time.monotonic() + remaining
    closed_roots.prepare(scope, end=capture_end)
    remaining = capture_end - time.monotonic()
    if remaining <= 0:
        raise StepTimeout("STEP_TIMEOUT", "semantic observation deadline elapsed")
    return semantics.scan(
        scope,
        max_nodes=count,
        max_elements=elements,
        timeout=remaining,
        replace=publish_refs,
        space=space,
        test_id_attribute=engine.test_id_attribute,
    )


def _scope_budget(path: list[str], semantic_end: float) -> float | None:
    remaining = semantic_end - time.monotonic()
    if path:
        return None if remaining <= 0.05 else min(FRAME_CAPTURE_SECONDS, remaining - 0.05)
    if remaining <= 0:
        raise StepTimeout("STEP_TIMEOUT", "observation deadline elapsed")
    return min(DOCUMENT_CAPTURE_SECONDS, remaining)


def walk_documents(
    engine: Any,
    page: Any,
    closed_roots: ClosedRoots,
    *,
    documents: dict[Any, tuple[str, int]],
    semantic_end: float,
    detached_re: Any,
    publish_refs: bool = True,
) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]], dict[tuple[str, ...], tuple[Any, str]], int, bool]:
    frames: list[dict[str, Any]] = []
    all_nodes: list[dict[str, Any]] = []
    queue: list[tuple[Any, list[str], list[dict[str, str]], Any, str | None]] = [(page.main_frame, [], [], None, None)]
    scopes: dict[tuple[str, ...], tuple[Any, str]] = {}
    visited, truncated = 0, False
    main_tree, title = "", ""

    while queue:
        scope, path, identities, space, boundary = queue.pop(0)
        remaining = _scope_budget(path, semantic_end)
        count, elements = engine.observation.max_nodes - len(all_nodes), engine.observation.max_elements - visited
        if remaining is None or count <= 0 or elements <= 0:
            truncated = True
            break
        try:
            result = _scan_one_scope(
                engine, closed_roots, scope=scope, path=path, space=space,
                count=count, elements=elements, remaining=remaining, publish_refs=publish_refs,
            )
        except (PlaywrightError, StepTimeout):
            if not path:
                raise
            frames.append({"selector": " >> ".join(path), "frame": path, "tree": "<frame unavailable>"})
            truncated = True
            continue
        visited += result["visited"]
        truncated |= result["truncated"]
        nodes = result["nodes"]
        scopes[tuple(path)] = scope, result["document"]
        for node in nodes:
            node["frame"], node["frame_identity"] = path, identities
        all_nodes.extend(nodes)
        tree, depth_truncated = format_semantic_tree(nodes)
        truncated |= depth_truncated
        if not path:
            main_tree, title = tree, result["title"]
        else:
            frames.append({"selector": " >> ".join(path), "frame": path, "tree": tree})
            for node in nodes:
                if node["parent_id"] is None:
                    node["parent_id"] = boundary
        if result["frameIds"]:
            truncated |= _enqueue_child_frames(
                engine, scope, path, identities, space, result["frameIds"],
                frames=frames, queue=queue, documents=documents, end=semantic_end,
                detached_re=detached_re, publish_refs=publish_refs,
            )
    return main_tree, title, frames, all_nodes, scopes, visited, truncated


def _finalize_observation_payload(
    engine: Any,
    page: Any,
    *,
    observation_id: str,
    url: str,
    documents: dict[Any, tuple[str, int]],
    main_tree: str,
    title: str,
    frames: list[dict[str, Any]],
    all_nodes: list[dict[str, Any]],
    scopes: dict[tuple[str, ...], tuple[Any, str]],
    visited: int,
    truncated: bool,
    end: float,
) -> dict[str, Any]:
    viewport = engine._current_viewport(end=end)
    tabs = engine._tabs.summary()
    if page is not engine.page or any(
        frame.is_detached() or position != (frame.url, engine._navigation_versions.get(frame, 0))
        for frame, position in documents.items()
    ):
        raise E2EError("NODE_STALE", "active page or iframe changed during observation")
    dialogs, downloads = engine._dialogs, engine._downloads
    observation: dict[str, Any] = {
        "id": observation_id,
        "url": engine.redact_observation(url)[:2048],
        "title": engine.redact_observation(title)[:512],
        "viewport": viewport,
        **({"dialogs": dialogs} if dialogs else {}),
        **({"downloads": downloads} if downloads else {}),
        "tree": main_tree,
        "frames": frames,
        "nodes": all_nodes,
        "truncated": truncated,
        "visited": visited,
        **tabs,
    }
    raw_nodes = {node["id"]: node for node in observation["nodes"]}
    observation = engine.redact_observation(observation)
    enforce_observation_budget(observation, engine.observation.max_bytes)
    engine._remaining_ms(end)
    engine._dialogs, engine._downloads = [], []
    engine._observation_id, engine._observation_page, engine._observation_url = observation_id, page, url
    engine._observation_navigation = documents[page.main_frame][1]
    engine._nodes = {n["id"]: raw_nodes[n["id"]] for n in observation["nodes"] if n["id"] in raw_nodes}
    engine._scopes = scopes
    engine._observation_truncated = observation["truncated"]
    return observation


def observe_page(
    engine: Any,
    *,
    timeout: float,
    detached_re: Any,
    pixel_fallback: bool = False,
) -> dict[str, Any]:
    """Capture a bounded semantic observation across light, open, and tracked closed DOM."""
    end = time.monotonic() + timeout
    page = engine.page
    if engine._video is not None:
        engine._video.follow(page, end=end)
    with suppress(PlaywrightTimeout):
        page.wait_for_load_state("domcontentloaded", timeout=min(5000, max(1, engine._remaining_ms(end) / 2)))
    url = page.url
    observation_id = uuid.uuid4().hex
    documents = {page.main_frame: (url, engine._navigation_versions.get(page.main_frame, 0))}
    semantic_end = (
        end - min(PIXEL_FALLBACK_RESERVE_SECONDS, max(0.0, end - time.monotonic()) / 4)
        if pixel_fallback
        else end
    )
    closed_roots = ClosedRoots(page, engine.test_id_attribute)
    try:
        main_tree, title, frames, all_nodes, scopes, visited, truncated = walk_documents(
            engine, page, closed_roots, documents=documents, semantic_end=semantic_end, detached_re=detached_re,
        )
        return _finalize_observation_payload(
            engine, page, observation_id=observation_id, url=url, documents=documents,
            main_tree=main_tree, title=title, frames=frames, all_nodes=all_nodes,
            scopes=scopes, visited=visited, truncated=truncated, end=end,
        )
    except StepTimeout as exc:
        if pixel_fallback:
            return _try_pixel_fallback(engine, page, observation_id=observation_id, end=end, cause=exc)
        raise
    except PlaywrightTimeout:
        exc = StepTimeout("STEP_TIMEOUT", "semantic observation deadline elapsed")
        if pixel_fallback:
            return _try_pixel_fallback(engine, page, observation_id=observation_id, end=end, cause=exc)
        raise exc from None
    except E2EError:
        raise
    except Exception as exc:
        broken = engine._page_script_failure(page, exc, "observe", max(0.1, end - time.monotonic()))
        if broken is not None:
            raise broken from None
        raise engine.translate(exc) from None
    finally:
        closed_roots.close()

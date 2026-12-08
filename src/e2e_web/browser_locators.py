"""Semantic target matching, frame resolution, and action anchor recording for BrowserEngine."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from playwright.sync_api import Error as PlaywrightError

from . import semantics
from .actions import validate_target
from .browser_relocate import record_action_anchors, resolve_ref_target as _resolve_ref_target, resolve_semantic_target
from .errors import E2EError
from .url_policy import frame_on_site

ARIA_ROLE_ALIASES = {"image": "img"}
CHILD_FRAME_RE = re.compile(r"e2e-frame=([0-9]{1,8})\Z")
SEMANTIC_IDENTITY = ("href", "level", "input_type", "placeholder", "purpose")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_MINTED_PART = (
    re.compile(r"^(?=.*\d)(?=.*[a-f])[0-9a-f]{8,}$", re.I | re.A),
    re.compile(r"^(?=(?:\D*\d){2})(?=.*[a-z])[a-z0-9]{8,}$", re.I | re.A),
    re.compile(r"^1[5-9]\d{8}(?:\d{3})?$", re.A),
)
_SHAPE_SEP = re.compile(r"([-_:./]+)")
# Playwright serializes this Python pattern into a JavaScript regex without a Unicode flag.
_GLYPH_OR_SPACE = (
    r"(?:[\s\uE000-\uF8FF]|[\uDB80-\uDBBE\uDBC0-\uDBFE][\uDC00-\uDFFF]|[\uDBBF\uDBFF][\uDC00-\uDFFD])"
)


def test_id_shape(value: str | None) -> tuple[str | None, ...] | None:
    """Return literal pieces + None slots when a test ID embeds a minted UUID/hash/epoch."""
    if not value:
        return None
    shape: list[str | None] = []
    minted, pos = False, 0
    for match in _UUID.finditer(value):
        if match.start() > pos:
            shape.append(value[pos : match.start()])
        shape.append(None)
        minted = True
        pos = match.end()
    if pos < len(value):
        shape.append(value[pos:])
    pieces: list[str | None] = []
    for chunk in shape:
        if chunk is None:
            pieces.append(None)
            continue
        for index, part in enumerate(_SHAPE_SEP.split(chunk)):
            if index % 2 == 0 and part and any(pattern.fullmatch(part) for pattern in _MINTED_PART):
                pieces.append(None)
                minted = True
            elif part:
                pieces.append(part)
    return tuple(pieces) if minted else None


def glyph_tolerant_name(name: str, exact: bool) -> str | re.Pattern[str]:
    """Match accessible names even when the browser retains icon-font PUA glyphs."""
    words = name.strip().split()
    if not words:
        return name
    body = f"{_GLYPH_OR_SPACE}+".join(re.escape(word) for word in words)
    if exact:
        return re.compile(rf"^{_GLYPH_OR_SPACE}*{body}{_GLYPH_OR_SPACE}*$")
    return re.compile(body, re.IGNORECASE)


def is_anonymous(descriptor: dict[str, Any]) -> bool:
    return not (
        descriptor.get("name")
        or descriptor.get("test_id")
        or descriptor.get("placeholder")
        or descriptor.get("text")
    )


def test_id_selector(attribute: str, value: str) -> str:
    def escape(match: re.Match[str]) -> str:
        return f"\\{ord(match[0]):x} "

    name = re.sub(r"[^a-zA-Z0-9_-]", escape, attribute)
    literal = re.sub(r'[\x00-\x1f\x7f"\\]', escape, value)
    return f'css=[{name}="{literal}"]'


def test_id_regex_selector(attribute: str, pattern: re.Pattern[str]) -> str:
    """Compile Playwright's internal test-id selector for a custom attribute and compiled regex."""
    name = json.dumps(attribute) if "," in attribute else attribute
    flags = "".join(
        flag
        for bit, flag in ((re.IGNORECASE, "i"), (re.MULTILINE, "m"), (re.DOTALL, "s"))
        if pattern.flags & bit
    )
    source = re.sub(r"(^|[^\\])(\\\\)*\/", r"\1\2\\/", pattern.pattern)
    regex_literal = f"/{source}/{flags}"
    escaped = re.sub(r'(^|[^\\])(\\\\)*(["\'`])', r"\1\2\\\3", regex_literal).replace(">>", r"\>\>")
    return f"internal:testid=[{name}={escaped}]"


def semantic_matches(
    nodes: dict[str, dict[str, Any]],
    target: dict[str, Any],
    *,
    shape_only: bool = False,
    relocating: bool = False,
) -> list[dict[str, Any]]:
    """Match a recorded semantic descriptor, strictest tier first."""
    anonymous = is_anonymous(target)
    identity = (*SEMANTIC_IDENTITY, "description")
    matches = [
        node
        for node in nodes.values()
        if node["role"] == target["value"]
        and node["name"] == target["name"]
        and all(node.get(key) == target[key] for key in identity if key in target)
        and (
            not anonymous
            or all((node.get(key) or None) == (target.get(key) or None) for key in (*identity, "text", "test_id"))
        )
        and ("text" not in target or target.get("name") or target.get("test_id") or node.get("text") == target["text"])
    ]
    within = target.get("within")
    if within is not None:
        parents = [node["id"] for node in nodes.values() if all(node[key] == value for key, value in within.items())]
        if len(parents) > 1 and relocating:
            raise E2EError("LOCATOR_AMBIGUOUS", "semantic container is not unique")
        if len(parents) != 1:
            return []
        matches = [
            node for node in matches if any(parent["id"] == parents[0] for parent in semantics.ancestors(node, nodes))
        ]
    test_id = target.get("test_id")
    if not test_id:
        return matches
    exact = [node for node in matches if node["test_id"] == test_id]
    if exact and not shape_only:
        return exact
    if not shape_only and target.get("semantic_fallback") and not any(node["test_id"] == test_id for node in nodes.values()):
        if matches:
            return matches
    shape = test_id_shape(test_id)
    if shape_only or target.get("dynamic_test_id"):
        shaped = [node for node in matches if shape is not None and test_id_shape(node["test_id"]) == shape]
        if shaped or shape_only:
            return shaped
    return []


def positioned_matches(matches: list[dict[str, Any]], target: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve twins by recorded position only when the twin count still matches."""
    position = target.get("position")
    if not position:
        return matches
    if len(matches) != position["of"]:
        return []
    return [matches[position["index"]]]


def build_relocation_descriptor(engine: Any, ref: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any] | None:
    """Name a stale ref only when the original screen identified it uniquely."""
    if (
        ref.get("by") != "ref"
        or ref["observation"] != observation.get("id")
        or ref["observation"] != engine._observation_id
        or observation.get("truncated")
        or engine.page is not engine._observation_page
        or engine.current_url != engine._observation_url
    ):
        return None
    nodes = {node["id"]: node for node in observation.get("nodes", [])}
    node = nodes.get(ref["value"])
    if (
        node is None
        or node.get("secure")
        or node.get("purpose") in {"password", "one-time-code"}
        or not (node["name"] or node["test_id"] or node.get("placeholder"))
    ):
        return None
    descriptor: dict[str, Any] = {
        "by": "semantic",
        "value": node["role"],
        "name": node["name"],
        "test_id": node["test_id"],
    }
    for key in (*SEMANTIC_IDENTITY, "description"):
        if node.get(key):
            descriptor[key] = node[key]
    context = semantics.target_context(node, nodes)
    if context is not None:
        if not (context["name"] or context["test_id"]):
            return None
        descriptor["within"] = {key: context[key] for key in ("role", "name", "test_id")}
    scope = {key: item for key, item in nodes.items() if item["frame"] == node["frame"]}
    if semantic_matches(scope, descriptor) != [node]:
        return None
    if node["frame"]:
        descriptor.update(frame=node["frame"], frame_identity=node["frame_identity"])
    return descriptor


def _verify_frame_identity(
    engine: Any,
    scope: Any,
    owner: Any,
    frame: Any,
    siblings: list[Any] | None,
    identity: dict[str, str],
    *,
    closed_path: Any,
    end: float,
) -> None:
    if owner.evaluate(semantics.FRAME_IDENTITY) != identity:
        raise E2EError("NODE_STALE", "recorded iframe identity changed")
    if closed_path:
        duplicates = 1
        for sibling in siblings or ():
            if sibling is frame:
                continue
            engine._remaining_ms(end)
            other = sibling.frame_element()
            try:
                duplicates += other.evaluate(semantics.FRAME_IDENTITY) == identity
            finally:
                other.dispose()
    else:
        duplicates = scope.locator("iframe").evaluate_all(
            f"(frames, identity) => frames.filter(el => Object.entries(({semantics.FRAME_IDENTITY})(el))"
            ".every(([key, value]) => value === identity[key])).length",
            identity,
        )
    if duplicates != 1:
        raise E2EError("LOCATOR_AMBIGUOUS", "recorded iframe identity is not unique")


def resolve_frame_scope(
    engine: Any,
    path: str | list[str],
    *,
    end: float,
    semantic: bool = False,
    identities: list[dict[str, str]] | None = None,
    check_visible: bool = False,
) -> Any:
    """Resolve a frame selector chain with visibility, modal, identity, and site checks."""
    scope = engine.page.main_frame
    selectors = [path] if isinstance(path, str) else path
    for index, selector in enumerate(selectors):
        closed_path = CHILD_FRAME_RE.fullmatch(selector)
        siblings = scope.child_frames if closed_path else None
        if closed_path:
            engine._prepare_closed_roots(scope, end=end)
            position = int(closed_path[1])
            if position >= len(siblings):
                raise E2EError("NODE_STALE", "observed child frame is gone")
            frame = siblings[position]
            owner = frame.frame_element()
        else:
            owner = scope.locator(selector).element_handle(timeout=engine._remaining_ms(end))
            frame = None
        try:
            if semantic or closed_path or check_visible:
                semantics.install(
                    scope,
                    timeout=engine._remaining_ms(end) / 1000,
                    test_id_attribute=engine.test_id_attribute,
                )
                if not owner.evaluate(semantics.VISIBLE):
                    raise E2EError("NODE_STALE", "target iframe is hidden or behind a modal dialog")
            elif not owner.evaluate(semantics.IN_ACTIVE_MODAL):
                raise E2EError("NODE_STALE", "target iframe is behind a modal dialog")
            if identities is not None:
                _verify_frame_identity(
                    engine,
                    scope,
                    owner,
                    frame,
                    siblings,
                    identities[index],
                    closed_path=closed_path,
                    end=end,
                )
            scope = frame if frame is not None else owner.content_frame()
            if scope is None or scope.is_detached():
                raise E2EError("NODE_STALE", "target iframe is detached")
            if (semantic or closed_path) and not frame_on_site(scope.url, engine.app_site_url):
                raise E2EError("NODE_STALE", "target iframe is no longer on the application site")
        finally:
            owner.dispose()
    return scope


def _build_native_locator(engine: Any, scope: Any, target: dict[str, Any]) -> Any:
    by, value, exact = target["by"], target["value"], target.get("exact", True)
    if by == "role":
        aria_role = ARIA_ROLE_ALIASES.get(value, value)
        if "name" not in target:
            return scope.get_by_role(aria_role)
        name_arg = glyph_tolerant_name(target["name"], exact)
        if isinstance(name_arg, re.Pattern):
            return scope.get_by_role(aria_role, name=name_arg)
        return scope.get_by_role(aria_role, name=name_arg, exact=exact)
    if by == "text":
        return scope.get_by_text(value, exact=exact)
    if by == "label":
        return scope.get_by_label(value, exact=exact)
    if by == "placeholder":
        return scope.get_by_placeholder(value, exact=exact)
    if by == "test_id":
        return scope.locator(test_id_selector(engine.test_id_attribute, value))
    return scope.locator(value)


def _query_closed_root_fallback(
    engine: Any,
    scope: Any,
    locator: Any,
    target: dict[str, Any],
    query: dict[str, Any],
    *,
    within: Any,
    end: float,
) -> Any:
    root = scope.locator("html")
    handle = root.evaluate_handle(
        '(el, query) => globalThis[Symbol.for("e2e.web.semantic.v1")].query(el.ownerDocument, query)',
        query,
        timeout=engine._remaining_ms(end),
    )
    try:
        count = handle.evaluate("matches => matches.length")
        native_count = locator.count() if query["closedOnly"] else 0
        if within is not None:
            indices = handle.evaluate(
                f"(matches, container) => ({semantics.DESCENDANTS})(matches, container)",
                within,
            )
            native_count = len(locator.evaluate_all(semantics.DESCENDANTS, within)) if query["closedOnly"] else 0
        else:
            indices = range(count)
        if native_count and indices and "nth" not in target:
            raise E2EError("LOCATOR_AMBIGUOUS", "locator matched elements in open and closed roots")
        index = target.get("nth", 0) - native_count
        if indices and (index >= 0 or not native_count) and ("nth" in target or not native_count):
            if "nth" not in target and len(indices) != 1:
                raise E2EError("LOCATOR_AMBIGUOUS", "locator matched multiple elements")
            if index >= len(indices):
                raise E2EError("LOCATOR_NOT_FOUND", "locator index did not match an element")
            element = handle.get_property(str(indices[index])).as_element()
            return semantics.ElementTarget(element)
        if target["by"] == "label":
            raise E2EError("LOCATOR_NOT_FOUND", "no element matched the requested label")
        return None
    finally:
        handle.dispose()


def resolve_target(
    engine: Any,
    descriptor: dict[str, Any],
    *,
    timeout: float = 3,
    within: Any = None,
    expected_document: str | None = None,
) -> Any:
    """Compile a portable descriptor into a native Playwright Locator or ElementTarget."""
    end = time.monotonic() + timeout
    target = validate_target(descriptor)
    if target["by"] == "ref":
        return _resolve_ref_target(engine, target, end=end)
    scope = engine._frame_scope(
        target.get("frame", []),
        end=end,
        semantic=target["by"] == "semantic",
        identities=target.get("frame_identity"),
        check_visible=target["by"] == "role",
    )
    if target["by"] == "semantic":
        return engine._semantic_target(scope, target, end=end, within=within, expected_document=expected_document)

    locator = _build_native_locator(engine, scope, target)
    by = target["by"]
    if by != "css" or engine.masked_vision:
        engine._prepare_closed_roots(scope, end=end)
        semantics.install(scope, timeout=engine._remaining_ms(end) / 1000, test_id_attribute=engine.test_id_attribute)
        query = dict(
            target,
            closedOnly=by != "label" and not (by == "role" and "name" in target and not locator.count()),
        )
        if engine.masked_vision:
            if by == "label":
                locator = scope.locator("e2e-label=" + json.dumps(query))
            else:
                locator = locator.or_(scope.locator("e2e-roots=" + json.dumps(query)))
                if by == "role":
                    locator = locator.locator("e2e-shown=1")
        else:
            fallback_hit = _query_closed_root_fallback(
                engine, scope, locator, target, query, within=within, end=end
            )
            if fallback_hit is not None:
                return fallback_hit

    if within is None:
        return locator.nth(target["nth"]) if "nth" in target else locator
    indices = locator.evaluate_all(semantics.DESCENDANTS, within)
    if "nth" in target:
        indices = indices[target["nth"] : target["nth"] + 1]
    if len(indices) != 1:
        raise E2EError(
            "LOCATOR_AMBIGUOUS" if indices else "LOCATOR_NOT_FOUND",
            "search target must match one element inside the container",
        )
    return locator.nth(indices[0])


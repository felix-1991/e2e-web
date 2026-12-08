"""Semantic relocation, ref resolution, and action anchor recording for BrowserEngine."""

from __future__ import annotations

from typing import Any

from . import semantics
from .actions import VISUAL_OPS
from .errors import E2EError


def resolve_semantic_target(
    engine: Any,
    scope: Any,
    target: dict[str, Any],
    *,
    end: float,
    within: Any,
    expected_document: str | None = None,
    fallback: bool = False,
) -> Any:
    """Resolve a semantic/test_id/label/placeholder target through an in-page scan."""
    from .browser_locators import positioned_matches, semantic_matches

    engine._prepare_closed_roots(scope, end=end)
    result = semantics.scan(
        scope,
        max_nodes=engine.observation.max_nodes,
        max_elements=engine.observation.max_elements,
        timeout=engine._remaining_ms(end) / 1000,
        root=within,
        replace=False,
        query_label=target["by"] == "label",
        test_id_attribute=engine.test_id_attribute,
    )
    if expected_document is not None and result["document"] != expected_document:
        raise E2EError("NODE_STALE", "document changed since observation")
    if result["truncated"]:
        if fallback:
            return None
        raise E2EError("NODE_STALE", "relocation scan truncated; cannot prove uniqueness")
    nodes = {node["id"]: node for node in result["nodes"]}
    if target["by"] == "test_id":
        candidates = [node for node in nodes.values() if node["test_id"] == target["value"]]
    elif target["by"] == "label":
        candidates = [node for node in nodes.values() if target["value"] in node["labels"]]
    elif target["by"] == "placeholder":
        candidates = [node for node in nodes.values() if node.get("placeholder") == target["value"]]
    else:
        candidates = semantic_matches(nodes, target, relocating=True)
    matches = [node for node in candidates if node["id"] != result["root_id"]]
    if fallback and "nth" in target:
        index = target["nth"]
        matches = matches[index : index + 1]
    matches = positioned_matches(matches, target)
    if not matches and fallback:
        return None
    if len(matches) != 1:
        raise E2EError(
            "LOCATOR_AMBIGUOUS" if matches else "LOCATOR_NOT_FOUND",
            "semantic relocation must match one visible node",
        )
    element = semantics.resolve(scope, matches[0]["id"], timeout=engine._remaining_ms(end) / 1000, searched=True)
    if element is None:
        raise E2EError("NODE_STALE", "relocated node detached")
    return element


def resolve_ref_target(engine: Any, target: dict[str, Any], *, end: float) -> Any:
    """Resolve an observation-local ``ref`` descriptor and verify its live identity."""
    from .browser_locators import SEMANTIC_IDENTITY

    if (
        target["observation"] != engine._observation_id
        or target["value"] not in engine._nodes
        or engine.page is not engine._observation_page
        or engine.current_url != engine._observation_url
    ):
        raise E2EError("NODE_STALE", "reference is not in the latest observation")
    node = engine._nodes[target["value"]]
    scope, _ = engine._scopes[tuple(node["frame"])]
    frame = scope
    while frame.parent_frame is not None:
        engine._remaining_ms(end)
        owner = frame.frame_element()
        try:
            if not owner.evaluate(semantics.VISIBLE):
                raise E2EError("NODE_STALE", "observed iframe is hidden, inert or behind a modal dialog")
        finally:
            owner.dispose()
        frame = frame.parent_frame
    if scope.is_detached():
        raise E2EError("NODE_STALE", "observed iframe is detached")
    element = semantics.resolve(scope, node["id"], timeout=engine._remaining_ms(end) / 1000)
    if element is None:
        raise E2EError("NODE_STALE", "observed node is detached")
    try:
        if not element.evaluate(semantics.VISIBLE):
            raise E2EError("NODE_STALE", "observed node is detached or hidden")
        current = element.evaluate(semantics.DESCRIBE)
        if any(current.get(k) != node.get(k) for k in ("role", "name", "test_id", *SEMANTIC_IDENTITY, "description")):
            raise E2EError("NODE_STALE", "observed node identity changed")
        context = semantics.target_context(node, engine._nodes)
        if context and not element.evaluate(
            semantics.MATCHES_CONTEXT,
            {key: context[key] for key in ("id", "role", "name", "test_id")},
        ):
            raise E2EError("NODE_STALE", "observed control container changed")
    except BaseException:
        element.handle.dispose()
        raise
    return element


def _disambiguate_recorded_descriptor(
    node: dict[str, Any],
    scope: dict[str, dict[str, Any]],
    descriptor: dict[str, Any],
) -> dict[str, Any] | None:
    from .browser_locators import is_anonymous, semantic_matches

    if len(semantic_matches(scope, descriptor)) == 1:
        return descriptor
    scoped_twins = None
    for parent in list(semantics.ancestors(node, scope))[:4]:
        if not (parent["name"] or parent["test_id"]):
            continue
        context_key = "test_id" if parent["test_id"] else "name"
        within = {"role": parent["role"], context_key: parent[context_key]}
        candidate = dict(descriptor, within=within)
        matches = [match["id"] for match in semantic_matches(scope, candidate)]
        if matches == [node["id"]]:
            return candidate
        if scoped_twins is None and 2 <= len(matches) <= 1000 and node["id"] in matches:
            scoped_twins = (within, matches)
    if scoped_twins is not None:
        within, twins = scoped_twins
        return dict(descriptor, within=within, position={"index": twins.index(node["id"]), "of": len(twins)})
    descriptor.pop("within", None)
    if is_anonymous(descriptor):
        return None
    twins = [match["id"] for match in semantic_matches(scope, descriptor)]
    if not 2 <= len(twins) <= 1000 or node["id"] not in twins:
        return None
    descriptor["position"] = {"index": twins.index(node["id"]), "of": len(twins)}
    return descriptor


def _attach_scroll_spans(engine: Any, action: dict[str, Any], key: str, node: dict[str, Any]) -> None:
    if (key, action["op"]) not in {("target", "scroll"), ("container", "scroll_find")}:
        return
    box = node.get("bounds")
    if not box:
        return
    viewport = engine._current_viewport()
    width, height = viewport["width"], viewport["height"]
    covered_width = max(0, min(width, box["x"] + box["width"]) - max(0, box["x"]))
    covered_height = max(0, min(height, box["y"] + box["height"]) - max(0, box["y"]))
    action["spans"] = round(covered_width * covered_height / max(1, width * height), 3)


def _decorate_dynamic_and_fallback(
    node: dict[str, Any],
    scope: dict[str, dict[str, Any]],
    descriptor: dict[str, Any],
) -> dict[str, Any]:
    from .browser_locators import semantic_matches, test_id_shape

    if test_id_shape(node["test_id"]):
        dynamic = dict(descriptor)
        if "within" not in dynamic:
            container = next(
                (parent for parent in semantics.ancestors(node, scope) if parent["name"] or parent["test_id"]),
                None,
            )
            if container:
                field = "test_id" if container["test_id"] else "name"
                dynamic["within"] = {"role": container["role"], field: container[field]}
        if len(semantic_matches(scope, dynamic, shape_only=True)) == 1:
            descriptor = dict(dynamic, dynamic_test_id=True)
    has_semantic_label = bool(node["name"] or node.get("placeholder") or node.get("text"))
    if node["test_id"] and has_semantic_label and not node.get("secure"):
        semantic = {field: value for field, value in descriptor.items() if field not in {"test_id", "dynamic_test_id"}}
        matches = semantic_matches(scope, semantic)
        if matches == [node] or ("position" in descriptor and node in matches and len(matches) == descriptor["position"]["of"]):
            descriptor["semantic_fallback"] = True
    if node["frame"]:
        descriptor.update(frame=node["frame"], frame_identity=node["frame_identity"])
    return descriptor


def _record_ref_descriptor(
    engine: Any,
    action: dict[str, Any],
    key: str,
    node: dict[str, Any],
) -> dict[str, Any] | None:
    from .browser_locators import SEMANTIC_IDENTITY, semantic_matches

    if node["role"] == "box" and not (node["name"] or node["test_id"]):
        return None
    descriptor: dict[str, Any] = {
        "by": "semantic",
        "value": node["role"],
        "name": node["name"],
        "test_id": node["test_id"],
    }
    _attach_scroll_spans(engine, action, key, node)
    for field in SEMANTIC_IDENTITY:
        if node.get(field):
            descriptor[field] = node[field]
    if node.get("text") and not (node["name"] or node["test_id"]):
        descriptor["text"] = node["text"]
    scope = {n["id"]: n for n in engine._nodes.values() if n["frame"] == node["frame"]}
    if node.get("description") and len(semantic_matches(scope, descriptor)) > 1:
        descriptor["description"] = node["description"]
    item = semantics.target_context(node, scope)
    if item and (item["name"] or item["test_id"]):
        context = {field: item[field] for field in ("role", "name", "test_id") if item[field]}
        in_item = dict(descriptor, within=context)
        if semantic_matches(scope, in_item) == [node]:
            descriptor = in_item
    resolved = _disambiguate_recorded_descriptor(node, scope, descriptor)
    if resolved is None:
        return None
    return _decorate_dynamic_and_fallback(node, scope, resolved)


def record_action_anchors(engine: Any, action: dict[str, Any]) -> dict[str, Any] | None:
    """Persist semantic anchors instead of document-local references."""
    recorded = dict(action)
    if recorded["op"] in VISUAL_OPS:
        if engine._recorded_pixels is None:
            return None
        recorded["screenshot"] = engine._recorded_pixels
        if engine._recorded_points:
            recorded["point_anchors"] = engine._recorded_points
        return recorded
    for key in ("target", "to", "container"):
        target = recorded.get(key)
        if not target or target["by"] != "ref":
            continue
        if engine._observation_truncated:
            return None
        descriptor = _record_ref_descriptor(engine, recorded, key, engine._nodes[target["value"]])
        if descriptor is None:
            return None
        recorded[key] = descriptor
    return recorded

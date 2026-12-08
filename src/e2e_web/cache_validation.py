"""Wire-format validation for verified action cache entries."""

from __future__ import annotations

import re
from typing import Any

from ._utils import canonical
from .actions import POINT_DRAGS, RELATIVE_POINT_OPS, TAB_OPS, VISUAL_OPS, recordable_action, validate_action, validate_target

SCHEMA = "e2e-web-python-trace-1"
MAX_BYTES = 1048576
HASH = re.compile(r"^[a-f0-9]{64}$")
MAX_ANCHORS = 8
MAX_ANCHOR_TEXT_CHARS = 256
GAP_REASONS = frozenset({"pixels", "whole-node", "minted-token", "date", "one-time-code", "tool"})

_ANCHOR_STRING_FIELDS = frozenset({"role", "name", "text", "test_id", "placeholder", "purpose", "value", "scope"})
_ANCHOR_STATE_FIELDS = frozenset({"checked", "disabled", "selected", "expanded", "pressed", "indeterminate", "readonly"})

_ENTRY_FIELDS = frozenset({
    "schema", "key", "provenance", "keyedBy", "start", "end", "actions", "summary", "end_wait_ms",
    "start_origin", "app_origin", "end_origin", "action_origins", "action_routes", "tab_states",
    "end_pixels", "appeared", "gone", "end_anchors", "gone_anchors", "truncated",
})


def replay_fields(entry: Any) -> Any:
    """Keep only recognized replay fields from an untrusted cache entry."""
    if not isinstance(entry, dict):
        return entry
    fields = {name: value for name, value in entry.items() if name in _ENTRY_FIELDS}
    context = fields.get("keyedBy")
    if not isinstance(context, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in context.items()
    ):
        fields.pop("keyedBy", None)
    return fields


def _valid_entry_metadata(entry: dict[str, Any]) -> list[dict[str, Any]] | None:
    if len(canonical(entry).encode()) > MAX_BYTES or not isinstance(entry.get("provenance"), dict):
        return None
    if entry.get("truncated") is True:
        return None
    wait = entry.get("end_wait_ms")
    if wait is not None and (type(wait) is not int or not 0 <= wait <= 600000):
        return None
    if not isinstance(entry.get("start"), str) or not isinstance(entry.get("end"), str):
        return None
    if not isinstance(entry.get("summary", ""), str) or len(entry.get("summary", "")) > 1000:
        return None
    actions = entry.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 1000:
        return None
    return actions


def _valid_origins_and_routes(entry: dict[str, Any], action_count: int, allow_legacy: bool) -> bool:
    origin_fields = {"start_origin", "end_origin", "action_origins"}
    if not allow_legacy or origin_fields & entry.keys():
        origins = entry.get("action_origins")
        if not isinstance(origins, list) or len(origins) != action_count:
            return False
        if not all(
            isinstance(value, str) and HASH.fullmatch(value)
            for value in [entry.get("start_origin"), entry.get("end_origin"), *origins]
        ):
            return False
    if "app_origin" in entry and (not isinstance(entry["app_origin"], str) or not HASH.fullmatch(entry["app_origin"])):
        return False
    if "action_routes" in entry:
        routes = entry["action_routes"]
        if (
            not isinstance(routes, list)
            or len(routes) != action_count
            or not all(isinstance(value, str) and HASH.fullmatch(value) for value in routes)
        ):
            return False
    tabs = entry.get("tab_states")
    if tabs is not None and (
        not isinstance(tabs, list)
        or len(tabs) != action_count + 2
        or not all(isinstance(v, str) and HASH.fullmatch(v) for v in tabs)
    ):
        return False
    return True


def _valid_point_anchors(action: dict[str, Any]) -> bool:
    anchors = action["point_anchors"]
    expected = 2 if action["op"] in POINT_DRAGS else 1
    if action["op"] not in RELATIVE_POINT_OPS or not isinstance(anchors, list) or len(anchors) != expected:
        return False
    for anchor in anchors:
        if (
            not isinstance(anchor, dict)
            or set(anchor) != {"target", "x", "y"}
            or any(type(anchor[axis]) not in (int, float) or not 0 <= anchor[axis] <= 1 for axis in ("x", "y"))
        ):
            return False
        target = validate_target(anchor["target"])
        if target["by"] != "semantic" or not (
            target["name"] or target.get("test_id") or target.get("placeholder") or target.get("text")
        ):
            return False
    return True


def _valid_action_sequence(actions: list[dict[str, Any]], tabs: Any) -> tuple[int, int, int] | None:
    real = pixel_actions = relative_actions = 0
    for index, action in enumerate(actions):
        if action.get("op") == "gap":
            if index != len(actions) - 1:
                return None
            if set(action) != {"op", "reason"} or action.get("reason") not in GAP_REASONS or real == 0:
                return None
            continue
        real += 1
        if "point_anchors" in action:
            if not _valid_point_anchors(action):
                return None
            relative_actions += 1
        if "spans" in action:
            spans = action["spans"]
            container = action.get("target") if action["op"] == "scroll" else action.get("container")
            if (
                action["op"] not in {"scroll", "scroll_find"}
                or not container
                or type(spans) not in {int, float}
                or not 0 <= spans <= 1
            ):
                return None
        validate_action({key: value for key, value in action.items() if key not in {"point_anchors", "spans"}})
        if action["op"] in TAB_OPS and tabs is None:
            return None
        if action["op"] in VISUAL_OPS:
            if not HASH.fullmatch(action["screenshot"]):
                return None
            pixel_actions += 1
        if not recordable_action(action):
            return None
        if any(action.get(field, {}).get("by") == "ref" for field in ("target", "to", "container")):
            return None
    return (real, pixel_actions, relative_actions) if real > 0 else None


def _valid_structured_anchor(anchor: Any) -> bool:
    if not isinstance(anchor, dict) or not anchor:
        return False
    for key, value in anchor.items():
        if key in _ANCHOR_STRING_FIELDS:
            if not isinstance(value, str) or len(value) > MAX_ANCHOR_TEXT_CHARS:
                return False
        elif key == "states":
            if not isinstance(value, dict):
                return False
            for state_key, state_val in value.items():
                if state_key not in _ANCHOR_STATE_FIELDS or type(state_val) is not bool:
                    return False
        else:
            return False
    return True


def _valid_structured_anchors(entry: dict[str, Any]) -> bool:
    for field in ("end_anchors", "gone_anchors"):
        if field not in entry:
            continue
        items = entry[field]
        if not isinstance(items, list) or len(items) > MAX_ANCHORS:
            return False
        if not all(_valid_structured_anchor(item) for item in items):
            return False
    return True


def valid_entry(entry: Any, key: str, *, allow_legacy: bool = False) -> bool:
    """Validate custom stores and file stores at the same replay boundary."""
    try:
        if not isinstance(entry, dict) or entry.get("schema") != SCHEMA or entry.get("key") != key:
            return False
        entry = replay_fields(entry)
        actions = _valid_entry_metadata(entry)
        if actions is None or not _valid_origins_and_routes(entry, len(actions), allow_legacy):
            return False
        tabs = entry.get("tab_states")
        counts = _valid_action_sequence(actions, tabs)
        if counts is None:
            return False
        _, pixel_actions, relative_actions = counts
        pixels = entry.get("end_pixels")
        if relative_actions and relative_actions != pixel_actions:
            return False
        if pixel_actions and not relative_actions:
            if not isinstance(pixels, str) or not HASH.fullmatch(pixels):
                return False
        elif pixels is not None:
            return False
        for field in ("appeared", "gone"):
            if (
                not isinstance(entry.get(field), list)
                or len(entry[field]) > MAX_ANCHORS
                or not all(isinstance(s, str) and len(s) <= 4096 for s in entry[field])
            ):
                return False
        if not _valid_structured_anchors(entry):
            return False
        prefix_handoff = actions[-1].get("op") == "gap" and actions[-1].get("reason") in {"one-time-code", "tool"}
        return bool(
            prefix_handoff
            or entry["appeared"]
            or entry["gone"]
            or entry.get("end_anchors")
            or entry.get("gone_anchors")
            or entry["start"] != entry["end"]
            or entry.get("start_origin") != entry.get("end_origin")
            or (tabs and tabs[0] != tabs[-1])
            or pixels
        )
    except Exception:
        return False

"""Structured node end-state delta extraction and replay verification anchors."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import re
from typing import Any

from ._utils import canonical
from .cache_validation import MAX_ANCHOR_TEXT_CHARS, MAX_ANCHORS

ANNOUNCEMENT_ROLES = frozenset({"alert", "alertdialog", "status"})
ALERT_ROLES = frozenset({"alert", "alertdialog"})

_MONTH_NAMES = (
    r"january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan\.?|feb\.?|mar\.?|apr\.?|jun\.?|jul\.?|aug\.?|sept?\.?|oct\.?|nov\.?|dec\.?"
)
VOLATILE_TEXT = (
    re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?", re.I),
    re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{12,}\b", re.A),
    re.compile(r"\b\d+\s*(?:ms|s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|weeks?|months?|years?)\b", re.I),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?=\b|[ap]\.?m\b)", re.I),
    re.compile(rf"\b(?:{_MONTH_NAMES})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b", re.I),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTH_NAMES})(?:,?\s+\d{{4}})?\b", re.I),
)

COUNT_TEXT = (
    re.compile(r"\b\d+\s*(?:to|-|\u2013)\s*\d+\s+of\s+\d+\b", re.I),
    re.compile(r"\b\d+\s+(?:results?|items?|rows?|entries|records?|matches|total)\b", re.I),
    re.compile(
        r"(?<![A-Za-z0-9_])\d+\s*(?:件|個|个|項目?|项目?|条|筆|笔|行|개|건|행)"
        r"(?=$|[\W\d_]|[の中をがはも]|で(?:す|した)(?![^\W\d_])"
        r"|[의이가을를은는도](?![가-힣])|입니다|이(?:에요|었)|예요|였|记录|記錄|記録|结果|結果)"
    ),
)

_MINTED_ID_RE = re.compile(r"(?:[0-9a-f]{8,}|(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{12,})", re.I)

_FORM_CHILDREN = {
    "textbox", "searchbox", "spinbutton", "combobox", "listbox", "button",
    "checkbox", "radio", "switch", "slider", "option", "status", "alert",
}
_WIDGET_CHILDREN = {
    "form": _FORM_CHILDREN, "group": _FORM_CHILDREN,
    "combobox": {"option"}, "listbox": {"option"}, "radiogroup": {"radio"},
    "row": {
        "checkbox", "radio", "switch", "button", "gridcell", "cell", "status", "alert",
        "textbox", "searchbox", "spinbutton", "combobox", "listbox",
    },
    "listitem": {"checkbox", "switch", "button", "link", "status", "alert", "textbox", "combobox"},
    "tablist": {"tab"}, "tree": {"treeitem"}, "treeitem": {"treeitem"},
    "menu": {"menuitemcheckbox", "menuitemradio", "menuitem"},
    "menubar": {"menuitemcheckbox", "menuitemradio", "menuitem"},
}
_CONTAINER_ROLES = frozenset({
    "article", "banner", "complementary", "contentinfo", "dialog", "alertdialog", "feed", "form",
    "grid", "group", "list", "listbox", "listitem", "main", "menu", "menubar", "navigation", "none",
    "presentation", "region", "row", "rowgroup", "table", "tabpanel", "tablist", "toolbar", "tree",
    "treegrid", "treeitem", "generic", "document", "application", "directory", "scrollbar",
})
_ANCHOR_STATE_KEYS = ("checked", "disabled", "selected", "expanded", "pressed", "indeterminate", "readonly")


@dataclass(frozen=True)
class StructuredDelta:
    """Appeared and vanished structured node anchors, prioritized and capped."""

    appeared: list[dict[str, Any]]
    gone: list[dict[str, Any]]


@dataclass(frozen=True)
class StructuredMismatch:
    """Anchor-by-anchor explanation of why a recorded structured delta did not hold."""

    missing: list[dict[str, Any]]
    present: list[dict[str, Any]]
    unrecorded_alerts: list[dict[str, Any]]


def _collapse(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    normalized = " ".join(text.split())
    return normalized[:MAX_ANCHOR_TEXT_CHARS] if normalized else None


def _node_scope(node: dict[str, Any], nodes_by_id: dict[str, dict[str, Any]]) -> str | None:
    role = _collapse(node.get("role")) or ""
    scopes: list[str] = []
    seen: set[str] = set()
    parent_id = node.get("parent_id")
    while isinstance(parent_id, str) and parent_id not in seen:
        seen.add(parent_id)
        owner = nodes_by_id.get(parent_id)
        if owner is None:
            break
        owner_role = _collapse(owner.get("role")) or ""
        owner_name = _collapse(owner.get("name"))
        if owner_name and (
            role in _WIDGET_CHILDREN.get(owner_role, ())
            or (owner_role in {"row", "listitem"} and role == "option")
        ):
            scopes.append(f"{owner_role}:{owner_name}")
        parent_id = owner.get("parent_id")
    return " / ".join(scopes)[:MAX_ANCHOR_TEXT_CHARS] if scopes else None


def project_node_anchor(
    node: dict[str, Any],
    *,
    nodes_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Project one observed node into a compact, secret-safe structured anchor descriptor."""
    is_secure = bool(node.get("secure"))
    descriptor: dict[str, Any] = {}
    role = _collapse(node.get("role"))
    if role:
        descriptor["role"] = role
    keys = ("name", "text", "test_id", "placeholder", "purpose") if is_secure else (
        "name", "text", "test_id", "placeholder", "purpose", "value"
    )
    for key in keys:
        val = _collapse(node.get(key))
        if val:
            descriptor[key] = val
    if nodes_by_id:
        scope = _node_scope(node, nodes_by_id)
        if scope:
            descriptor["scope"] = scope
    states = {k: bool(node[k]) for k in _ANCHOR_STATE_KEYS if isinstance(node.get(k), bool) and node[k]}
    if states:
        descriptor["states"] = states
    has_signal = any(k in descriptor for k in ("name", "text", "test_id", "placeholder", "value"))
    return descriptor if has_signal else None


def _structured_key(descriptor: dict[str, Any]) -> str:
    if _is_structured_alert(descriptor):
        return canonical(_structured_alert_shape(descriptor))
    test_id = descriptor.get("test_id")
    if isinstance(test_id, str) and _MINTED_ID_RE.search(test_id):
        without_tid = {k: v for k, v in descriptor.items() if k != "test_id"}
        if any(k in without_tid for k in ("name", "text", "placeholder")):
            return canonical(without_tid)
        return canonical({**without_tid, "test_id": _MINTED_ID_RE.sub("#", test_id)})
    return canonical(descriptor)


def _structured_identity(descriptor: dict[str, Any]) -> str:
    return canonical({k: v for k, v in descriptor.items() if k not in {"value", "states"}})


def _is_structured_alert(descriptor: dict[str, Any]) -> bool:
    return descriptor.get("role") in ALERT_ROLES


def _mask_volatile_text(text: str) -> str:
    masked = text
    for pattern in VOLATILE_TEXT:
        masked = pattern.sub("#", masked)
    return masked


def _structured_alert_shape(descriptor: dict[str, Any]) -> dict[str, Any]:
    shaped = dict(descriptor)
    for key in ("name", "text"):
        if key in shaped:
            shaped[key] = _mask_volatile_text(shaped[key])
    return shaped


def _has_cjk_or_english_count(text: str) -> bool:
    return any(
        not text[: match.start()].rstrip().endswith("第")
        for pattern in COUNT_TEXT
        for match in pattern.finditer(text)
    )


def _is_structured_text_volatile(descriptor: dict[str, Any]) -> bool:
    label = descriptor.get("name") or descriptor.get("text")
    if (
        label is not None
        and label.isdigit()
        and "test_id" not in descriptor
        and descriptor.get("role") not in ALERT_ROLES
        and (descriptor.get("name") is None or descriptor.get("text") is None or descriptor["name"] == descriptor["text"])
    ):
        return True
    test_id = descriptor.get("test_id")
    if test_id and _MINTED_ID_RE.search(test_id) and not any(k in descriptor for k in ("name", "text", "placeholder")):
        return True
    texts = [descriptor[k] for k in ("text", "name", "value") if k in descriptor]
    return any(pattern.search(t) for t in texts for pattern in VOLATILE_TEXT)


def _structured_count_shape(descriptor: dict[str, Any]) -> str:
    shaped = dict(descriptor)
    for key in ("name", "text", "value"):
        if key in shaped:
            shaped[key] = re.sub(r"\d+", "#", shaped[key])
    return canonical(shaped)


def _structured_matches_exact(recorded: dict[str, Any], live: dict[str, Any]) -> bool:
    if _is_structured_alert(recorded) and _is_structured_alert(live):
        return _structured_alert_shape(recorded) == _structured_alert_shape(live)
    if recorded == live:
        return True
    if "test_id" in recorded and any(k in recorded for k in ("name", "text", "placeholder")):
        rec_no_tid = {k: v for k, v in recorded.items() if k != "test_id"}
        live_no_tid = {k: v for k, v in live.items() if k != "test_id"}
        return rec_no_tid == live_no_tid
    return False


def _structured_matches_appeared(recorded: dict[str, Any], live: dict[str, Any]) -> bool:
    if _structured_matches_exact(recorded, live):
        return True
    test_id = recorded.get("test_id")
    live_tid = live.get("test_id")
    if isinstance(test_id, str) and isinstance(live_tid, str) and _MINTED_ID_RE.search(test_id):
        rec_shape = {**recorded, "test_id": _MINTED_ID_RE.sub("#", test_id)}
        live_shape = {**live, "test_id": _MINTED_ID_RE.sub("#", live_tid)}
        return rec_shape == live_shape
    return False


def _project_node_list(nodes: Sequence[dict[str, Any]]) -> list[tuple[dict[str, Any], str, bool]]:
    parents = {node.get("parent_id") for node in nodes if node.get("parent_id")}
    nodes_by_id = {node["id"]: node for node in nodes if isinstance(node.get("id"), str)}
    projected: list[tuple[dict[str, Any], str, bool]] = []
    for node in nodes:
        anchor = project_node_anchor(node, nodes_by_id=nodes_by_id)
        if anchor is None:
            continue
        is_leaf = node.get("id") not in parents and anchor.get("role") not in _CONTAINER_ROLES
        projected.append((anchor, _structured_key(anchor), is_leaf))
    return projected


def _build_delta_side(
    items: list[tuple[dict[str, Any], str, bool]],
    other: list[tuple[dict[str, Any], str, bool]],
    skip: Callable[[dict[str, Any], str], bool],
    *,
    route_moved: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    other_shapes = {_structured_count_shape(desc) for desc, _, _ in other}
    seen: set[str] = set()
    buckets: tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]] = ([], [], [])
    for desc, key, is_leaf in items:
        if key in seen or skip(desc, key):
            continue
        seen.add(key)
        if desc.get("role") in ANNOUNCEMENT_ROLES:
            buckets[0].append(desc)
        elif is_leaf:
            buckets[1].append(desc)
        else:
            buckets[2].append(desc)
    ordered = [*buckets[0], *buckets[1], *buckets[2]]
    stable, with_counts = [], []
    for desc in ordered:
        alert = _is_structured_alert(desc)
        text_volatile = _is_structured_text_volatile(desc)
        texts = [desc[k] for k in ("text", "name", "value") if k in desc]
        is_data_count = (route_moved or _structured_count_shape(desc) in other_shapes) and any(
            _has_cjk_or_english_count(t) for t in texts
        )
        if alert or (not text_volatile and not is_data_count):
            stable.append(desc)
        if alert or not text_volatile:
            with_counts.append(desc)
    return ordered, stable, with_counts


def describe_structured_delta(
    before_nodes: Sequence[dict[str, Any]],
    after_nodes: Sequence[dict[str, Any]],
    *,
    route_moved: bool = False,
) -> StructuredDelta:
    """Derive prioritized, volatility-filtered structured node anchors between two observations."""
    start = _project_node_list(before_nodes)
    end = _project_node_list(after_nodes)
    start_keys = {key for _, key, _ in start}
    end_keys = {key for _, key, _ in end}
    end_descriptors = [desc for desc, _, _ in end]

    app_all, app_stable, app_counts = _build_delta_side(
        end, start, lambda _d, k: k in start_keys, route_moved=route_moved,
    )
    gone_all, gone_stable, gone_counts = _build_delta_side(
        start,
        end,
        lambda d, k: k in end_keys or any(_structured_matches_exact(d, live) for live in end_descriptors),
        route_moved=route_moved,
    )
    appeared = (app_stable or (app_counts if gone_stable else app_all))[:MAX_ANCHORS]
    gone = (gone_stable or (gone_counts if app_stable else gone_all))[:MAX_ANCHORS]
    return StructuredDelta(appeared=appeared, gone=gone)


def structured_delta_mismatch(
    end_anchors: Sequence[dict[str, Any]],
    gone_anchors: Sequence[dict[str, Any]],
    live_nodes: Sequence[dict[str, Any]],
    before_nodes: Sequence[dict[str, Any]],
) -> StructuredMismatch | None:
    """Return structured anchor mismatches, or ``None`` when the recorded delta holds."""
    live = [desc for desc, _, _ in _project_node_list(live_nodes)]
    before_alerts = [desc for desc, _, _ in _project_node_list(before_nodes) if _is_structured_alert(desc)]
    missing = [a for a in end_anchors if not any(_structured_matches_appeared(a, node) for node in live)]
    present = [a for a in gone_anchors if any(_structured_matches_exact(a, node) for node in live)]
    unrecorded_alerts = [
        node
        for node in live
        if _is_structured_alert(node)
        and not any(_structured_matches_exact(node, prev) for prev in before_alerts)
        and not any(_structured_matches_appeared(rec, node) for rec in end_anchors)
    ]
    if not (missing or present or unrecorded_alerts):
        return None
    return StructuredMismatch(missing=missing, present=present, unrecorded_alerts=unrecorded_alerts)


def structured_delta_evidenced(
    end_anchors: Sequence[dict[str, Any]],
    gone_anchors: Sequence[dict[str, Any]],
    baseline_nodes: Sequence[dict[str, Any]] | None,
    input_target_anchors: Sequence[dict[str, Any]] = (),
) -> bool:
    """Whether at least one non-echo structured anchor moved from ``baseline_nodes``."""
    if baseline_nodes is None:
        return True
    baseline = [desc for desc, _, _ in _project_node_list(baseline_nodes)]
    target_ids = {_structured_identity(item) for item in input_target_anchors}
    gone_ids = {_structured_identity(item) for item in gone_anchors}
    changed_ids = {_structured_identity(item) for item in end_anchors} & gone_ids

    def is_echo(anchor: dict[str, Any]) -> bool:
        ident = _structured_identity(anchor)
        return ident in changed_ids and ident in target_ids

    has_outcome = any(not is_echo(anchor) for anchor in (*end_anchors, *gone_anchors))
    return any(
        (not has_outcome or not is_echo(anchor))
        and not any(_structured_matches_appeared(anchor, node) for node in baseline)
        for anchor in end_anchors
    ) or any(
        (not has_outcome or not is_echo(anchor))
        and any(_structured_matches_exact(anchor, node) for node in baseline)
        for anchor in gone_anchors
    )

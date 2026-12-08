"""Semantic-line and structured node end-state anchors for cache replay verification."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import json
import re
from typing import Any
from urllib.parse import urlsplit

from .cache_delta import (
    ALERT_ROLES,
    ANNOUNCEMENT_ROLES,
    COUNT_TEXT,
    StructuredDelta,
    StructuredMismatch,
    VOLATILE_TEXT,
    _CONTAINER_ROLES,
    _WIDGET_CHILDREN,
    _has_cjk_or_english_count,
    _mask_volatile_text,
    describe_structured_delta,
    project_node_anchor,
    structured_delta_evidenced,
    structured_delta_mismatch,
)
from .cache_validation import MAX_ANCHORS

_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_TRAILING_FLAGS = re.compile(r"(?:\s+\[(?:checked|selected|disabled|readonly|indeterminate|secure|required|invalid)\])+$")

_EDITABLE_ROLES = {"textbox", "searchbox", "combobox", "spinbutton", "text", "generic"}
_CHECKABLE_ROLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio", "option", "treeitem"}
_INPUT_ROLES = {
    "fill": _EDITABLE_ROLES, "type": _EDITABLE_ROLES, "fill_secret": _EDITABLE_ROLES,
    "select": {"combobox", "listbox"}, "upload": {"textbox", "generic", "button"},
    "check": _CHECKABLE_ROLES, "uncheck": _CHECKABLE_ROLES,
}

# ---------------------------------------------------------------------------
# Semantic-line anchors (existing Python SDK trace format)
# ---------------------------------------------------------------------------

def _entries(observation: dict) -> list[tuple[str, str]]:
    """Document-ordered (line, role) pairs, scoped by frame and owning composite widget."""
    trees = [("", observation.get("tree", ""))]
    trees.extend((f"frame:{frame['selector']} ", frame.get("tree", "")) for frame in observation.get("frames", []))
    result: list[tuple[str, str]] = []
    for prefix, tree in trees:
        owners: list[tuple[int, str, str]] = []
        for raw in tree.splitlines():
            line = raw.strip()
            if not line:
                continue
            indent = len(raw) - len(raw.lstrip())
            while owners and indent <= owners[-1][0]:
                owners.pop()
            role = line[2:].partition(" ")[0].rstrip(":") if line.startswith("- ") else ""
            scopes = [
                header
                for _, owner_role, header in reversed(owners)
                if role in _WIDGET_CHILDREN[owner_role] or (owner_role in {"row", "listitem"} and role == "option")
            ]
            quoted = _QUOTED.search(line)
            if role in _WIDGET_CHILDREN and quoted and quoted.group(1):
                owners.append((indent, role, line[: quoted.end()]))
            if scopes:
                line = "\n".join((line, *scopes))
            if line and len(prefix) + len(line) <= 4096:
                result.append((prefix + line, role))
    return result


def lines(observation: dict, *, alerts_only: bool = False) -> Counter:
    """Count semantic lines by scope, identifying alert roles before adding frame prefixes."""
    counted: Counter[str] = Counter()
    for line, role in _entries(observation):
        if not alerts_only or role in ALERT_ROLES:
            counted[line] += 1
    return counted


def _text_of(line: str) -> str:
    head = line.partition("\n")[0]
    parts = list(_QUOTED.findall(head))
    quoted = list(_QUOTED.finditer(head))
    tail = head[quoted[-1].end() :] if quoted else head
    if ": " in tail:
        value = _TRAILING_FLAGS.sub("", tail.partition(": ")[2]).strip()
        if value:
            parts.append(value)
    return " ".join(parts)


def _is_text_volatile(line: str) -> bool:
    text = _text_of(line)
    if _role(line) not in ALERT_ROLES and re.fullmatch(r"\d+", text):
        return True
    return any(pattern.search(text) for pattern in VOLATILE_TEXT)


def _count_shape(line: str) -> str:
    return re.sub(r"\d+", "#", line)


def _count_is_data(line: str, shapes: set[str], route_moved: bool) -> bool:
    text = _text_of(line)
    return (route_moved or _count_shape(line) in shapes) and _has_cjk_or_english_count(text)


def _role(line: str) -> str:
    line = line.partition("\n")[0]
    at = line.find("- ")
    body = line[at + 2 :] if at >= 0 else line
    return body.partition(" ")[0].rstrip(":")


def _is_alert(line: str) -> bool:
    return _role(line) in ALERT_ROLES


def _alert_shape(line: str) -> str:
    shaped, separator, scope = line.partition("\n")
    return _mask_volatile_text(shaped) + separator + scope


def _split_alerts(counter: Counter) -> tuple[Counter, Counter]:
    plain: Counter[str] = Counter()
    alerts: Counter[str] = Counter()
    for line, count in counter.items():
        if _is_alert(line):
            alerts[_alert_shape(line)] += count
        else:
            plain[line] += count
    return plain, alerts


def _comparison_lines(view: dict) -> Counter:
    plain, alerts = _split_alerts(lines(view))
    return plain + alerts


def _leaves(observation: dict) -> set[str]:
    leaves: set[str] = set()
    sources = [("", observation.get("tree", ""))] + [
        (f"frame:{frame['selector']} ", frame.get("tree", "")) for frame in observation.get("frames", [])
    ]
    for prefix, tree in sources:
        previous = None
        for raw in tree.splitlines():
            line = raw.strip()
            if not line or not line.startswith("- "):
                continue
            indent = len(raw) - len(raw.lstrip())
            if previous and indent <= previous[0]:
                leaves.add(previous[1])
            previous = (indent, prefix + line)
        if previous:
            leaves.add(previous[1])
    return leaves


def _rank(line: str, alerts: Counter, leaves: set[str], roles: dict[str, str]) -> int:
    role = roles.get(line) or _role(line)
    if line in alerts or role in ANNOUNCEMENT_ROLES:
        return 0
    head = line.partition("\n")[0]
    return 1 if line in leaves or head in leaves or role not in _CONTAINER_ROLES else 2


def _cancel_ticking_alerts(appeared: Counter, gone: Counter) -> None:
    _, added_alerts = _split_alerts(appeared)
    _, lost_alerts = _split_alerts(gone)
    shared = added_alerts & lost_alerts
    for side in (appeared, gone):
        remaining = shared.copy()
        for line in list(side):
            if _is_alert(line):
                shape = _alert_shape(line)
                cancel = min(side[line], remaining[shape])
                side[line] -= cancel
                remaining[shape] -= cancel
                if not side[line]:
                    del side[line]


def delta(before: dict, after: dict, *, route_moved: bool = False) -> tuple[list[str], list[str]]:
    """Capture changed semantic anchors: announcements first, then leaves, then containers."""
    a, b = lines(before), lines(after)
    appeared, gone = b - a, a - b
    _cancel_ticking_alerts(appeared, gone)
    alerts = lines(before, alerts_only=True) | lines(after, alerts_only=True)
    listed = _entries(after) + _entries(before)
    order = {line: index for index, (line, _) in enumerate(listed)}
    roles = {line: role for line, role in listed}
    leaves = _leaves(after) | _leaves(before)

    def expand(counter: Counter) -> list[str]:
        return [line for line, count in counter.items() for _ in range(count)]

    def classify(side: Counter) -> tuple[list[str], list[str]]:
        shapes = {_count_shape(line) for line in ({*appeared, *gone} - set(side))}
        stable, with_counts = [], []
        for line in expand(side):
            alert = _is_alert(line)
            volatile = _is_text_volatile(line) or _count_is_data(line, shapes, route_moved)
            if alert or not volatile:
                stable.append(line)
            if alert or not _is_text_volatile(line):
                with_counts.append(line)
        return stable, with_counts

    appeared_stable, appeared_counts = classify(appeared)
    gone_stable, gone_counts = classify(gone)

    def pick(stable: list[str], with_counts: list[str], other_stable: list[str], side: Counter) -> list[str]:
        kept = stable or (with_counts if other_stable else expand(side))
        ranked = sorted(kept, key=lambda line: (_rank(line, alerts, leaves, roles), order.get(line, 0)))
        return ranked[:MAX_ANCHORS]

    return (
        pick(appeared_stable, appeared_counts, gone_stable, appeared),
        pick(gone_stable, gone_counts, appeared_stable, gone),
    )


def complete_view(view: dict) -> bool:
    """Missing nodes or frames cannot establish disappearance or rule out new alerts."""
    return not (
        view.get("truncated")
        or view.get("tree_unavailable")
        or any(node.get("options_truncated") for node in view.get("nodes", []))
        or any(frame.get("tree") == "<frame unavailable>" for frame in view.get("frames", []))
    )


def end_baseline(screens: list[dict], end_route: str, before: dict, *, route_fn: Callable[[str], str]) -> dict:
    """The first screen a replay saw after it last arrived on the recorded end route."""
    exact = bool(urlsplit(end_route).scheme)
    baseline = None
    for view in screens:
        url = view.get("url", "")
        if (url if exact else route_fn(url)) == end_route:
            if baseline is None:
                baseline = view
        else:
            baseline = None
    return baseline if baseline is not None else before


def _anchor_identity(line: str) -> tuple[str, str]:
    node, _, scopes = line.partition("\n")
    if _role(node) == "option" and scopes:
        owner = scopes.split("\n", 1)[0]
        if _role(owner) in {"combobox", "listbox"}:
            node = owner
    quoted = _QUOTED.search(node)
    name = ""
    if quoted:
        try:
            name = json.loads(quoted.group(0))
        except ValueError:
            name = quoted.group(1)
    return _role(node), name


def only_fills(actions: list[dict]) -> bool:
    return len(actions) > 1 and all(
        action["op"] in {"fill", "type", "type_at", "select", "select_at"} for action in actions
    )


def input_targets(actions: list[dict]) -> set[tuple[str, str]]:
    """The controls a recorded flow wrote into, whose value echo is no evidence."""
    targets: set[tuple[str, str]] = set()
    for action in actions:
        roles = _INPUT_ROLES.get(action["op"])
        if roles is None:
            continue
        target = action.get("target")
        if isinstance(target, dict) and target.get("by") in {"role", "semantic"}:
            targets.add((target["value"], target.get("name", "") if target.get("exact", True) else ""))
        else:
            targets.update((role, "") for role in roles)
    return targets


def delta_evidenced(
    baseline: dict,
    final: dict,
    targets=(),
    *,
    recorded=None,
    allow_echo: bool = False,
    route_fn: Callable[[str], str],
) -> bool:
    """Whether something actually moved during the replay, not merely held still."""
    if not complete_view(baseline) or not complete_view(final):
        return False
    if route_fn(final.get("url", "")) != route_fn(baseline.get("url", "")):
        return True
    initial, after = (_comparison_lines(view) for view in (baseline, final))
    appeared, gone = after - initial, initial - after
    echoes: set[tuple[str, str]] = set()
    if targets:
        target_set = set(targets)
        changed = {_anchor_identity(line) for line in appeared} & {_anchor_identity(line) for line in gone}
        echoes = {identity for identity in changed if identity in target_set or (identity[0], "") in target_set}

    def is_outcome(line: str) -> bool:
        return _anchor_identity(line) not in echoes

    outcome = not allow_echo or any(is_outcome(line) for line in (*appeared, *gone))
    if allow_echo and recorded:
        outcome |= any(is_outcome(line) for line in (*recorded["appeared"], *recorded["gone"]))
    if recorded is not None:
        for changes, key in ((appeared, "appeared"), (gone, "gone")):
            plain, alerts = _split_alerts(Counter(recorded[key]))
            changes &= plain + alerts
    return any(not outcome or is_outcome(line) for line in (*appeared, *gone))


def matches_end(entry: dict, before: dict, after: dict, *, route_fn: Callable[[str], str]) -> bool:
    """Verify the observed delta happened again, with no unexpected alert."""
    if not complete_view(before) or not complete_view(after):
        return False
    if route_fn(after.get("url", "")) != entry["end"]:
        return False
    if "end_anchors" in entry or "gone_anchors" in entry:
        if structured_delta_mismatch(
            entry.get("end_anchors", ()),
            entry.get("gone_anchors", ()),
            after.get("nodes", ()),
            before.get("nodes", ()),
        ) is not None:
            return False
    initial, final = lines(before), lines(after)
    before_plain, before_alerts = _split_alerts(initial)
    after_plain, after_alerts = _split_alerts(final)
    recorded_plain, recorded_alerts = _split_alerts(Counter(entry["appeared"]))
    gone_plain, gone_alerts = _split_alerts(Counter(entry["gone"]))
    return (
        not (recorded_plain - (after_plain - before_plain))
        and not (gone_plain - (before_plain - after_plain))
        and recorded_alerts == after_alerts - before_alerts
        and not (gone_alerts - (before_alerts - after_alerts))
    )


def _format_anchor(line: str) -> str:
    head = line.partition("\n")[0].strip()
    if head.startswith("- "):
        head = head[2:]
    return head if len(head) <= 80 else head[:77] + "..."


def _mismatch_part(label: str, items: Counter) -> list[str]:
    if not items:
        return []
    ordered = list(items.keys())
    named = " and ".join(_format_anchor(item) for item in ordered[:2])
    more = f" (+{len(ordered) - 2} more)" if len(ordered) > 2 else ""
    return [f"{label} {named}{more}"]


def describe_mismatch(entry: dict, before: dict, after: dict, *, route_fn: Callable[[str], str]) -> str:
    """Concise, human-readable summary of why ``matches_end`` did not hold."""
    if not complete_view(before) or not complete_view(after):
        return "observation was incomplete"
    live_route = route_fn(after.get("url", ""))
    if live_route != entry["end"]:
        return f"expected route {entry['end']}, observed {live_route}"
    initial, final = lines(before), lines(after)
    before_plain, before_alerts = _split_alerts(initial)
    after_plain, after_alerts = _split_alerts(final)
    recorded_plain, recorded_alerts = _split_alerts(Counter(entry["appeared"]))
    gone_plain, gone_alerts = _split_alerts(Counter(entry["gone"]))
    missing = (recorded_plain - (after_plain - before_plain)) + (recorded_alerts - (after_alerts - before_alerts))
    still_showing = (gone_plain - (before_plain - after_plain)) + (gone_alerts - (before_alerts - after_alerts))
    unrecorded = (after_alerts - before_alerts) - recorded_alerts
    parts = [
        *_mismatch_part("missing", missing),
        *_mismatch_part("still showing", still_showing),
        *_mismatch_part("unrecorded", unrecorded),
    ]
    if not parts and ("end_anchors" in entry or "gone_anchors" in entry):
        structured = structured_delta_mismatch(
            entry.get("end_anchors", ()),
            entry.get("gone_anchors", ()),
            after.get("nodes", ()),
            before.get("nodes", ()),
        )
        if structured is not None:
            if structured.missing:
                parts.append(f"missing structured anchor {structured.missing[0]}")
            if structured.present:
                parts.append(f"still showing structured anchor {structured.present[0]}")
            if structured.unrecorded_alerts:
                parts.append(f"unrecorded alert {structured.unrecorded_alerts[0]}")
    return ", ".join(parts)

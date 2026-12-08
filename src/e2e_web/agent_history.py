"""Derived-value provenance, prior-step summaries, and bounded action history for Agent."""

from __future__ import annotations

from typing import Any

from ._utils import _param_literals, bound_output, canonical, truncate_utf8
from .agent_support import (
    DATE_OR_TIME,
    MAX_HISTORY_BYTES,
    MAX_HISTORY_ENTRIES,
    MAX_PRIOR_BYTES,
    MAX_PRIOR_HANDOFF_BYTES,
    MAX_PRIOR_LABEL_BYTES,
    MAX_RESULT_BYTES,
    MAX_SHOWN_TEXTS,
    MAX_TOOL_OUTPUT_LINES,
    MAX_TRACE_INPUT_CHARS,
    normal_text,
    word_in,
)


def note_shown_texts(agent: Any, view: dict[str, Any]) -> None:
    """Track non-editable visible node text for derived-value gap detection (FIFO bounded)."""
    shown = getattr(agent, "_shown_texts", None)
    if shown is None:
        return
    if isinstance(shown, set):
        ordered = dict.fromkeys(shown)
        agent._shown_texts = ordered
        shown = ordered
    nodes = view.get("nodes") or ()
    input_parents: set[str] = set()
    for node in nodes:
        if node.get("editable") or node.get("value"):
            parent = node.get("parent_id")
            if isinstance(parent, str):
                input_parents.add(parent)
    for node in nodes:
        if node.get("editable") or node.get("value") or node.get("id") in input_parents:
            continue
        for text in (node.get("name"), node.get("text")):
            if isinstance(text, str) and text.strip():
                key = normal_text(text)
                if isinstance(shown, dict):
                    shown.pop(key, None)
                    shown[key] = None
                else:
                    shown.add(key)
    while len(shown) > MAX_SHOWN_TEXTS:
        if isinstance(shown, dict):
            shown.pop(next(iter(shown)), None)
        else:
            shown.discard(next(iter(shown)))


def target_purpose(agent: Any, action: dict[str, Any]) -> str:
    view = getattr(agent, "_last_observation", None) or {}
    target = action.get("target") or {}
    nodes = view.get("nodes") or ()
    if target.get("by") == "ref" and target.get("observation") == view.get("id"):
        node = next((item for item in nodes if item.get("id") == target.get("value")), None)
    elif target.get("by") in {"role", "semantic"}:
        node = next(
            (
                item
                for item in nodes
                if item.get("role") == target.get("value")
                and item.get("name") == target.get("name", item.get("name"))
            ),
            None,
        )
    else:
        node = None
    return str(node.get("purpose", "")) if node else ""


def derived_reason(agent: Any, action: dict[str, Any], instruction: str, params: dict[str, Any]) -> str | None:
    """Return why a typed value was derived at runtime (or None if literal/replayable)."""
    if action.get("op") not in {"fill", "type", "type_at"}:
        return None
    value = action.get("value")
    if not isinstance(value, str) or not value.strip():
        return None
    needle = normal_text(value)
    literal = normal_text(instruction)
    param_texts = [normal_text(text) for text in _param_literals(params)]
    if target_purpose(agent, action) == "one-time-code":
        spelled = word_in(literal, needle) or any(text == needle for text in param_texts)
        return None if len(needle) > 1 and spelled else "one-time-code"
    if needle in literal or any(needle in text for text in param_texts):
        return None
    if getattr(agent, "_pixels_shown", False):
        return "pixels"
    shown = getattr(agent, "_shown_texts", ())
    if any(text == needle for text in shown):
        return "whole-node"
    data_shaped = not any(ch.isspace() for ch in needle) and any(ch.isdigit() for ch in needle)
    if data_shaped and any(word_in(text, needle) for text in shown):
        return "minted-token"
    return "date" if DATE_OR_TIME.search(value) else None


def replay_inputs(action: dict[str, Any]) -> list[str]:
    value = action.get("value")
    if isinstance(value, str):
        inputs = [value]
    elif isinstance(value, list):
        inputs = [item for item in value if isinstance(item, str)]
    elif isinstance(value, dict):
        inputs = [item for item in value.values() if isinstance(item, str)]
    else:
        inputs = []
    if isinstance(action.get("url"), str):
        inputs.append(action["url"])
    return inputs


def verbatim_actions(session: Any, actions: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    for action in actions:
        for text in replay_inputs(action):
            if session._ledger.redact(text) != text or len(text) > MAX_TRACE_INPUT_CHARS:
                return None
    return actions


def build_prior_steps(session: Any) -> list[dict[str, Any]]:
    items, size, dropped = [], 2, 0
    for step in reversed(session.steps[:-1]):
        item = {
            "api": step.api,
            "instruction": truncate_utf8(session._ledger.redact(step.instruction), MAX_PRIOR_LABEL_BYTES),
            "status": step.status,
            "explanation": truncate_utf8(session._ledger.redact(step.explanation), MAX_PRIOR_HANDOFF_BYTES),
            "replayed": step.cache.get("mode") == "replay",
        }
        cost = len(canonical(item).encode()) + bool(items)
        if size + cost > MAX_PRIOR_BYTES:
            dropped += len(session.steps) - 1 - len(items)
            break
        size += cost
        items.append(item)
    ordered = list(reversed(items))
    if dropped:
        ordered.insert(0, {"notice": f"[{dropped} earlier step(s) omitted]"})
    return ordered


def bound_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    trimmed = []
    for entry in history:
        result = entry.get("result")
        if isinstance(result, (dict, list)) or (isinstance(result, str) and len(result.encode()) > MAX_RESULT_BYTES):
            entry = dict(
                entry,
                result=bound_output(result, max_lines=MAX_TOOL_OUTPUT_LINES, max_bytes=MAX_RESULT_BYTES),
            )
        trimmed.append(entry)
    kept, size = [], 2
    for entry in reversed(trimmed):
        cost = len(canonical(entry).encode()) + bool(kept)
        if kept and (size + cost > MAX_HISTORY_BYTES or len(kept) >= MAX_HISTORY_ENTRIES):
            break
        size += cost
        kept.append(entry)
    ordered = list(reversed(kept))
    if len(ordered) < len(trimmed):
        ordered.insert(0, {"notice": f"[{len(trimmed) - len(ordered)} earlier actions omitted]"})
    return ordered

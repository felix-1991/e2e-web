"""Observation compaction, input budgeting, transcript elision, and usage accounting."""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any

from ._utils import canonical, image_patch_tokens, png_size
from .errors import E2EError

_FALSE_FLAGS = {
    "checked", "selected", "disabled", "readonly", "editable", "focused", "secure",
    "indeterminate", "in_viewport", "options_truncated",
}
_EMPTY_TEXT = {"name", "value", "test_id", "input_type", "scrollable", "text"}
_CONTROL_ROLES = {
    "button", "link", "textbox", "searchbox", "combobox", "listbox", "option", "checkbox",
    "radio", "switch", "slider", "spinbutton", "tab", "menuitem", "menuitemcheckbox",
    "menuitemradio", "treeitem",
}
_NODE_RULES = (
    " A node's text is the inline text it shows, omitted when it repeats the name. "
    "Browser element records omit false boolean flags, empty text, null parent_id, "
    "and the main document's empty frame path. Missing expanded or pressed means "
    "unspecified. A truncated view cannot prove absence. Bounds are [x,y,width,height] "
    "in CSS pixels. An omitted option index equals its zero-based position in options. "
    "Missing option selected or disabled means false. Use parent_id for containment and "
    "controls to identify a widget's linked popup or panel. When present, frame_index "
    "points to frames[frame_index].frame for portable locators."
)
_STATE_UPDATE_RULES = (
    " This step keeps one conversation. After the first screen, observation is an update: "
    "changes.added lists new nodes, changes.changed shows each node's was/now fields and unset lists removed fields, "
    "changes.removed lists aliases that are gone, and changes.unchanged counts the nodes "
    "you already hold. Every alias keeps the meaning the first screen gave it. "
    "Use changes.order, when present, as the current node order after applying the update. "
    "A screen that changed mostly arrives whole instead. Ignore observations marked superseded, "
    "and apply changes only after the latest whole screen."
)

# Stable request fields first, the fresh screen last: a provider's automatic
# prefix cache keeps everything up to the first changed byte, and the screen is
# the only part that changes every turn.
_WIRE_ORDER = (
    "kind", "instruction", "params", "context", "tools", "schema", "explore",
    "single_action", "vision_mode", "repair", "prior_steps", "history", "action_effect",
    "wind_down", "force_conclude", "visual", "observation",
)
_SCREENSHOT_ELIDED_PART = {
    "type": "text",
    "text": "[earlier screenshot elided; the newest screenshots show the current screen]",
}

# A provider failure that says the request was too big: a smaller one can still succeed,
# where a 5xx or a rate limit needs only time. Ported from the upstream pattern list.
OVERFLOW_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r"prompt is too long", r"request_too_large", r"input is too long for requested model",
    r"exceeds the context window",
    r"exceeds (?:the )?(?:model'?s )?maximum context length(?: of [\d,]+ tokens?|\s*\([\d,]+\))?",
    r"input token count.*exceeds the maximum", r"maximum prompt length is \d+",
    r"reduce the length of the messages", r"maximum context length is \d+ tokens",
    r"exceeds (?:the )?maximum allowed input length of [\d,]+ tokens?",
    r"input \(\d+ tokens\) is longer than the model'?s context length \(\d+ tokens\)",
    r"exceeds the limit of \d+", r"exceeds the available context size",
    r"greater than the context length", r"context window exceeds limit",
    r"exceeded model token limit", r"too large for model with \d+ maximum context length",
    r"prompt has [\d,]+ tokens?, but the configured context size is [\d,]+ tokens?",
    r"model_context_window_exceeded", r"prompt too long; exceeded (?:max )?context length",
    r"range of input length should be", r"context[_ ]length[_ ]exceeded",
    r"too many tokens", r"token limit exceeded",
))
NON_OVERFLOW_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r"throttl", r"service unavailable", r"rate limit", r"too many requests",
))


def is_context_overflow(*texts: str) -> bool:
    """Whether a provider failure says the request exceeded the model's context window."""
    return any(
        pattern.search(text) and not any(veto.search(text) for veto in NON_OVERFLOW_PATTERNS)
        for text in texts if text for pattern in OVERFLOW_PATTERNS
    )


def _screenshot_tokens(screenshot: str, *, strict: bool = True) -> int:
    try:
        header = base64.b64decode(screenshot[:32], validate=True)
        width, height = png_size(header)
        return image_patch_tokens(width, height)
    except (ValueError, binascii.Error, E2EError) as exc:
        if strict:
            raise E2EError("INVALID_ARGUMENT", "input budgeting requires a PNG screenshot") from exc
        return 1024


def _transcript_bytes(messages: list[dict[str, Any]]) -> int:
    total = 0
    for message in messages:
        content = message.get("content")
        if content is None or message["role"] == "tool":
            total += len(canonical(message).encode())
        elif isinstance(content, list):
            total += 32 + sum(_part_bytes(part) for part in content)
        else:
            total += len(content.encode()) + 32
    return total


def _part_bytes(part: Any) -> int:
    if not isinstance(part, dict):
        return len(canonical(part).encode())
    if part.get("type") == "text":
        return len(str(part.get("text", "")).encode()) + 16
    if part.get("type") == "image_url":
        url = (part.get("image_url") or {}).get("url", "")
        prefix = "data:image/png;base64,"
        if isinstance(url, str) and url.startswith(prefix):
            return _screenshot_tokens(url[len(prefix):], strict=False)
        return 1024
    return len(canonical(part).encode())


def _included(key: str, value: Any) -> bool:
    if key in {"frame_identity", "value_exact"} or (key == "frame" and value == []):
        return False
    if key in _FALSE_FLAGS:
        return value is not False
    if key in _EMPTY_TEXT:
        return value != ""
    return key not in {"parent_id", "expanded", "pressed"} or value is not None


def _compact_record(
    node: dict[str, Any],
    aliases: dict[str, str],
    frame_indices: dict[tuple[str, ...], int],
) -> dict[str, Any]:
    """One browser node as the model reads it, with stable step aliases."""
    record = {k: v for k, v in node.items() if _included(k, v)}
    frame_index = frame_indices.get(tuple(node.get("frame", ())))
    if frame_index is not None:
        record.pop("frame")
        record["frame_index"] = frame_index
    bounds = node.get("bounds")
    if bounds:
        record["bounds"] = [
            int(bounds[key]) if float(bounds[key]).is_integer() else round(bounds[key], 2)
            for key in ("x", "y", "width", "height")
        ]
    if "options" in node:
        record["options"] = [
            {k: v for k, v in option.items() if v is not False and not (k == "index" and v == pos)}
            for pos, option in enumerate(node["options"])
        ]
    if node.get("placeholder") and "attributes" in node:
        attributes = {
            key: value for key, value in node["attributes"].items()
            if key not in {"placeholder", "aria-placeholder"} or value != node["placeholder"]
        }
        if attributes:
            record["attributes"] = attributes
        else:
            del record["attributes"]
    record["id"] = aliases.get(node.get("id"), node.get("id"))
    if record.get("parent_id") in aliases:
        record["parent_id"] = aliases[record["parent_id"]]
    if "controls" in record:
        record["controls"] = [aliases.get(node_id, node_id) for node_id in record["controls"]]
    return record


def _model_observation(view: dict[str, Any], aliases: dict[str, str]) -> dict[str, Any]:
    """Project native browser nodes without changing the observation used by replay or ref resolution."""
    nodes = view.get("nodes")
    if not nodes:
        return view
    frame_indices = {tuple(f["frame"]): i for i, f in enumerate(view.get("frames", [])) if f.get("frame")}
    compact = dict(view, nodes=[_compact_record(node, aliases, frame_indices) for node in nodes])
    compact.pop("tree", None)
    compact["frames"] = [
        f if f.get("tree") == "<frame unavailable>" else {k: v for k, v in f.items() if k != "tree"}
        for f in view.get("frames", [])
    ]
    return compact


def _trim_nodes_to_budget(nodes: list[dict[str, Any]], remaining: int) -> list[dict[str, Any]]:
    """Keep focused and visible interactive controls along with their context ancestors."""
    precedence = sorted(
        nodes,
        key=lambda node: (
            not node.get("focused"),
            not node.get("in_viewport"),
            not (node.get("editable") or node.get("role") in _CONTROL_ROLES),
        ),
    )
    by_id = {node["id"]: node for node in nodes}
    costs = {node_id: len(canonical(node).encode()) + 1 for node_id, node in by_id.items()}
    listed: set[str] = set()
    budget = remaining + 1  # The first node needs no comma.
    for node in precedence:
        pending: set[str] = set()
        node_id = node["id"]
        while node_id in by_id and node_id not in listed and node_id not in pending:
            pending.add(node_id)
            node_id = by_id[node_id].get("parent_id")
        cost = sum(costs[item] for item in pending)
        if cost > budget:
            continue
        listed.update(pending)
        budget -= cost
    if not listed:
        return []
    kept = [dict(node) for node in nodes if node["id"] in listed]
    for node in kept:
        if "controls" in node:
            node["controls"] = [target for target in node["controls"] if target in listed]
            if not node["controls"]:
                del node["controls"]
    return kept


def _fit_input_budget(
    payload: dict[str, Any],
    rules: str,
    screenshot: str | None,
    options: dict[str, Any],
    limit: int,
    *,
    native_nodes: bool,
) -> None:
    """Estimate text in UTF-8 bytes and the PNG in 28-pixel patches, as in upstream."""
    overhead = len(rules.encode()) + len(canonical(options).encode()) + 32
    if screenshot:
        overhead += _screenshot_tokens(screenshot)
    available = limit - overhead
    if len(canonical(payload).encode()) <= available:
        return
    if payload.pop("prior_steps", None) is not None and len(canonical(payload).encode()) <= available:
        return
    history = payload.get("history")
    if isinstance(history, list):
        for keep in (8, 2, 0):
            if len(history) <= keep:
                continue
            payload["history"] = history[-keep:] if keep else []
            if len(canonical(payload).encode()) <= available:
                return
    view = payload.get("observation", {})
    if native_nodes and view.get("nodes"):
        nodes = view["nodes"]
        view["nodes"], view["truncated"] = [], True
        remaining = available - len(canonical(payload).encode())
        if remaining >= 0:
            kept = _trim_nodes_to_budget(nodes, remaining)
            if kept:
                view["nodes"] = kept
                return
    raise E2EError("STEP_BUDGET_EXHAUSTED", "request exceeds the configured model input budget")


def _wire_content(payload: dict[str, Any]) -> str:
    """Serialize a request with stable fields first, so a provider can cache the prefix."""
    keys = [key for key in _WIRE_ORDER if key in payload]
    keys.extend(key for key in payload if key not in _WIRE_ORDER)
    return "{" + ",".join(f"{json.dumps(key)}:{canonical(payload[key])}" for key in keys) + "}"


def _extract_observation_payload(content: Any) -> tuple[dict[str, Any] | None, int | None]:
    if isinstance(content, list):
        for idx, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                try:
                    payload = json.loads(part["text"])
                except ValueError:
                    continue
                if isinstance(payload, dict) and "observation" in payload:
                    return payload, idx
        return None, None
    if isinstance(content, str):
        try:
            payload = json.loads(content)
        except ValueError:
            return None, None
        if isinstance(payload, dict) and "observation" in payload:
            return payload, None
    return None, None


def _elide_superseded_screens(messages: list[dict[str, Any]], *, current_is_full: bool) -> None:
    """Keep the latest full screen and its update chain, along with action receipts and events."""
    have_baseline = current_is_full
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message["role"] != "user":
            continue
        content = message.get("content")
        payload, part_index = _extract_observation_payload(content)
        if payload is None:
            continue
        view = payload["observation"]
        if have_baseline and ("nodes" in view or "changes" in view):
            payload["observation"] = {
                "superseded": True,
                **{key: view[key] for key in ("id", "dialogs", "downloads") if key in view},
            }
            updated = _wire_content(payload)
            if part_index is not None:
                parts = list(content)
                parts[part_index] = dict(parts[part_index], text=updated)
                messages[index] = dict(message, content=parts)
            else:
                messages[index] = dict(message, content=updated)
        elif "nodes" in view:
            have_baseline = True


def _elide_superseded_screenshots(
    messages: list[dict[str, Any]],
    *,
    current_has_screenshot: bool,
    preserve: int = 2,
    batch: int = 3,
) -> bool:
    """Elide older screenshots in one batch once enough stale images accumulate."""
    positions = []
    for m_idx, message in enumerate(messages):
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        for p_idx, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                positions.append((m_idx, p_idx))
    stale = len(positions) + (1 if current_has_screenshot else 0) - preserve
    if stale < batch:
        return False
    to_elide = set(positions[:stale])
    for m_idx in sorted({idx for idx, _ in to_elide}):
        parts = list(messages[m_idx]["content"])
        for p_idx in range(len(parts)):
            if (m_idx, p_idx) in to_elide:
                parts[p_idx] = dict(_SCREENSHOT_ELIDED_PART)
        messages[m_idx] = dict(messages[m_idx], content=parts)
    return True


def _map_action_refs(
    action: dict[str, Any],
    refs: dict[str, str],
    observation_id: str | None = None,
) -> dict[str, Any]:
    mapped = dict(action)
    for field in ("target", "to", "container"):
        target = action.get(field)
        if (
            isinstance(target, dict)
            and target.get("by") == "ref"
            and isinstance(target.get("value"), str)
            and target["value"] in refs
            and (observation_id is None or target.get("observation") == observation_id)
        ):
            mapped[field] = dict(target, value=refs[target["value"]])
    return mapped


def _record_usage(metrics: dict[str, Any], usage: Any, price: tuple[float, ...] | None = None) -> None:
    if not isinstance(usage, dict):
        metrics["token_accounting"] = "adapter-upper-bound"
        return
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    cache_write = usage.get("cache_creation_input_tokens")
    if cache_write is None and isinstance(details, dict):
        cache_write = details.get("cache_creation_tokens")
    if cache_write is None:
        cache_write = usage.get("prompt_cache_write_tokens")
    values = {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "cached_prompt_tokens": usage.get("prompt_cache_hit_tokens", cached),
        "cache_write_tokens": cache_write,
    }
    values = {key: value for key, value in values.items() if type(value) is int and value >= 0}
    if "prompt_tokens" not in values or "completion_tokens" not in values:
        metrics["token_accounting"] = "adapter-upper-bound"
    for key, value in values.items():
        metrics[key] = metrics.get(key, 0) + value
    prompt = values.get("prompt_tokens")
    if prompt is not None:
        metrics["peak_prompt_tokens"] = max(metrics.get("peak_prompt_tokens", 0), prompt)
    reported_cost = usage.get("cost")
    if reported_cost is None:
        reported_cost = usage.get("total_cost", usage.get("cost_usd"))
    if isinstance(reported_cost, (int, float)) and not isinstance(reported_cost, bool) and reported_cost >= 0:
        metrics["reported_cost_usd"] = round(metrics.get("reported_cost_usd", 0.0) + float(reported_cost), 6)
    if price is not None:
        if len(price) == 3:
            cached_hit = min(prompt or 0, values.get("cached_prompt_tokens", 0))
            uncached = max(0, (prompt or 0) - cached_hit)
            cost = (
                uncached * price[0]
                + cached_hit * price[2]
                + values.get("completion_tokens", 0) * price[1]
            ) / 1_000_000
        else:
            cost = ((prompt or 0) * price[0] + values.get("completion_tokens", 0) * price[1]) / 1_000_000
        metrics["estimated_cost_usd"] = round(metrics.get("estimated_cost_usd", 0.0) + cost, 6)
    elif isinstance(reported_cost, (int, float)) and not isinstance(reported_cost, bool) and reported_cost >= 0:
        metrics["estimated_cost_usd"] = round(metrics.get("estimated_cost_usd", 0.0) + float(reported_cost), 6)

"""Stateful transcript compaction, turn budgeting, and alias resolution for ChatCompletionsExecutor."""

from __future__ import annotations

import json
from typing import Any

from ._utils import canonical
from .errors import E2EError
from .model_compaction import (
    _NODE_RULES,
    _STATE_UPDATE_RULES,
    _elide_superseded_screens,
    _elide_superseded_screenshots,
    _fit_input_budget,
    _map_action_refs,
    _model_observation,
    _screenshot_tokens,
    _transcript_bytes,
    _wire_content,
)


def _strip_reasoning_after_compaction(messages: list[dict[str, Any]], snapshot: list[Any]) -> None:
    """Strip assistant ``reasoning_content`` at/after any rewritten message (Anthropic prefix rule)."""
    first_changed = next(
        (i for i, (msg, before) in enumerate(zip(messages, snapshot)) if msg.get("content") != before),
        None,
    )
    if first_changed is None:
        return
    for msg in messages[first_changed:]:
        if msg.get("role") == "assistant" and "reasoning_content" in msg:
            msg.pop("reasoning_content", None)


def compact_stateful_transcript(
    preview: Any,
    wire_payload: dict[str, Any],
    compact: dict[str, Any],
    screen: dict[str, Any],
    *,
    screenshot: str | None,
    overhead: int,
    limit: int | None,
) -> dict[str, Any]:
    """Elide superseded screens/screenshots or rebase transcript when budgets tighten."""
    before_contents = [msg.get("content") for msg in preview.messages]
    transcript_bytes = _transcript_bytes(preview.messages)
    turn_bytes = len(_wire_content(wire_payload).encode()) + overhead
    if preview.messages and (
        transcript_bytes > 32768 or (limit is not None and transcript_bytes + turn_bytes > limit)
    ):
        _elide_superseded_screens(preview.messages, current_is_full="nodes" in screen)
        _strip_reasoning_after_compaction(preview.messages, before_contents)
        transcript_bytes = _transcript_bytes(preview.messages)
    if preview.messages and limit is not None and transcript_bytes + turn_bytes > limit:
        if _elide_superseded_screenshots(
            preview.messages, current_has_screenshot=bool(screenshot), preserve=1, batch=1
        ):
            _strip_reasoning_after_compaction(preview.messages, before_contents)
            transcript_bytes = _transcript_bytes(preview.messages)
    if preview.messages and (
        transcript_bytes > 65536 or (limit is not None and transcript_bytes + turn_bytes > limit)
    ):
        rebased = [dict(msg) for msg in preview.messages]
        _elide_superseded_screens(rebased, current_is_full=True)
        _elide_superseded_screenshots(rebased, current_has_screenshot=bool(screenshot), preserve=1, batch=1)
        _strip_reasoning_after_compaction(rebased, before_contents)
        rebased_bytes = _transcript_bytes(rebased)
        full_payload = dict(wire_payload, observation=compact)
        full_bytes = len(_wire_content(full_payload).encode()) + overhead
        if rebased_bytes <= 65536 and (limit is None or rebased_bytes + full_bytes <= limit):
            preview.messages = rebased
            preview.present(compact, full=True)
            return full_payload
        preview.restart_conversation()
        preview.present(compact)
    return wire_payload


def prepare_stateful_turn(
    payload: dict[str, Any],
    view: dict[str, Any],
    presenter: Any,
    screenshot: str | None,
    rules: str,
    wire_options: dict[str, Any],
    limit: int | None,
    history_total: int,
) -> tuple[dict[str, Any], Any, dict[str, str], dict[str, Any], str]:
    """Prepare a stateful delta observation turn against the presenter's transcript."""
    preview = presenter.clone()
    aliases = preview.aliases(view)
    compact = _model_observation(view, aliases)
    rules += _NODE_RULES + _STATE_UPDATE_RULES
    _elide_superseded_screenshots(preview.messages, current_has_screenshot=bool(screenshot))
    screen = preview.present(compact)
    pending = max(0, history_total - preview.history_seen)
    wire_payload = payload
    if preview.messages:
        wire_payload = {
            key: payload[key]
            for key in (
                "kind", "single_action", "schema", "action_effect", "wind_down",
                "force_conclude", "vision_mode", "visual",
            )
            if key in payload
        }
        wire_payload["history"] = (payload.get("history") or [])[-pending:] if pending else []
        wire_payload["observation"] = screen
    image_tokens = _screenshot_tokens(screenshot, strict=limit is not None) if screenshot else 0
    overhead = len(rules.encode()) + len(canonical(wire_options).encode()) + 32 + image_tokens
    wire_payload = compact_stateful_transcript(
        preview, wire_payload, compact, screen, screenshot=screenshot, overhead=overhead, limit=limit,
    )
    if not preview.messages:
        payload["observation"] = compact
        wire_payload = payload
    return wire_payload, preview, aliases, compact, rules


def prepare_observation_turn(
    payload: dict[str, Any],
    screenshot: str | None,
    rules: str,
    wire_options: dict[str, Any],
    limit: int | None,
    native_browser: bool,
    presenter: Any,
    history_total: int,
) -> tuple[dict[str, Any], Any, dict[str, str], dict[str, Any] | None, str]:
    """Select stateful or stateless observation encoding and remap history node aliases."""
    aliases: dict[str, str] = {}
    preview = None
    compact = None
    wire_payload = payload
    view = payload.get("observation")
    if not isinstance(view, dict):
        return wire_payload, preview, aliases, compact, rules

    requested_stateful = bool(payload.pop("stateful", False))
    stateful = (
        requested_stateful
        and presenter is not None
        and not payload.get("explore")
        and not payload.get("repair")
        and bool(view.get("nodes"))
    )
    if requested_stateful and not stateful and presenter is not None:
        presenter.restart_conversation()
    if stateful:
        wire_payload, preview, aliases, compact, rules = prepare_stateful_turn(
            payload, view, presenter, screenshot, rules, wire_options, limit, history_total
        )
    elif presenter is not None:
        aliases = presenter.aliases(view)
    elif native_browser:
        aliases = {node["id"]: f"n{i}" for i, node in enumerate(view.get("nodes", []), 1)}

    if not stateful:
        compact = _model_observation(view, aliases) if aliases else view
        if compact is not view:
            rules += _NODE_RULES
            payload["observation"] = compact
    if "history" in wire_payload:
        owner = preview if preview is not None else presenter
        history_aliases = owner.history_aliases() if owner is not None else aliases
        wire_payload["history"] = [
            dict(entry, action=_map_action_refs(entry["action"], history_aliases))
            if isinstance(entry.get("action"), dict)
            else entry
            for entry in wire_payload["history"]
        ]
    return wire_payload, preview, aliases, compact, rules


def apply_budget_limit(
    payload: dict[str, Any],
    wire_payload: dict[str, Any],
    view: Any,
    compact: dict[str, Any] | None,
    preview: Any,
    aliases: dict[str, str],
    rules: str,
    screenshot: str | None,
    wire_options: dict[str, Any],
    limit: int | None,
) -> dict[str, Any]:
    """Fit ``wire_payload`` inside ``limit``, rebasing a stateful delta onto a full screen if needed."""
    if limit is None:
        return wire_payload
    retained = _transcript_bytes(preview.messages) if preview else 0
    try:
        _fit_input_budget(wire_payload, rules, screenshot, wire_options, limit - retained, native_nodes=bool(aliases))
        return wire_payload
    except E2EError as exc:
        if (
            exc.code == "STEP_BUDGET_EXHAUSTED"
            and preview is not None
            and isinstance(wire_payload.get("observation"), dict)
            and "changes" in wire_payload["observation"]
            and isinstance(view, dict)
            and view.get("nodes")
            and compact is not None
        ):
            preview.restart_conversation()
            preview.present(compact, full=True)
            rebased_payload = dict(payload, observation=compact)
            _fit_input_budget(rebased_payload, rules, screenshot, wire_options, limit, native_nodes=bool(aliases))
            return rebased_payload
        raise


def finalize_response_state(
    result: dict[str, Any],
    reply: tuple[dict[str, Any], ...],
    view: Any,
    wire_payload: dict[str, Any],
    content: Any,
    preview: Any,
    presenter: Any,
    aliases: dict[str, str],
    history_total: int,
    step_sink: Any,
) -> dict[str, Any]:
    """Resolve short node aliases back to observation IDs and commit the stateful turn."""
    if aliases and isinstance(view, dict) and ("action" in result or isinstance(result.get("actions"), list)):
        owner = preview if preview is not None else presenter
        refs = owner.resolver() if owner is not None else {alias: original for original, alias in aliases.items()}
        sent = wire_payload["observation"]
        visible_ids = {aliases[node["id"]] for node in view.get("nodes", []) if node["id"] in aliases}
        if "nodes" in sent:
            visible_ids &= {node["id"] for node in sent["nodes"]}
        refs = {alias: node_id for alias, node_id in refs.items() if alias in visible_ids}
        if isinstance(result.get("action"), dict):
            result["action"] = _map_action_refs(result["action"], refs, view["id"])
        if isinstance(result.get("actions"), list):
            result["actions"] = [
                _map_action_refs(action, refs, view["id"]) if isinstance(action, dict) else action
                for action in result["actions"]
            ]
    if preview is not None:
        if step_sink is not None:
            _, redact = step_sink
            for message in reply:
                for key in ("content", "reasoning_content"):
                    if isinstance(message.get(key), str):
                        message[key] = redact(message[key])
                for call in message.get("tool_calls") or ():
                    function = call["function"]
                    arguments = json.loads(function["arguments"])
                    function["arguments"] = canonical({key: redact(value) for key, value in arguments.items()})
        preview.messages.extend([{"role": "user", "content": content}, *reply])
        preview.history_seen = history_total
        presenter.adopt(preview)
    return result

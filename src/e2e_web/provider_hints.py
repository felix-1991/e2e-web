"""Provider-specific prompt-cache hints for built-in HTTP model adapters."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import re
from typing import Any
from urllib.parse import urlsplit

_EPHEMERAL_CACHE_CONTROL = {"type": "ephemeral"}
_BEDROCK_ANTHROPIC_RE = re.compile(r"(?:^|\.)anthropic\.claude", re.IGNORECASE)


def prompt_cache_key(system_prompt: str) -> str:
    """Return a stable routing key derived from the step's system prompt."""
    digest = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:16]
    return f"e2e-{digest}"


def speaks_anthropic(model: str, endpoint: str = "") -> bool:
    """Return whether a model/endpoint accepts Anthropic ephemeral cache breakpoints."""
    lowered_model = (model or "").lower()
    host = (urlsplit(endpoint).hostname or "").lower() if endpoint else ""
    if lowered_model.startswith("anthropic/") or _BEDROCK_ANTHROPIC_RE.search(lowered_model):
        return True
    if host.endswith("anthropic.com") or host.endswith("openrouter.ai"):
        return "claude" in lowered_model or lowered_model.startswith("anthropic/")
    return False


def supports_openai_cache_key(model: str, endpoint: str = "") -> bool:
    """Return whether an endpoint is official OpenAI or Azure OpenAI supporting prompt_cache_key."""
    if not endpoint:
        return False
    host = (urlsplit(endpoint).hostname or "").lower()
    return host == "api.openai.com" or host.endswith(".openai.azure.com")


def _strip_cache_control(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if not isinstance(content, list):
        return message
    cleaned_parts = []
    changed = False
    for part in content:
        if isinstance(part, dict) and "cache_control" in part:
            copied = dict(part)
            copied.pop("cache_control", None)
            cleaned_parts.append(copied)
            changed = True
        else:
            cleaned_parts.append(part)
    if not changed:
        return message
    updated = dict(message)
    updated["content"] = cleaned_parts
    return updated


def _mark_message_breakpoint(message: dict[str, Any]) -> dict[str, Any]:
    updated = dict(message)
    content = updated.get("content")
    if isinstance(content, str):
        updated["content"] = [
            {"type": "text", "text": content, "cache_control": dict(_EPHEMERAL_CACHE_CONTROL)},
        ]
        return updated
    if isinstance(content, list) and content:
        parts = [dict(part) if isinstance(part, dict) else part for part in content]
        if isinstance(parts[-1], dict):
            parts[-1]["cache_control"] = dict(_EPHEMERAL_CACHE_CONTROL)
            updated["content"] = parts
    return updated


def _apply_anthropic_breakpoints(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not messages:
        return messages
    updated = [_strip_cache_control(message) for message in messages]
    if updated[0].get("role") == "system":
        updated[0] = _mark_message_breakpoint(updated[0])
    if len(updated) > 1:
        updated[-1] = _mark_message_breakpoint(updated[-1])
    return updated


def apply_provider_hints(
    payload: dict[str, Any],
    *,
    model: str,
    endpoint: str,
    system_prompt: str,
) -> dict[str, Any]:
    """Return a payload enriched with non-destructive prompt-cache hints when supported."""
    if speaks_anthropic(model, endpoint):
        enriched = deepcopy(payload)
        messages = enriched.get("messages")
        if isinstance(messages, list):
            enriched["messages"] = _apply_anthropic_breakpoints(messages)
        return enriched
    if supports_openai_cache_key(model, endpoint):
        enriched = dict(payload)
        enriched.setdefault("prompt_cache_key", prompt_cache_key(system_prompt))
        enriched.setdefault("store", False)
        return enriched
    return payload

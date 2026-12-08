"""Project tool definitions, platform filtering, and harness ToolContext injection."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import inspect
from typing import Any

from .errors import E2EError
from .types import Tool

_DEFINED_TOOL_ATTR = "_e2e_defined_tool"
RESERVED_TOOL_NAMES = frozenset({
    "complete_step", "observe", "screenshot", "report_finding",
    "click", "double_click", "right_click", "long_press", "hover",
    "type", "fill", "fill_secret", "type_secret", "clear", "press",
    "select", "check", "uncheck", "upload", "drag",
    "scroll", "scroll_find", "scroll_until", "scroll_into_view",
    "navigate", "reload", "back", "forward", "wait",
    "new_tab", "switch_tab", "close_tab", "resize_viewport", "dialog",
    "click_at", "double_click_at", "right_click_at", "long_press_at",
    "hover_at", "press_at", "type_at", "drag_at", "tap_at", "tool",
})


@dataclass(frozen=True)
class ToolContext:
    """Harness capabilities provided to context-aware project tools."""

    observe: Callable[..., dict[str, Any]]
    read_style: Callable[..., dict[str, str]]
    attach_screenshot: Callable[..., str | None]


def _validate_platforms(platforms: Sequence[str] | None) -> tuple[str, ...] | None:
    if platforms is None:
        return None
    if isinstance(platforms, (str, bytes)) or not isinstance(platforms, Sequence) or not platforms:
        raise E2EError("INVALID_ARGUMENT", "tool platforms must be a non-empty sequence of platform names")
    cleaned: list[str] = []
    for item in platforms:
        if not isinstance(item, str) or not item.strip():
            raise E2EError("INVALID_ARGUMENT", "tool platforms must contain non-empty strings")
        if item not in cleaned:
            cleaned.append(item)
    return tuple(cleaned)


def define_tool(
    name: str,
    description: str,
    schema: Mapping[str, Any],
    handler: Callable[..., Any],
    *,
    mutates: bool = False,
    platforms: Sequence[str] | None = None,
) -> Tool:
    """Build and validate a project ``Tool`` with optional platform scope and context support."""
    if not isinstance(name, str) or not name.strip():
        raise E2EError("INVALID_ARGUMENT", "define_tool requires a non-empty tool name")
    clean_name = name.strip()
    if clean_name in RESERVED_TOOL_NAMES:
        raise E2EError("INVALID_ARGUMENT", f"tool name {clean_name!r} is reserved by the agent harness")
    if not isinstance(description, str) or not description.strip():
        raise E2EError("INVALID_ARGUMENT", "define_tool requires a non-empty description")
    if not isinstance(schema, Mapping):
        raise E2EError("INVALID_ARGUMENT", "define_tool requires a JSON schema mapping")
    if not callable(handler):
        raise E2EError("INVALID_ARGUMENT", "define_tool requires a callable handler")
    if type(mutates) is not bool:
        raise E2EError("INVALID_ARGUMENT", "define_tool mutates must be a boolean")
    tool = Tool(
        name=name.strip(),
        description=description.strip(),
        schema=dict(schema),
        handler=handler,
        mutates=mutates,
        platforms=_validate_platforms(platforms),
    )
    object.__setattr__(tool, _DEFINED_TOOL_ATTR, True)
    return tool


def is_defined_tool(value: Any) -> bool:
    """Return True when ``value`` is a ``Tool`` created via ``define_tool``."""
    return isinstance(value, Tool) and getattr(value, _DEFINED_TOOL_ATTR, False) is True


def tool_applies_to(tool: Tool, platform: str = "web") -> bool:
    """Return True when ``tool`` is enabled for ``platform``."""
    return tool.platforms is None or platform in tool.platforms


def _accepts_context_argument(handler: Callable[..., Any]) -> bool:
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):
        return False
    positional = [
        param
        for param in signature.parameters.values()
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(positional) >= 2:
        return True
    if any(param.kind == inspect.Parameter.VAR_POSITIONAL for param in signature.parameters.values()):
        return False
    return "context" in signature.parameters


def invoke_tool_handler(tool: Tool, arguments: dict[str, Any], context: ToolContext | None = None) -> Any:
    """Call ``tool.handler`` with ``arguments`` and optional ``ToolContext`` if the handler accepts it."""
    if context is not None and _accepts_context_argument(tool.handler):
        try:
            signature = inspect.signature(tool.handler)
        except (TypeError, ValueError):
            return tool.handler(arguments)
        positional = [
            param
            for param in signature.parameters.values()
            if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(positional) >= 2:
            return tool.handler(arguments, context)
        if "context" in signature.parameters:
            return tool.handler(arguments, context=context)
    return tool.handler(arguments)

"""Shared constants, loop guards, and request-budget helpers for Agent and WebSession."""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any
import unicodedata

from ._utils import (
    INSTRUCTION_RESERVE,
    MIN_OBSERVATION_BYTES,
    canonical,
    clean_diagnostic,
    image_patch_tokens,
    normalize,
    png_size,
    trim_observation,
    truncate_utf8,
)
from .errors import E2EError

# Request-side budgets: one tool result or history entry is a receipt, not a transcript.
MAX_TOOL_OUTPUT_LINES, MAX_TOOL_OUTPUT_BYTES = 400, 16384
MAX_HISTORY_ENTRIES, MAX_HISTORY_BYTES, MAX_RESULT_BYTES = 24, 24576, 2048
MAX_PRIOR_LABEL_BYTES, MAX_PRIOR_HANDOFF_BYTES, MAX_PRIOR_BYTES = 256, 700, 8192
MAX_INSTRUCTION_BYTES = 8192
MAX_TRACE_INPUT_CHARS = 4096

# Rollout reasons that make a recorded end state unprovable, mirroring upstream STALE_REASONS.
STALE_REASONS = frozenset({
    "invalid-entry", "wrong-context", "target-not-found", "target-ambiguous",
    "viewport-changed", "route-changed", "action-failed", "action-uncertain", "end-mismatch",
})
# Failures the model can act on instead of ending the whole step.
RECOVERABLE_ACTION_CODES = frozenset({
    "NODE_STALE", "LOCATOR_NOT_FOUND", "LOCATOR_AMBIGUOUS", "ACTION_FAILED",
    "ACTION_MAY_HAVE_COMMITTED", "POLICY_DENIED",
})
BLOCKABLE_CODES = frozenset({
    "AUTOMATION_UNSUPPORTED", "APP_UNREACHABLE", "APP_NOT_OPEN", "AUTH_REQUIRED",
    "AUTHENTICATION_FAILED", "AUTH_CREDENTIAL_UNAVAILABLE", "AUTH_CREDENTIAL_INVALID",
    "SECRET_UNAVAILABLE", "ENV_UNAVAILABLE", "ENVIRONMENT_UNAVAILABLE",
    "SEED_DATA_MISSING", "TEST_SETUP_FAILED", "ELEMENT_NOT_FOUND",
    "PRECONDITION_FAILED", "POLICY_DENIED",
})
TRANSIENT_SESSION_ERRORS = frozenset({
    "MODEL_UNAVAILABLE", "MODEL_PROVIDER_FAILED", "CANCELLED", "BROWSER_CONNECTION_FAILED",
})
ACTION_TEMPLATE_SKIP_KEYS = frozenset({"op", "by", "secret", "purpose", "role"})
INTERACTIVE_ROLES = frozenset({
    "button", "link", "textbox", "searchbox", "combobox", "listbox", "option",
    "checkbox", "radio", "switch", "slider", "spinbutton", "tab", "menuitem",
    "menuitemcheckbox", "menuitemradio", "treeitem",
})
MAX_ACTION_FAILURES = 5
MAX_SAME_ACTION_FAILURES = 2
WAITING_OPS = frozenset({"observe", "screenshot", "wait"})
ACTIVATION_OPS = frozenset({"click", "double_click", "right_click", "long_press", "click_at", "press", "press_at"})
RELOCATION_RETRY_DELAYS = (0.1, 0.3, 0.6, 1.0, 3.0)
MAX_RELOCATION_WAIT = 15
_MONTH_NAMES = (
    r"january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan\.?|feb\.?|mar\.?|apr\.?|jun\.?|jul\.?|aug\.?|sept?\.?|oct\.?|nov\.?|dec\.?"
)
DATE_OR_TIME = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
    r"|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b"
    r"|\b(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?=\b|[ap]\.?m\b)"
    rf"|\b(?:{_MONTH_NAMES})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTH_NAMES})(?:,?\s+\d{{4}})?\b",
    re.I | re.A,
)
FOCUS_ONLY_KEYS = re.compile(
    r"^(?:(?:Shift|Control|Alt|Meta)\+)*(?:Tab|Arrow(?:Left|Right|Up|Down)|Home|End|PageUp|PageDown)$",
    re.I,
)
MAX_SHOWN_TEXTS = 4096
TRACE_SCREEN_APIS = frozenset({
    "goto", "reload", "back", "forward",
    "new_tab", "switch_tab", "close_tab",
    "fill_secret", "restore_state", "reset", "restart",
})
HELD_STILL_SECONDS = 1.0
SETTLE_SECONDS = {
    "click": 2.0, "double_click": 2.0, "right_click": 1.5, "long_press": 1.5,
    "click_at": 2.0, "press": 1.5, "press_at": 1.5, "select": 2.0, "select_at": 2.0,
    "check": 2.0, "uncheck": 2.0, "drag": 1.5, "drag_at": 1.5, "upload": 2.0,
    "fill": 2.0, "type": 2.0, "type_at": 2.0, "hover": 2.0, "hover_at": 2.0, "blur": 1.5,
    "scroll": 0.5, "scroll_to": 0.5, "scroll_find": 0.5,
    "switch_tab": 2.0, "close_tab": 2.0, "resize_viewport": 0.5, "tool": 0.5,
    "navigate": 2.0, "back": 2.0, "forward": 2.0, "reload": 2.0,
}
SETTLE_MODE = {
    "fill": "after-change",
    "type": "after-change",
    "type_at": "after-change",
}
_CLOCK = re.compile(r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s*[ap]\.?m\.?)?(?![\d:])", re.I)


def mask_clock(value: Any) -> Any:
    if isinstance(value, str):
        return _CLOCK.sub("<time>", value)
    if isinstance(value, list):
        return [mask_clock(item) for item in value]
    if isinstance(value, dict):
        return {key: mask_clock(item) for key, item in value.items()}
    return value


def schema_shape(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in {"type", "enum", "const", "required", "nullable", "description", "$ref"}:
            result[key] = value
        elif key in {"properties", "$defs", "definitions"}:
            result[key] = {name: schema_shape(subschema) for name, subschema in value.items()}
        elif key in {"anyOf", "oneOf", "allOf", "prefixItems"} or (key == "items" and isinstance(value, list)):
            members = [schema_shape(subschema) for subschema in value]
            if key == "allOf":
                members = [member for member in members if member not in ({}, {"type": schema.get("type")})]
            if members:
                result[key] = members
        elif key in {"items", "additionalProperties"}:
            result[key] = schema_shape(value)
    return result


def trace_value(value: Any) -> Any:
    if isinstance(value, str):
        if value.startswith("data:") and ";base64," in value:
            return "[binary omitted]"
        return clean_diagnostic(value)
    if isinstance(value, dict):
        return {
            key: "[binary omitted]"
            if key == "screenshot" and isinstance(item, str) and not item.endswith(".png")
            else trace_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [trace_value(item) for item in value]
    return value


def repair_note(exc: E2EError, redact: Any) -> str:
    """Quote the rejected response so one repair can correct it."""
    note = f"Previous response was rejected: {truncate_utf8(redact(str(exc)), 500)}. Do not repeat it."
    raw = truncate_utf8(redact(str(getattr(exc, "raw_text", "") or "")), 2000)
    return note + (f" previous response: {raw}" if raw else "") + " Return a corrected JSON object."


class LoopGuard:
    """Check trailing repeats and short cycles, with separate budgets for passive looks."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.looks = 0
        self.unchanged = 0
        self.last_screen: str | None = None

    def check(self, op: str, action: str, screen: str) -> str | None:
        if op in WAITING_OPS:
            self.looks += 1
            self.unchanged = self.unchanged + 1 if screen == self.last_screen else 1
            self.last_screen = screen
            if self.unchanged >= 10 or self.looks >= 20:
                raise E2EError("STEP_NO_CONCLUSION", "too many consecutive waits for a page outcome")
            warning = (
                "Repeated observations are not resolving the step. Use the current evidence to act, "
                "conclude, or report what blocks progress."
            )
            result: str | None = warning if self.unchanged == 6 or self.looks == 12 else None
        else:
            self.looks = self.unchanged = 0
            result = None

        self.calls.append((op, action, screen))
        self.calls = self.calls[-12:]
        for period in range(1, min(4, len(self.calls)) + 1):
            window = self.calls[-period:]
            if all(call[0] in WAITING_OPS for call in window) or (period > 1 and len(set(window)) == 1):
                continue
            repeats = 1
            offset = len(self.calls) - 2 * period
            while offset >= 0 and self.calls[offset : offset + period] == window:
                repeats += 1
                offset -= period
            warn_at, stop_at = (3, 5) if period == 1 else (2, 3)
            if repeats >= stop_at:
                raise E2EError("STEP_NO_CONCLUSION", "the same action or short action sequence is repeating")
            if repeats == warn_at:
                result = "The same actions keep returning to the same screen. Change approach or report the blocker."
        return result


def fixed_bytes(request: dict[str, Any]) -> int:
    envelope = {key: value for key, value in request.items() if key != "screenshot"}
    envelope["observation"] = None
    return len(canonical(envelope).encode()) - len("null")


def shrink_context(request: dict[str, Any]) -> dict[str, Any]:
    shrunk = dict(request)
    if shrunk.pop("prior_steps", None) is not None:
        return shrunk
    history = shrunk.get("history")
    if isinstance(history, list) and history:
        entries = [entry for entry in history if not (isinstance(entry, dict) and set(entry) == {"notice"})]
        keep = 8 if len(entries) > 8 else 2 if len(entries) > 2 else 0
        if keep < len(entries):
            kept = entries[-keep:] if keep else []
            if kept:
                kept = [{"notice": f"[{len(entries) - len(kept)} earlier actions omitted]"}, *kept]
            shrunk["history"] = kept
            return shrunk
    if any(
        isinstance(entry, dict) and isinstance(entry.get("result"), str) and len(entry["result"]) > 512
        for entry in shrunk.get("history") or ()
    ):
        return dict(
            shrunk,
            history=[
                dict(entry, result=truncate_utf8(entry["result"], 512))
                if isinstance(entry, dict) and isinstance(entry.get("result"), str)
                else entry
                for entry in shrunk.get("history") or ()
            ],
        )
    return request


def fit_request(request: dict[str, Any], limit: int) -> dict[str, Any]:
    observation = request.get("observation")
    if not isinstance(observation, dict):
        return request
    image = 0
    if request.get("screenshot"):
        try:
            width, height = png_size(base64.b64decode(request["screenshot"][:32], validate=True))
        except (ValueError, binascii.Error):
            raise E2EError("INVALID_ARGUMENT", "input budgeting requires a PNG screenshot") from None
        image = image_patch_tokens(width, height)
    for _ in range(5):
        available = limit - fixed_bytes(request) - INSTRUCTION_RESERVE - image
        if available >= MIN_OBSERVATION_BYTES:
            break
        shrunk = shrink_context(request)
        if shrunk is request:
            break
        request = shrunk
    remaining = limit - fixed_bytes(request) - image
    available = min(remaining, max(MIN_OBSERVATION_BYTES, remaining - INSTRUCTION_RESERVE))
    if len(canonical(observation).encode()) <= available:
        return request
    return dict(request, observation=trim_observation(observation, available))


def shrink_request(request: dict[str, Any]) -> dict[str, Any]:
    shrunk = dict(request)
    shrunk.pop("prior_steps", None)
    history = shrunk.get("history")
    if isinstance(history, list) and len(history) > 8:
        shrunk["history"] = history[-8:]
    view = shrunk.get("observation")
    if isinstance(view, dict):
        size = len(canonical(view).encode())
        if size > MIN_OBSERVATION_BYTES:
            shrunk["observation"] = trim_observation(view, max(MIN_OBSERVATION_BYTES, size // 2))
        elif view.get("nodes"):
            shrunk["observation"] = dict(view, nodes=view["nodes"][: max(1, len(view["nodes"]) // 2)], truncated=True)
    return shrunk


def validate_instruction(instruction: Any, api: str = "step") -> str:
    """Validate and NFC-normalize an agent instruction within the 8 KiB UTF-8 ceiling."""
    if not isinstance(instruction, str):
        raise E2EError("INVALID_ARGUMENT", f"{api} instruction must be nonempty text")
    normalized = unicodedata.normalize("NFC", instruction)
    if not normalized.strip():
        raise E2EError("INVALID_ARGUMENT", f"{api} instruction must be nonempty text")
    if len(normalized.encode("utf-8")) > MAX_INSTRUCTION_BYTES:
        raise E2EError(
            "INVALID_ARGUMENT",
            f"{api} instruction exceeds {MAX_INSTRUCTION_BYTES} bytes",
        )
    return normalized


def normal_text(text: str) -> str:
    return re.sub(r"\s+", " ", normalize(text)).casefold()


def word_in(text: str, needle: str) -> bool:
    start = 0
    while (at := text.find(needle, start)) >= 0:
        before = text[at - 1] if at else " "
        end = at + len(needle)
        after = text[end] if end < len(text) else " "
        if not before.isalnum() and not after.isalnum():
            return True
        start = at + 1
    return False

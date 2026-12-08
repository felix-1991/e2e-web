"""Model error classification, forced tool-choice fallback patterns, and client headers."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version as _package_version
import platform
import re
from typing import Any

from .errors import E2EError

_UNSERVED_MODEL_ATTR = "_e2e_unserved_model_explanation"

try:
    _VERSION = _package_version("e2e-web")
except PackageNotFoundError:
    _VERSION = "0.2.0"

_OS_LABEL = platform.system().lower() or "unknown"
_ARCH_LABEL = platform.machine().lower() or "unknown"
MODEL_USER_AGENT = f"e2e-web/{_VERSION} ({_OS_LABEL}; {_ARCH_LABEL})"
_JSON_FENCE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.S | re.I)
_UNSERVED_MODEL_RE = re.compile(
    r"model\b.{0,80}\b(?:not found|does not exist|not available|not supported|deprecated|no endpoints)|"
    r"(?:unknown|invalid)\s+model|"
    r"\bno endpoints found\b",
    re.I,
)

FORCED_CHOICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"tool_choice.*not supported", re.I),
    re.compile(r"does not support (?:this |the )?tool_choice", re.I),
    re.compile(r"tool_choice.*(?:unsupported|is not allowed|cannot be|invalid|required)", re.I),
    re.compile(r"only\W+auto\W+is supported for\W+tool_choice", re.I),
    re.compile(r"(?:forced|required) tool (?:choice|call|use).*not supported", re.I),
    re.compile(r"does not support (?:forced|required) tool", re.I),
    re.compile(r"(?:required|unsupported).{0,150}tool.choice", re.I),
)

STRUCTURED_FORMAT_PATTERN = re.compile(r"response.format|json.schema|structured.output", re.I)


def model_request_headers(custom_headers: dict[str, str], api_key: str | None) -> dict[str, str]:
    """Assemble outbound HTTP headers with default client identity and bearer auth."""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": MODEL_USER_AGENT,
        "HTTP-Referer": "https://e2e.dev",
        "X-Title": "e2e-web",
        **custom_headers,
    }
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    return headers


def strip_json_fences(text: str) -> str:
    """Strip outer markdown ```` ```json ... ``` ```` code fences when present."""
    if not isinstance(text, str):
        return text
    match = _JSON_FENCE.match(text)
    return match.group(1).strip() if match else text


def detect_unserved_model(status: int | None, body: str) -> str | None:
    """Return a concise explanation when a provider error indicates an unserved model."""
    if status not in {400, 404} or not isinstance(body, str) or not body:
        return None
    if _UNSERVED_MODEL_RE.search(body):
        return f"the configured model is not served by this provider (HTTP {status})"
    return None


def is_forced_tool_choice_rejected(status: int | None, body: str) -> bool:
    """Return True when a 4xx provider response rejects forced/required ``tool_choice``."""
    if isinstance(status, int) and not 400 <= status < 500:
        return False
    if not isinstance(body, str) or not body:
        return False
    return any(pattern.search(body) for pattern in FORCED_CHOICE_PATTERNS)


def is_structured_format_rejected(status: int | None, body: str) -> bool:
    """Return True when a 400/422 provider response rejects ``json_schema`` structured output."""
    return status in {400, 422} and isinstance(body, str) and bool(STRUCTURED_FORMAT_PATTERN.search(body))


def mark_unserved_model(error: E2EError, explanation: str) -> E2EError:
    """Attach an unserved-model explanation to ``error`` and return it."""
    setattr(error, _UNSERVED_MODEL_ATTR, explanation)
    return error


def unserved_model_explanation(error: Any) -> str | None:
    """Read an unserved-model explanation attached via ``mark_unserved_model``."""
    value = getattr(error, _UNSERVED_MODEL_ATTR, None)
    return value if isinstance(value, str) and value else None

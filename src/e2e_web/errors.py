"""Stable exceptions for third-party test runners and host SDKs."""

from __future__ import annotations

from typing import Any, Literal

ErrorCategory = Literal["test", "configuration", "infrastructure", "internal", "interrupted"]

_CONFIGURATION_CODES = frozenset({
    "INVALID_ARGUMENT",
    "INVALID_CONFIG",
    "INVALID_LOCATOR",
    "POLICY_DENIED",
    "APP_URL_REQUIRED",
    "UNSUPPORTED_CAPABILITY",
    "COLLECTION_ERROR",
})
_INFRASTRUCTURE_CODES = frozenset({
    "BROWSER_CONNECTION_FAILED",
    "ENGINE_FAILURE",
    "MODEL_PROVIDER_FAILED",
    "APP_UNREACHABLE",
    "SESSION_INVALID",
    "SESSION_EXPIRED",
    "SESSION_MISMATCH",
})
_INTERRUPTED_CODES = frozenset({"CANCELLED"})
_RETRYABLE_CODES = frozenset({
    "NODE_STALE",
    "FRAME_NOT_FOUND",
    "OPERATION_TIMEOUT",
    "MODEL_PROVIDER_FAILED",
    "BROWSER_CONNECTION_FAILED",
    "APP_UNREACHABLE",
})


def default_error_category(code: str) -> ErrorCategory:
    """Return the upstream taxonomy category for an SDK error code."""
    if code in _CONFIGURATION_CODES:
        return "configuration"
    if code in _INFRASTRUCTURE_CODES:
        return "infrastructure"
    if code in _INTERRUPTED_CODES:
        return "interrupted"
    return "test"


class E2EError(Exception):
    """SDK failure with a machine-readable code, taxonomy metadata, and optional safe details."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Any = None,
        category: ErrorCategory | None = None,
        retryable: bool | None = None,
    ):
        self.code = code
        self.details = details
        self.category: ErrorCategory = category or default_error_category(code)
        self.retryable: bool = (code in _RETRYABLE_CODES) if retryable is None else bool(retryable)
        super().__init__(f"{code}: {message}")


class AssertionFailed(E2EError, AssertionError):
    """Natural-language or deterministic verification did not pass."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Any = None,
        category: ErrorCategory | None = None,
        retryable: bool | None = None,
        screenshot: str | None = None,
    ):
        self.screenshot = screenshot
        super().__init__(code, message, details=details, category=category, retryable=retryable)


class StepTimeout(E2EError, TimeoutError):
    """The session or step deadline elapsed."""


class ReplayStale(E2EError):
    """An existing recording cannot be trusted in this context."""

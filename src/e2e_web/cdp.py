"""Validate, register selectors on, and recover dedicated Chromium CDP contexts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
import inspect
import time
from typing import Any

from ._playwright import _bounded_playwright
from .errors import E2EError, StepTimeout
from .types import BrowserLease

_SEMANTIC_TRACKING_EXPR = "() => Symbol.for('e2e.web.semantic.v1') in globalThis"


def default_context(browser: Any) -> tuple[Any, str]:
    """Verify the remote browser exposes a single dedicated default context."""
    connection = browser.new_browser_cdp_session()
    try:
        ids = connection.send("Target.getBrowserContexts")
    finally:
        with suppress(Exception):
            connection.detach()
    identity = ids.get("defaultBrowserContextId")
    contexts = browser.contexts
    if not isinstance(identity, str) or not identity or ids.get("browserContextIds") or len(contexts) != 1:
        raise E2EError(
            "BROWSER_CONNECTION_FAILED",
            "CDP recovery requires a dedicated, identifiable default context",
        )
    return contexts[0], identity


def target_identity(page: Any) -> tuple[str | None, str | None]:
    """Read protocol-level (browserContextId, targetId) independent of URL or tab order."""
    connection = page.context.new_cdp_session(page)
    try:
        target = connection.send("Target.getTargetInfo")["targetInfo"]
        return target.get("browserContextId"), target.get("targetId")
    finally:
        with suppress(Exception):
            connection.detach()


def register_selector_engine(context: Any, name: str, script: str, *, timeout: float = 30) -> None:
    """Register a main-world selector on an already-existing CDP context."""
    channel = getattr(getattr(context, "_impl_obj", None), "_channel", None)
    sync = getattr(context, "_sync", None)
    register = getattr(channel, "registerSelectorEngine", None)
    send = getattr(channel, "send", None)
    engine = {"name": name, "source": script, "contentScript": False}
    if not callable(sync) or not (callable(register) or callable(send)):
        raise E2EError("UNSUPPORTED_CAPABILITY", "Playwright cannot register selectors on this CDP context")
    try:
        if callable(register):
            sync(register(selectorEngine=engine, timeout=timeout * 1000))
        elif "timeout_calculator" in inspect.signature(send).parameters:
            sync(send("registerSelectorEngine", lambda: timeout * 1000, {"selectorEngine": engine}))
        else:
            sync(send("registerSelectorEngine", {"selectorEngine": engine}))
    except Exception as exc:
        if f'"{name}" selector engine has been already registered' in str(exc):
            return
        if isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__ or "Timeout" in str(exc):
            raise StepTimeout(
                "STEP_TIMEOUT",
                f"timed out registering {name!r} selector engine on persistent CDP context",
            ) from None
        raise E2EError(
            "UNSUPPORTED_CAPABILITY",
            f"could not register {name!r} selector engine on persistent CDP context",
        ) from None


def verify_shadow_tracking(page: Any, *, timeout: float = 5.0) -> None:
    """Ensure every attached frame on a recovered page retained the closed-shadow hook."""
    end = time.monotonic() + timeout
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise E2EError("BROWSER_CONNECTION_FAILED", "CDP shadow tracking verification timed out")
        try:
            present = _bounded_playwright(frame, "evaluate", _SEMANTIC_TRACKING_EXPR, None, end=end)
        except Exception:
            if frame.is_detached():
                continue
            raise E2EError(
                "BROWSER_CONNECTION_FAILED",
                "CDP recovery failed: could not verify closed shadow root tracking on recovered frame",
            ) from None
        if not present:
            raise E2EError(
                "BROWSER_CONNECTION_FAILED",
                "CDP recovery failed: closed shadow root tracking is unavailable after a document "
                "changed while disconnected; locators and secure-field masks need it",
            )


def normalize_cdp_target(
    resolved: Any,
    default_headers: Mapping[str, str] | None = None,
    *,
    error_code: str = "INVALID_ARGUMENT",
    error_message: str = "provider lease requires a CDP endpoint",
) -> tuple[str, dict[str, str], BrowserLease | None]:
    """Normalize a string, (endpoint, headers) pair, or BrowserLease into (endpoint, headers, lease)."""
    headers = dict(default_headers or {})
    lease: BrowserLease | None = None
    if isinstance(resolved, BrowserLease):
        lease = resolved
        endpoint = resolved.endpoint
        headers.update(resolved.headers)
    elif isinstance(resolved, tuple) and len(resolved) == 2 and isinstance(resolved[1], Mapping):
        endpoint, overrides = resolved
        headers.update(overrides)
    else:
        endpoint = resolved
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise E2EError(error_code, error_message)
    return endpoint, headers, lease


def resolve_reconnect_target(
    reconnect_endpoint: str | Callable[[float], Any],
    default_headers: Mapping[str, str] | None,
    deadline: Any,
) -> tuple[str, dict[str, str]]:
    """Resolve a static or callable reconnect endpoint within the remaining deadline."""
    raw = reconnect_endpoint
    if callable(raw):
        remaining = deadline.remaining()
        try:
            raw = raw(remaining)
        except Exception:
            raise E2EError("BROWSER_CONNECTION_FAILED", "CDP reconnect endpoint resolver failed") from None
    endpoint, headers, _ = normalize_cdp_target(
        raw,
        default_headers,
        error_code="BROWSER_CONNECTION_FAILED",
        error_message="CDP reconnect endpoint is empty",
    )
    return endpoint, headers


def restore_cdp_binding(
    *,
    connect_cdp: Callable[..., Any],
    selector_engines: Mapping[str, str],
    reconnect_endpoint: str | Callable[[float], Any],
    default_headers: Mapping[str, str] | None,
    deadline: Any,
    recorded_context: str,
    recorded_target: tuple[str | None, str | None],
) -> tuple[Any, dict[tuple[str | None, str | None], Any]]:
    """Reconnect to a persistent CDP context and prove context, page, and shadow identity."""
    endpoint, headers = resolve_reconnect_target(reconnect_endpoint, default_headers, deadline)
    candidate = connect_cdp(endpoint, deadline.remaining(), headers=headers)
    try:
        context, identity = default_context(candidate)
        if identity != recorded_context:
            raise E2EError("BROWSER_CONNECTION_FAILED", "CDP reconnect returned a different browser context")
        for name, source in selector_engines.items():
            register_selector_engine(context, name, source, timeout=deadline.remaining())
        pages: dict[tuple[str | None, str | None], Any] = {}
        for page in context.pages:
            deadline.remaining()
            target = target_identity(page)
            if target[0] == identity and target[1]:
                pages[target] = page
        if recorded_target not in pages:
            raise E2EError("BROWSER_CONNECTION_FAILED", "original browser page is unavailable after CDP reconnect")
        verify_shadow_tracking(pages[recorded_target], timeout=deadline.remaining())
        return candidate, pages
    except BaseException as exc:
        with suppress(Exception):
            candidate.close()
        if isinstance(exc, Exception) and not isinstance(exc, E2EError):
            raise E2EError("BROWSER_CONNECTION_FAILED", "could not verify the recovered CDP binding") from None
        raise

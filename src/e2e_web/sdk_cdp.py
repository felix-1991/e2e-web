"""CDP connection, local launch, provider lease acquisition, and session hook wiring for Web."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack
from typing import Any

from .browser import BrowserEngine
from .cdp import default_context, normalize_cdp_target, register_selector_engine
from .errors import E2EError
from .sdk_connection import make_reconnect_handler, make_replace_context_handler
from .semantics import SELECTOR_ENGINES
from .types import BrowserLease


def connect_over_cdp(
    host: Any,
    endpoint: str,
    *,
    timeout: float | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Connect Playwright Chromium to a remote CDP endpoint with headers and timeout."""
    try:
        effective_headers = host._cdp_headers if headers is None else headers
        options: dict[str, Any] = {"headers": dict(effective_headers)} if effective_headers else {}
        if timeout is not None:
            options["timeout"] = timeout * 1000
        return host._playwright.chromium.connect_over_cdp(endpoint, **options)
    except Exception:
        raise E2EError("BROWSER_CONNECTION_FAILED", "Chromium CDP connection failed") from None


def connect_initial_cdp(host: Any, target: str | Callable[[float], Any]) -> Any:
    """Resolve an initial CDP endpoint string or callable and connect."""
    resolved = target
    if callable(target):
        budget = host._connect_timeout if host._connect_timeout is not None else 30.0
        try:
            resolved = target(budget)
        except Exception:
            raise E2EError("BROWSER_CONNECTION_FAILED", "CDP endpoint resolver failed") from None
    endpoint, headers, lease = normalize_cdp_target(
        resolved,
        host._cdp_headers,
        error_code="BROWSER_CONNECTION_FAILED",
        error_message="CDP endpoint is empty",
    )
    host._host_lease = lease
    host._host_lease_headers = headers
    return host._connect_cdp(endpoint, timeout=host._connect_timeout, headers=headers)


def acquire_provider_lease(host: Any, resources: ExitStack) -> tuple[Any, BrowserLease | None, dict[str, str]]:
    """Enter the configured browser provider context manager and connect over CDP."""
    raw_lease = resources.enter_context(host._provider())
    endpoint, headers, lease = normalize_cdp_target(
        raw_lease,
        host._cdp_headers,
        error_code="INVALID_ARGUMENT",
        error_message="provider lease requires a CDP endpoint",
    )
    browser = host._connect_cdp(endpoint, timeout=host._connect_timeout, headers=headers)
    return browser, lease, headers


def launch_local_browser(host: Any, driver: Any) -> Any:
    """Launch a local Playwright browser with a clear sandbox diagnostic on Linux."""
    options = host._options["launch_options"]
    try:
        return driver.launch(**options)
    except Exception as exc:
        if (
            host._options["browser_type"] == "chromium"
            and options.get("chromium_sandbox")
            and "Chromium sandboxing failed!" in str(exc)
        ):
            raise E2EError(
                "BROWSER_CONNECTION_FAILED",
                "Chromium failed to launch because its sandbox cannot start on this host; "
                "pass chromium_sandbox=False to launch without the sandbox",
            ) from None
        raise


def open_persistent_context(host: Any, browser: Any, *, track_host_reuse: bool) -> tuple[Any, str, list[Any]]:
    """Bind the dedicated default context of a persistent remote CDP browser."""
    context, context_id = default_context(browser)
    if track_host_reuse and context_id in host._used_cdp_contexts:
        raise E2EError("INVALID_ARGUMENT", "persistent CDP context was already used by a previous session")
    initial_pages = context.pages
    if len(initial_pages) > 1 or any(page.url != "about:blank" for page in initial_pages):
        raise E2EError("INVALID_ARGUMENT", "persistent CDP requires a fresh dedicated default context")
    for selector_name, source in SELECTOR_ENGINES.items():
        register_selector_engine(context, selector_name, source)
    return context, context_id, initial_pages


def effective_reconnect_endpoint(host: Any, session_lease: BrowserLease | None) -> Any:
    """Resolve the reconnect endpoint from lease override, host option, or persistent lease."""
    if session_lease is not None and session_lease.reconnect_endpoint is not None:
        return session_lease.reconnect_endpoint
    if host._reconnect_endpoint is not None:
        return host._reconnect_endpoint
    if session_lease is not None and session_lease.persistent:
        return session_lease.endpoint
    return None


def attach_session_hooks(
    host: Any,
    session: Any,
    *,
    cfg: dict[str, Any],
    acquired: dict[str, Any],
    state_box: dict[str, Any],
    engine: BrowserEngine,
) -> None:
    """Wire context replacement, credential redaction, and persistent CDP reconnect hooks."""
    protected = cfg["protected"]
    granted = cfg["granted"]
    persistent = acquired["persistent"]
    if not persistent:
        session._replace_context = make_replace_context_handler(
            state_box=state_box,
            ctx_opts=acquired["ctx_opts"],
            engine=engine,
            protected=protected,
            granted=granted,
        )
    if protected is not None:
        for token in protected.redactions:
            session._ledger.register_redaction(token)
    reconnect_target = effective_reconnect_endpoint(host, acquired["session_lease"])
    if persistent and reconnect_target is not None:
        session._reconnect = make_reconnect_handler(
            host,
            session=session,
            state_box=state_box,
            engine=engine,
            context_id=acquired["context_id"],
            initial_target=acquired["target"],
            protected=protected,
            granted=granted,
            scoped_provider=cfg["scoped_provider"],
            reconnect_endpoint=reconnect_target,
            reconnect_headers=acquired["session_headers"],
        )
        session._cdp_connected = lambda: state_box["browser"].is_connected()

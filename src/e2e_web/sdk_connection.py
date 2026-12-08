"""Session context acquisition, persistent CDP reconnect, and context replacement helpers for Web."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack, suppress
from typing import Any

from .browser import BrowserEngine
from .cdp import target_identity
from .errors import E2EError
from .protected_app import ProtectedApp
from .tabs import Tabs
from .types import BrowserLease


def cleanup_failed_session_init(state: dict[str, Any], lease_stack: ExitStack) -> None:
    """Release any partially allocated context, page, route, or lease on session init failure."""
    if state["unroute"] is not None:
        with suppress(Exception):
            state["unroute"]()
    with suppress(Exception):
        if not state["persistent"] and state["context"] is not None:
            state["context"].close()
        elif state["page"] is not None:
            state["page"].close()
    with suppress(Exception):
        lease_stack.close()


def _resolve_session_browser(
    host: Any,
    cfg: dict[str, Any],
    lease_stack: ExitStack,
) -> tuple[Any, BrowserLease | None, dict[str, str], bool]:
    browser = host._browser
    session_lease: BrowserLease | None = host._host_lease
    session_headers = dict(host._host_lease_headers)
    persistent = cfg["host_persistent"]
    if cfg["scoped_provider"]:
        browser, session_lease, session_headers = host._acquire_provider(lease_stack)
        lease_stack.callback(lambda: browser.close())
        persistent = persistent or (
            session_lease is not None
            and (session_lease.persistent or session_lease.reconnect_endpoint is not None)
        )
        if persistent:
            host._validate_persistent_constraints(
                scoped_provider=True,
                has_active_sessions=bool(host._sessions),
                **cfg["raw_inputs"],
            )
    return browser, session_lease, session_headers, persistent


def _open_context_and_page(
    host: Any,
    browser: Any,
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    persistent: bool,
) -> tuple[Any, Any, dict[str, Any], str]:
    ctx_opts: dict[str, Any] = {}
    context_id = ""
    initial_pages: list[Any] = []
    if persistent:
        context, context_id, initial_pages = host._open_persistent_context(
            browser, track_host_reuse=not cfg["scoped_provider"]
        )
    else:
        ctx_opts = host._build_context_options(
            context_options=cfg["raw_inputs"]["context_options"],
            protected=cfg["protected"],
            user_agent=cfg["user_agent"],
            locale=cfg["locale"],
            timezone_id=cfg["timezone_id"],
            media=cfg["media"],
            storage_state=cfg["normalized_state"],
            viewport=cfg["viewport"],
            browser_type=host._options["browser_type"],
        )
        context = browser.new_context(**ctx_opts)
    state["context"] = context
    for source in cfg["session_scripts"]:
        context.add_init_script(script=source)
    if cfg["protected"] is not None:
        state["unroute"] = cfg["protected"].install(context)
    if cfg["granted"]:
        context.grant_permissions(list(cfg["granted"]))
    if persistent and initial_pages:
        page = initial_pages[0]
        page.goto("about:blank")
    else:
        page = context.new_page()
    state["page"] = page
    if cfg["media"]:
        page.emulate_media(**cfg["media"])
    if persistent and isinstance(cfg["viewport"], dict):
        page.set_viewport_size(cfg["viewport"])
    return context, page, ctx_opts, context_id


def acquire_session_context(
    host: Any,
    cfg: dict[str, Any],
    lease_stack: ExitStack,
    state: dict[str, Any],
) -> dict[str, Any]:
    """Acquire a browser context and initial page for one isolated or persistent CDP session."""
    browser, session_lease, session_headers, persistent = _resolve_session_browser(host, cfg, lease_stack)
    state["persistent"] = persistent
    context, page, ctx_opts, context_id = _open_context_and_page(host, browser, cfg, state, persistent=persistent)
    target: tuple[str | None, str | None] | None = None
    if persistent:
        target = target_identity(page)
        if target[0] != context_id or not target[1]:
            raise E2EError("BROWSER_CONNECTION_FAILED", "persistent CDP page identity is unavailable")
        if not cfg["scoped_provider"]:
            host._used_cdp_contexts.add(context_id)
    return {
        "browser": browser,
        "context": context,
        "page": page,
        "ctx_opts": ctx_opts,
        "context_id": context_id,
        "target": target,
        "persistent": persistent,
        "session_lease": session_lease,
        "session_headers": session_headers,
    }


def make_reconnect_handler(
    host: Any,
    *,
    session: Any,
    state_box: dict[str, Any],
    engine: BrowserEngine,
    context_id: str,
    initial_target: tuple[str | None, str | None] | None,
    protected: ProtectedApp | None,
    granted: tuple[str, ...],
    scoped_provider: bool,
    reconnect_endpoint: str | Callable[[float], Any],
    reconnect_headers: Mapping[str, str],
) -> Callable[[Any], None]:
    """Create the CDP reconnection callback for a persistent session."""
    def reconnect(deadline: Any) -> None:
        if state_box["browser"].is_connected():
            raise E2EError("INVALID_ARGUMENT", "browser is still connected")
        if session._popups:
            raise E2EError("CONCURRENT_OPERATION", "close independent popup sessions before reconnecting")
        active_target = engine._tabs.identities.get(engine._tabs.active) or initial_target
        candidate, pages = host._restore_cdp(
            deadline,
            context_id,
            active_target,
            reconnect_endpoint=reconnect_endpoint,
            default_headers=reconnect_headers,
        )
        try:
            initial = pages.get(initial_target) or pages[active_target]
            tabs = engine._tabs.reattach(initial, pages, deadline)
            for source in engine._init_scripts:
                initial.context.add_init_script(script=source)
            if protected is not None:
                state_box["unroute"] = protected.install(initial.context)
            if granted:
                initial.context.grant_permissions(list(granted))
            deadline.remaining()
            engine.rebind(tabs)
        except BaseException as exc:
            with suppress(Exception):
                candidate.close()
            if isinstance(exc, Exception) and not isinstance(exc, E2EError):
                raise E2EError("BROWSER_CONNECTION_FAILED", "could not restore the recovered CDP binding") from None
            raise
        state_box["browser"] = candidate
        state_box["context"] = initial.context
        if not scoped_provider:
            host._browser = candidate

    return reconnect


def make_replace_context_handler(
    *,
    state_box: dict[str, Any],
    ctx_opts: dict[str, Any],
    engine: BrowserEngine,
    protected: ProtectedApp | None,
    granted: tuple[str, ...],
) -> Callable[[dict[str, Any] | None, Any], None]:
    """Create the context-replacement callback used by ``reset`` and ``restore_state``."""
    def replace_context(state: dict[str, Any] | None, deadline: Any) -> None:
        previous = state_box["context"]
        previous_unroute = state_box["unroute"]
        replacement_options = {key: value for key, value in ctx_opts.items() if key != "storage_state"}
        if state is not None:
            replacement_options["storage_state"] = state
        replacement = state_box["browser"].new_context(**replacement_options)
        try:
            for source in engine._init_scripts:
                replacement.add_init_script(script=source)
            new_unroute = protected.install(replacement) if protected is not None else None
            if granted:
                replacement.grant_permissions(list(granted))
            initial = replacement.new_page()
            deadline.remaining()
            engine.rebind(Tabs(initial, own_initial=True))
        except BaseException:
            with suppress(Exception):
                replacement.close()
            raise
        state_box["context"] = replacement
        state_box["unroute"] = new_unroute
        if previous_unroute is not None:
            previous_unroute()
        previous.close()

    return replace_context


def build_session_engine(
    host: Any,
    *,
    cfg: dict[str, Any],
    acquired: dict[str, Any],
    observation: Any,
    upload_roots: Any,
) -> BrowserEngine:
    """Create a masked BrowserEngine bound to the newly acquired session page."""
    from pathlib import Path

    persistent = acquired["persistent"]
    engine = BrowserEngine(
        acquired["page"],
        base_url=cfg["base_url"],
        observation=observation,
        upload_roots=(tuple(Path(p) for p in upload_roots) if upload_roots is not None else None),
        own_initial=True,
        test_id_attribute=host._test_id_attribute,
        identify_tab=target_identity if persistent else None,
        initial_identity=acquired["target"] if persistent else None,
        media=cfg["media"],
        protected_app=cfg["protected"],
        init_scripts=cfg["session_scripts"],
        browser_type=host._options["browser_type"],
    )
    engine.masked_vision = True
    if persistent and isinstance(cfg["viewport"], dict):
        engine._requested_viewport = dict(cfg["viewport"])
    return engine


def make_release_context_handler(
    host: Any,
    *,
    state_box: dict[str, Any],
    persistent: bool,
    engine: BrowserEngine,
    lease_stack: ExitStack,
    session_ref: list[Any],
) -> Callable[[], None]:
    """Create the session cleanup callback releasing routes, contexts, tabs, and leases."""
    def release_context() -> None:
        try:
            if state_box["unroute"] is not None:
                with suppress(Exception):
                    state_box["unroute"]()
            if not persistent:
                state_box["context"].close()
            elif state_box["browser"].is_connected():
                engine._tabs.close_owned_pages()
        finally:
            try:
                lease_stack.close()
            finally:
                if session_ref:
                    host._sessions.remove(session_ref[0])

    return release_context

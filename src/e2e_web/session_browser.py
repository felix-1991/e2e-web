"""Deterministic browser-driving methods mixed into WebSession."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import re
import time
from typing import Any

from ._utils import positive
from .browser import read_page_title
from .errors import E2EError
from .evaluation import UNSET
from .routes import RoutePattern, WebResponse, WebRoute
from .session_media import SessionMediaMixin
from .session_state import SessionState, merge_state_secrets
from .storage_state import unwrap_storage_state
from .tabs import BrowserTab
from .types import Secret


def _require_nonempty_selector(api: str, selector: Any) -> str:
    if not isinstance(selector, str) or not selector.strip():
        raise E2EError("INVALID_ARGUMENT", f"{api} requires a non-empty selector")
    return selector


def _media_label(color_scheme: str | None, reduced_motion: str | None) -> str:
    parts = [f"{k}: {v}" for k, v in (("color_scheme", color_scheme), ("reduced_motion", reduced_motion)) if v is not None]
    return f"emulate media ({', '.join(parts)})" if parts else "emulate media"


def _init_script_label(script: Any) -> str:
    if isinstance(script, Mapping) and "path" in script:
        return f"add init script ({Path(str(script['path'])).name})"
    if isinstance(script, Path):
        return f"add init script ({script.name})"
    return "add init script (source)"


class SessionBrowserMixin(SessionMediaMixin):
    """Browser navigation, network, storage, tab, popup, download, and video APIs for ``WebSession``."""

    def url(self, *, timeout: float | None = None) -> str:
        """Return the active tab's current URL through the guarded browser boundary."""
        return self._deterministic("url", lambda engine, _: engine.page.url, timeout=timeout, retry=True)

    def title(self, *, timeout: float | None = None) -> str:
        """Return the active tab's current document title through the guarded browser boundary."""
        return self._deterministic(
            "title", lambda engine, left: read_page_title(engine.page, left), timeout=timeout, retry=True,
        )

    def locator(self, selector: str):
        """Create a validated Playwright Locator on the active page."""
        engine = self._require_browser("locator")
        engine.throw_pending_error()
        return engine.page.locator(_require_nonempty_selector("locator", selector))

    def frame_locator(self, selector: str):
        """Create a validated Playwright FrameLocator on the active page."""
        engine = self._require_browser("frame_locator")
        engine.throw_pending_error()
        return engine.page.frame_locator(_require_nonempty_selector("frame_locator", selector))

    def on_dialog(self, handler: Callable[[Any], Any] | str) -> Callable[[], None]:
        """Register a stackable native-dialog handler (LIFO); returns an idempotent unsubscribe."""
        return self._deterministic("on_dialog", lambda engine, _: engine.on_dialog(handler))

    def emulate_media(
        self,
        *,
        color_scheme: str | None = None,
        reduced_motion: str | None = None,
    ) -> dict[str, str]:
        """Emulate CSS media features across all open tabs and any tabs opened afterwards."""
        return self._deterministic(
            "emulate_media",
            lambda engine, _: engine.emulate_media(color_scheme=color_scheme, reduced_motion=reduced_motion),
            label=_media_label(color_scheme, reduced_motion),
        )

    def add_init_script(self, script: str | Path | Mapping[str, Any], arg: Any = UNSET) -> None:
        """Install a script for future documents in this session."""
        self._deterministic(
            "add_init_script",
            lambda engine, _: engine.add_init_script(script, arg),
            label=_init_script_label(script),
        )

    def route(self, pattern: RoutePattern, handler: Callable[[WebRoute], Any]) -> Callable[[], None]:
        """Register a network route and return an idempotent unroute callback."""
        return self._deterministic("route", lambda engine, _: engine.route(pattern, handler))

    def unroute(self, pattern: RoutePattern) -> None:
        """Remove session routes registered with the given pattern."""
        self._deterministic("unroute", lambda engine, _: engine.unroute(pattern))

    def unroute_all(self) -> None:
        """Remove routes registered via route()."""
        self._deterministic("unroute_all", lambda engine, _: engine.unroute_all())

    def wait_for_response(
        self,
        pattern: RoutePattern,
        *,
        timeout: float | None = None,
        trigger: Callable[[], Any] | None = None,
    ) -> WebResponse:
        """Wait for matching response headers, optionally running a trigger after listening starts."""
        engine = self._require_browser("wait_for_response")

        def body_budget():
            self._ensure_open()
            return self._deadline(self._operation_timeout(None, default=self.config.action_timeout)).remaining()

        def wait(left):
            return engine.wait_for_response(pattern, timeout=left, body_budget=body_budget, trigger=trigger)

        if trigger is not None:
            return self._with_browser_trigger("wait_for_response", timeout, lambda _, left: wait(left))
        with self._step(
            "wait_for_response", f"Wait for response {pattern}", self._operation_timeout(timeout)
        ) as (_, deadline):
            return self._read_browser(deadline, wait)

    def evaluate(self, expression: str, arg: Any = UNSET, *, timeout: float | None = None) -> Any:
        """Evaluate trusted JS in the active page once without re-dispatching on CDP drop."""
        return self._ledger.redact(
            self._deterministic(
                "evaluate",
                lambda engine, left: engine.evaluate(expression, arg, timeout=left),
                timeout=timeout,
                retry=False,
            )
        )

    def read_style(
        self,
        target: dict[str, Any],
        properties: Sequence[str],
        *,
        timeout: float | None = None,
        strict: bool = False,
    ) -> dict[str, str]:
        """Read computed CSS styles of a located or observed element without actionability waits."""
        engine = self._require_browser("read_style")
        with self._step(
            "read_style", "Read computed styles", self._operation_timeout(timeout, default=self.config.action_timeout)
        ) as (_, deadline):
            return self._read_browser(
                deadline,
                lambda left: engine.read_style(target, properties, timeout=left, strict=strict),
            )

    def cookies(self) -> list[dict[str, Any]]:
        """Return cookies visible to the session's browser context."""
        return self._deterministic("cookies", lambda engine, _: engine.cookies(), retry=True)

    def set_cookies(self, cookies: Sequence[Mapping[str, Any]]) -> None:
        """Add validated HTTP(S) cookies to the context."""
        self._deterministic("set_cookies", lambda engine, _: engine.set_cookies(cookies))

    def clear_cookies(
        self,
        *,
        name: str | re.Pattern[str] | None = None,
        domain: str | re.Pattern[str] | None = None,
        path: str | re.Pattern[str] | None = None,
    ) -> None:
        """Clear matching cookies, or all cookies without a filter."""
        self._deterministic("clear_cookies", lambda engine, _: engine.clear_cookies(name=name, domain=domain, path=path))

    def capture_state(self, *, envelope: bool = False, timeout: float | None = None) -> dict[str, Any]:
        """Capture Playwright storage state including cookies, localStorage, and IndexedDB."""
        return self._deterministic(
            "capture_state", lambda engine, left: engine.capture_state(envelope=envelope, timeout=left),
            timeout=timeout, retry=True,
        )

    def save_state(self, *, expires_in: float | None = None, timeout: float | None = None) -> SessionState:
        """Capture an app-bound snapshot that can be exported with an encryption key."""
        ttl = None if expires_in is None else positive(expires_in, "session state expires_in")
        storage = self.capture_state(timeout=timeout)
        return SessionState._capture(
            self._identity["app"], storage, self._ledger.secrets.values(),
            None if ttl is None else time.time() + ttl,
        )

    def _reset_context(
        self, api: str, state: dict[str, Any] | None, timeout: float | None, *, secrets: tuple[Secret, ...] = (),
    ) -> None:
        self._require_browser(api)
        if self._replace_context is None:
            raise E2EError("UNSUPPORTED_CAPABILITY", f"{api} requires a replaceable browser context")
        if self._popups:
            raise E2EError("CONCURRENT_OPERATION", "close independent popup sessions before replacing the context")
        with self._step(api, api.replace("_", " "), self._operation_timeout(timeout)) as (_, deadline):
            self._replace_context(state, deadline)
            for secret in secrets:
                self._ledger.register(secret)
            self._observed_url = None
            self._after_reconnect()

    def restore_state(self, state: Mapping[str, Any] | SessionState, *, timeout: float | None = None) -> None:
        """Replace the context with storage from capture_state() or save_state()."""
        if isinstance(state, SessionState):
            storage, saved_secrets = state._restore(self._identity["app"])
            if saved_secrets:
                self._require_video_safe()
                merge_state_secrets(saved_secrets, self._ledger.secrets.values())
            self._reset_context("restore_state", storage, timeout, secrets=saved_secrets)
        else:
            self._reset_context("restore_state", unwrap_storage_state(state), timeout)

    def reset(self, *, timeout: float | None = None) -> None:
        """Replace the session's browser context with fresh storage and a blank tab."""
        self._reset_context("reset", None, timeout)

    def clear_state(self, *, timeout: float | None = None) -> None:
        """Clear persisted client state by recreating the browser context."""
        self._reset_context("clear_state", None, timeout)

    def restart(self, *, timeout: float | None = None) -> None:
        """Open a fresh tab and close the session's old tabs while retaining storage."""
        if self._popups:
            raise E2EError("CONCURRENT_OPERATION", "close independent popup sessions before restarting")
        self._deterministic("restart", lambda engine, _: engine.restart(), timeout=timeout)

    def tabs(self) -> dict[str, Any]:
        """Return the current tab summary."""
        return self._deterministic("tabs", lambda engine, _: engine._tabs.summary(), retry=True)

    def tab(self, number: int | None = None) -> BrowserTab:
        """Return a stable BrowserTab handle for ``number`` (or the active tab)."""
        engine = self._require_browser("tab")
        engine._tabs.refresh()
        tab_number = engine._tabs.active if number is None else number
        if tab_number not in engine._tabs.entries:
            raise E2EError("LOCATOR_NOT_FOUND", "tab is no longer open in this session")
        page = engine._tabs.entries[tab_number][0]
        cached = self._tab_handles.get(tab_number)
        lifetime = engine._tabs.lifetime
        if cached is not None and cached._lifetime is lifetime:
            return cached
        handle = BrowserTab(
            number=tab_number, page=page, tabs=engine._tabs,
            on_activate=self.switch_tab, on_close=self.close_tab,
            on_title=lambda _, timeout: self._tab_title(tab_number, lifetime, timeout),
            current_tabs=lambda: None if self._closed else engine._tabs,
        )
        self._tab_handles[tab_number] = handle
        return handle

    def _tab_title(self, number: int, lifetime: object, timeout: float | None) -> str:
        def read(engine, left):
            if engine._tabs.lifetime is not lifetime:
                raise E2EError("LOCATOR_NOT_FOUND", "tab is already closed")
            return read_page_title(engine._tabs._get(number), left)

        return self._deterministic(
            "tab.title", read, timeout=timeout, retry=True,
        )

    def tab_handles(self) -> list[BrowserTab]:
        """Return stable BrowserTab handles for all currently open session tabs."""
        engine = self._require_browser("tab_handles")
        engine._tabs.refresh()
        return [self.tab(number) for number in list(engine._tabs.entries)]

    def new_tab(self) -> int:
        """Open and activate a blank tab."""
        return self._deterministic("new_tab", lambda engine, _: engine.new_tab())

    def switch_tab(self, tab: int) -> dict[str, Any]:
        """Activate an existing session tab."""
        return self._tab_action("switch_tab", tab)

    def close_tab(self, tab: int) -> dict[str, Any]:
        """Close a session-owned tab and select the surviving tab."""
        return self._tab_action("close_tab", tab)

    def _tab_action(self, op: str, tab: int) -> dict[str, Any]:
        return self._deterministic(op, lambda engine, left: engine.perform({"op": op, "tab": tab}, timeout=left))

    def wait_for_popup(self, trigger: Callable[[], Any], *, timeout: float | None = None) -> int:
        """Wait for the app to open a tab, activate it, and return its tab number."""
        return self._with_browser_trigger(
            "wait_for_popup", timeout, lambda engine, left: engine.wait_for_popup(trigger, timeout=left),
        )

    def set_viewport(self, width: int, height: int, *, timeout: float | None = None) -> dict[str, int]:
        """Set the viewport on the active tab and remember it for tab switches."""
        if any(type(side) is not int or not 200 <= side <= 4096 for side in (width, height)):
            raise E2EError("INVALID_ARGUMENT", "viewport width and height must be integers from 200 to 4096")
        return self._deterministic(
            "set_viewport",
            lambda engine, left: engine.perform({"op": "resize_viewport", "width": width, "height": height}, timeout=left),
            timeout=timeout,
        )

    def goto(self, url: str, *, wait_until: str = "load", timeout: float | None = None) -> dict[str, Any]:
        """Navigate to a URL through the session's navigation policy."""
        return self._deterministic(
            "goto",
            lambda engine, left: engine.navigate(url, wait_until=wait_until, timeout=left),
            timeout=timeout,
        )

    def reload(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self._navigate("reload", {"op": "reload"}, timeout)

    def back(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self._navigate("back", {"op": "back"}, timeout)

    def forward(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self._navigate("forward", {"op": "forward"}, timeout)

    def _navigate(self, api: str, action: dict[str, Any], timeout: float | None) -> dict[str, Any]:
        return self._deterministic(api, lambda engine, left: engine.perform(action, timeout=left), timeout=timeout)

    def wait_for_url(
        self,
        pattern: str | re.Pattern[str],
        *,
        timeout: float | None = None,
        ignore_case: bool | None = None,
    ) -> str:
        """Wait for the active page URL to match a normalized URL or regex and confirm recordings."""
        url = self._deterministic(
            "wait_for_url",
            lambda engine, left: engine.wait_for_url(pattern, timeout=left, ignore_case=ignore_case),
            timeout=timeout,
            retry=True,
        )
        self._confirm()
        return url

    def fill_secret(self, target: dict[str, Any], secret: Secret, *, timeout: float | None = None) -> None:
        """Fill a named secret into an eligible control and register it for redaction."""
        self._require_browser("fill_secret")
        if self._lock.locked():
            raise E2EError("CONCURRENT_OPERATION", "finish the current operation before filling a secret")
        if not isinstance(secret, Secret):
            raise E2EError("INVALID_ARGUMENT", "fill_secret requires a Secret")
        self._require_video_safe()
        self._ledger.register(secret)
        self._deterministic("fill_secret", lambda engine, left: engine.fill_secret(target, secret, timeout=left), timeout=timeout)

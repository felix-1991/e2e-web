"""Navigation, tabs, popups, routes, evaluation, cookies, media, and style-reading mixin for BrowserEngine."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from ._playwright import _bounded_playwright
from ._utils import canonical, positive
from .browser_controls import validate_computed_style_properties
from .browser_elements import _DETACHED
from .browser_network import (
    clear_context_cookies,
    read_cookies,
    register_route,
    set_context_cookies,
    unregister_all_routes,
    unregister_route,
    validate_media,
    wait_for_matching_response,
)
from .errors import E2EError, StepTimeout
from .evaluation import UNSET, compile_evaluation, decode_evaluation, validate_eval_argument
from .protected_app import read_init_script
from .routes import RoutePattern, WebResponse, WebRoute
from .storage_state import capture_context_state
from .tabs import Tabs
from .url_policy import navigation_url, url_matches, validate_url_expectation
from . import semantics

_ENV_SENTINEL = object()


def _safe_remove_listener(target: Any, event: str, listener: Any) -> None:
    try:
        target.remove_listener(event, listener)
    except Exception:
        pass


def _bounded_evaluate_handle(page: Any, expression: str, arg: Any, *, end: float) -> Any:
    """Evaluate via JSHandle so Playwright bypasses its in-page serializer on string reports."""
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise StepTimeout("STEP_TIMEOUT", "evaluate timed out")

    async def run():
        handle = await page._impl_obj.evaluate_handle(expression, arg)
        try:
            return await handle.json_value()
        finally:
            try:
                await handle.dispose()
            except Exception:
                pass

    try:
        return page._sync(asyncio.wait_for(run(), timeout=remaining))
    except TimeoutError:
        raise StepTimeout("STEP_TIMEOUT", "evaluate timed out") from None


def _is_opening_tab_request(request: Any) -> bool:
    try:
        if not request.is_navigation_request():
            return False
        _ = request.frame
        return False
    except Exception:
        return True


def _find_pending_popup_url(context: Any, tabs: Tabs, loading_urls: dict[Any, str]) -> str | None:
    pending = next(iter(loading_urls.values()), None)
    if pending is not None:
        return pending
    for candidate in context.pages:
        if candidate.url == "" and (url := tabs.pending_url_for(candidate)):
            return url
    return None


class BrowserStateMixin:
    """Navigation, tab/popup, network, cookie, media, and evaluation methods for ``BrowserEngine``."""

    def emulate_media(self, *, color_scheme: str | None = None, reduced_motion: str | None = None) -> dict[str, str]:
        """Emulate CSS media features on all open session tabs and any tabs opened afterwards."""
        updates = validate_media(color_scheme=color_scheme, reduced_motion=reduced_motion)
        if not updates:
            return dict(self._media)
        self._media.update(updates)
        self._tabs.refresh()
        seen: set[int] = set()
        pages = [page for page, _ in self._tabs.entries.values()]
        if self._tabs.own_initial:
            for candidate in getattr(self.page.context, "pages", ()):
                if candidate not in self._tabs.excluded:
                    pages.append(candidate)
        for page in pages:
            if id(page) in seen or page.is_closed():
                continue
            seen.add(id(page))
            try:
                page.emulate_media(**self._media)
            except PlaywrightError:
                if not page.is_closed():
                    raise
        return dict(self._media)

    def add_init_script(self, script: str | Path, arg: Any = UNSET) -> None:
        """Add an init script to the current context for every future document."""
        source = read_init_script(script)
        if arg is not UNSET:
            if not isinstance(script, str) or not source.strip():
                raise E2EError("INVALID_ARGUMENT", "an init script argument requires a JavaScript function expression")
            argument = json.dumps(canonical(arg))
            source = f"({source}\n)(JSON.parse({argument}));"
        self.page.context.add_init_script(script=source)
        self._init_scripts.append(source)

    def navigate(self, url: str, *, wait_until: str, timeout: float) -> dict[str, Any]:
        if not isinstance(url, str) or not url:
            raise E2EError("INVALID_ARGUMENT", "goto requires a non-empty URL")
        if wait_until not in ("load", "domcontentloaded", "networkidle", "commit"):
            raise E2EError("INVALID_ARGUMENT", "wait_until must be load, domcontentloaded, networkidle, or commit")
        resolved = self.resolve_navigation(url)
        with self._navigating():
            response = self.page.goto(resolved, wait_until=wait_until, timeout=max(1, timeout * 1000))
        return {"url": self.page.url, "status": response.status if response else None}

    @property
    def app_site_url(self) -> str:
        """Return the configured app URL when http(s), else the active page URL."""
        if self._configured_base_url and urlsplit(self._configured_base_url).scheme in {"http", "https"}:
            return self._configured_base_url
        return self.page.url

    def wait_for_url(
        self,
        pattern: RoutePattern,
        *,
        timeout: float,
        ignore_case: bool | None = None,
    ) -> str:
        page = self.page
        validate_url_expectation(pattern)
        if ignore_case is not None and type(ignore_case) is not bool:
            raise E2EError("INVALID_ARGUMENT", "ignore_case must be a boolean")
        base = self.base_url if (self.base_url and urlsplit(self.base_url).scheme in {"http", "https"}) else page.url
        if isinstance(pattern, str):
            self.resolve_navigation(pattern)
        page.wait_for_url(
            lambda url: url_matches(url, pattern, base_url=base, ignore_case=ignore_case),
            wait_until="commit",
            timeout=max(1, timeout * 1000),
        )
        if isinstance(pattern, str):
            navigation_url(page.url)
        return page.url

    def _apply_viewport(self) -> None:
        if self._requested_viewport is not None and self.page.viewport_size != self._requested_viewport:
            self.page.set_viewport_size(self._requested_viewport)
        if self._video is not None:
            self._video.follow(self.page)

    def new_tab(self) -> int:
        self._creating_tab = True
        try:
            page = self.page.context.new_page()
            number = self._tabs.adopt(page)
            self._tabs.switch(number)
            self._apply_viewport()
            self._observation_id = self._visual = None
            return number
        finally:
            self._creating_tab = False

    def _watch_opening_requests(self, context: Any, listeners: ExitStack) -> dict[Any, str]:
        loading_urls: dict[Any, str] = {}

        def on_request(request: Any) -> None:
            if _is_opening_tab_request(request) and getattr(request, "url", ""):
                loading_urls[request] = request.url

        def on_done(request: Any) -> None:
            loading_urls.pop(request, None)

        def on_response(response: Any) -> None:
            loading_urls.pop(getattr(response, "request", None), None)

        if callable(getattr(context, "on", None)):
            context.on("request", on_request)
            context.on("response", on_response)
            context.on("requestfailed", on_done)
            listeners.callback(lambda: _safe_remove_listener(context, "request", on_request))
            listeners.callback(lambda: _safe_remove_listener(context, "response", on_response))
            listeners.callback(lambda: _safe_remove_listener(context, "requestfailed", on_done))
        return loading_urls

    def wait_for_popup(self, trigger: Callable[[], Any], *, timeout: float) -> int:
        if not callable(trigger):
            raise E2EError("INVALID_ARGUMENT", "popup trigger must be callable")
        tabs = self._tabs
        tabs.refresh()
        first_new_tab = tabs.next_id
        page = tabs.page
        context = page.context
        end = time.monotonic() + timeout
        with ExitStack() as listeners:
            loading_urls = self._watch_opening_requests(context, listeners)
            trigger_start = time.monotonic()
            trigger()
            trigger_ms = int((time.monotonic() - trigger_start) * 1000)
            while self._tabs is tabs:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                if (number := tabs.first_popup(first_new_tab)) is not None:
                    tabs.switch(number)
                    self._apply_viewport()
                    self._observation_id = self._visual = None
                    return number
                page._sync(asyncio.sleep(min(0.025, remaining)))
            pending_url = _find_pending_popup_url(context, tabs, loading_urls)
            wait_ms = int(timeout * 1000)
            if pending_url:
                raise StepTimeout("STEP_TIMEOUT", f"the tab the app opened did not load {pending_url} within {wait_ms}ms")
            raise StepTimeout("STEP_TIMEOUT", f"no tab opened within {wait_ms}ms; the trigger resolved after {trigger_ms}ms")

    def restart(self) -> None:
        if not self._tabs.own_initial:
            raise E2EError("UNSUPPORTED_CAPABILITY", "restart requires session-owned tabs")
        old = self._tabs
        number = self.new_tab()
        page = old.entries[number][0]
        identity = old.identities.get(number)
        replacement = Tabs(page, own_initial=True, identify=old.identify, initial_identity=identity)
        self.rebind(replacement)
        for previous, _ in old.entries.values():
            if previous is not page and not previous.is_closed():
                previous.close()

    def _configured_headers_for(self, url: str) -> dict[str, str] | None:
        return None if self._protected_app is None else self._protected_app.configured_headers_for(url)

    def _note_route_abort(self, request: Any) -> None:
        if not self._navigation_aborts:
            return
        try:
            if not request.is_navigation_request():
                return
            frame = request.frame
        except Exception:
            return
        if frame is not self.page.main_frame:
            return
        for watch in self._navigation_aborts:
            if watch["url"] is None:
                watch["url"] = request.url

    @contextmanager
    def _navigating(self):
        self._own_navigation += 1
        watch: dict[str, str | None] = {"url": None}
        self._navigation_aborts.append(watch)
        try:
            yield
        except (E2EError, PlaywrightTimeout):
            raise
        except Exception as exc:
            if watch["url"] is not None:
                raise E2EError(
                    "ACTION_FAILED",
                    f"navigation failed: a route aborted the request for {watch['url']}: {exc}",
                ) from None
            raise
        finally:
            self._navigation_aborts.remove(watch)
            self._own_navigation -= 1

    def route(self, pattern: RoutePattern, handler: Callable[[WebRoute], Any]) -> Callable[[], None]:
        """Register a validated session-scoped route with error latching."""
        return register_route(self, pattern, handler)

    def unroute(self, pattern: RoutePattern) -> None:
        unregister_route(self, pattern)

    def unroute_all(self) -> None:
        unregister_all_routes(self)

    def wait_for_response(
        self,
        pattern: RoutePattern,
        *,
        timeout: float,
        body_budget: Callable[[], float],
        trigger: Callable[[], Any] | None = None,
    ) -> WebResponse:
        return wait_for_matching_response(
            self, pattern, timeout=timeout, body_budget=body_budget, trigger=trigger,
        )

    def _page_script_failure(self, scope: Any, exc: Exception, operation: str, timeout: float) -> E2EError | None:
        if isinstance(exc, (E2EError, PlaywrightTimeout)) or _DETACHED.search(str(exc)):
            return None
        root = scope.locator(":root")
        end = time.monotonic() + min(timeout, 2.0)
        try:
            _bounded_playwright(root, "count", end=end)
        except Exception:
            return None
        try:
            root.evaluate("() => 0", timeout=self._remaining_ms(end))
            return None
        except (PlaywrightTimeout, StepTimeout):
            return None
        except Exception as probe:
            if _DETACHED.search(str(probe)):
                return None
        try:
            _bounded_playwright(root, "count", end=end)
        except Exception:
            return None
        return E2EError(
            "EVALUATE_FAILED",
            f"{operation} failed: the page deleted or replaced a JavaScript built-in that in-page code needs: {exc}",
        )

    def evaluate(self, expression: str, arg: Any = UNSET, *, timeout: float = 30.0) -> Any:
        from playwright.sync_api import Page

        has_argument = arg is not UNSET
        validate_eval_argument(arg)
        compiled = compile_evaluation(expression, has_argument=has_argument)
        budget = positive(timeout, "evaluate timeout")
        end = time.monotonic() + budget
        arg_value = arg if has_argument else None
        try:
            if isinstance(self.page, Page):
                report = _bounded_evaluate_handle(self.page, compiled, arg_value, end=end)
            else:
                report = self.page.evaluate(compiled, arg_value)
        except PlaywrightTimeout:
            raise StepTimeout("STEP_TIMEOUT", "evaluate timed out") from None
        except PlaywrightError as exc:
            if _DETACHED.search(str(exc)):
                raise self.translate(exc) from None
            script_error = self._page_script_failure(self.page, exc, "evaluate", max(0.2, end - time.monotonic()))
            if script_error is not None:
                raise script_error from None
            raise E2EError("EVALUATE_FAILED", str(exc)) from None
        return decode_evaluation(report)

    def read_style(
        self,
        descriptor: dict[str, Any],
        properties: Sequence[str],
        *,
        timeout: float = 5.0,
        strict: bool = False,
    ) -> dict[str, str]:
        """Read computed CSS styles from a located or observed element without actionability waits."""
        requested = validate_computed_style_properties(properties, strict=strict)
        end = time.monotonic() + timeout
        target = self.target(descriptor, timeout=timeout)
        try:
            if self.masked_vision and not isinstance(target, semantics.ElementTarget):
                token = uuid.uuid4().hex
                read = target.locator("e2e-read=" + json.dumps({"token": token, "properties": requested}))
                style = read.evaluate(semantics.READ_LOCATOR, token, timeout=self._remaining_ms(end))
            else:
                style = target.evaluate(
                    """(el, names) => {
                        const view = el.ownerDocument?.defaultView;
                        if (!el.isConnected || !view) return null;
                        const computed = view.getComputedStyle(el);
                        return Object.fromEntries(names.map(name => [name, computed.getPropertyValue(name)]));
                    }""",
                    requested,
                    timeout=self._remaining_ms(end),
                )
            if style is None:
                raise E2EError("NODE_STALE", "node is detached; observe again before reading")
            return style
        except E2EError:
            raise
        except PlaywrightTimeout:
            raise StepTimeout("STEP_TIMEOUT", "read_style timed out") from None
        except Exception as exc:
            raise self.translate(exc) from None
        finally:
            if isinstance(target, semantics.ElementTarget):
                target.handle.dispose()

    def cookies(self) -> list[dict[str, Any]]:
        return read_cookies(self.page.context)

    def set_cookies(self, cookies: Sequence[Mapping[str, Any]]) -> None:
        set_context_cookies(self.page.context, cookies, base_url=self.base_url, resolve_url=self.resolve_navigation)

    def clear_cookies(
        self,
        *,
        name: str | re.Pattern[str] | None = None,
        domain: str | re.Pattern[str] | None = None,
        path: str | re.Pattern[str] | None = None,
    ) -> None:
        clear_context_cookies(self.page.context, name=name, domain=domain, path=path)

    def capture_state(self, *, envelope: bool = False, timeout: float | None = None) -> dict[str, Any]:
        return capture_context_state(self.page.context, envelope=envelope, timeout=timeout)

    def environment_facts(self, *, timeout: float = 1.0) -> dict[str, str]:
        if self._environment is not _ENV_SENTINEL:
            return dict(self._environment)
        facts: dict[str, str] = {}
        try:
            browser = self.page.context.browser
            if browser is not None:
                facts["browser"] = f"{browser.browser_type.name} {browser.version}"
        except Exception:
            pass
        try:
            ua = _bounded_playwright(
                self.page, "evaluate", "() => navigator.userAgent", None, end=time.monotonic() + timeout,
            )
            if isinstance(ua, str) and ua:
                facts["user_agent"] = ua
        except Exception:
            pass
        self._environment = facts
        return dict(facts)

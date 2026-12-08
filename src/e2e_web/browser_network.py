"""Network route interception, response waiting, cookies, media, and browser permissions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
import math
import re
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from .errors import E2EError, StepTimeout
from .routes import (
    RoutePattern,
    WebResponse,
    WebRoute,
    make_body_reader,
    normalize_route_pattern,
    route_pattern_matches,
)

MEDIA_VALUES: dict[str, tuple[str, ...]] = {
    "color_scheme": ("light", "dark", "no-preference"),
    "reduced_motion": ("reduce", "no-preference"),
}

BROWSER_PERMISSIONS: dict[str, frozenset[str]] = {
    "chromium": frozenset({
        "accelerometer", "ambient-light-sensor", "background-sync", "camera", "clipboard-read", "clipboard-write",
        "geolocation", "gyroscope", "local-fonts", "local-network-access", "magnetometer", "microphone", "midi",
        "midi-sysex", "notifications", "payment-handler", "screen-wake-lock", "storage-access",
    }),
    "firefox": frozenset({
        "geolocation", "local-network-access", "notifications", "persistent-storage", "push", "screen-wake-lock",
    }),
    "webkit": frozenset({
        "camera", "clipboard-read", "geolocation", "microphone", "notifications", "screen-wake-lock",
    }),
}


def validate_media(*, color_scheme: str | None = None, reduced_motion: str | None = None) -> dict[str, str]:
    """Validate CSS media emulation options against Playwright's supported values."""
    media: dict[str, str] = {}
    for key, value in (("color_scheme", color_scheme), ("reduced_motion", reduced_motion)):
        if value is None:
            continue
        allowed = MEDIA_VALUES[key]
        if not isinstance(value, str) or value not in allowed:
            raise E2EError("INVALID_ARGUMENT", f"{key} must be one of {', '.join(allowed)}")
        media[key] = value
    return media


def validate_permissions(
    permissions: Sequence[str] | Mapping[str, str],
    browser_type: str,
) -> tuple[str, ...]:
    """Validate browser permission names (sequence or ``{name: 'grant'}`` mapping) for the browser engine."""
    if not permissions:
        return ()
    allowed = BROWSER_PERMISSIONS.get(browser_type, frozenset())
    if isinstance(permissions, Mapping):
        validated: list[str] = []
        for name, state in permissions.items():
            if not isinstance(name, str) or name not in allowed:
                raise E2EError("INVALID_ARGUMENT", f"unsupported permission {name!r} for {browser_type}")
            if state != "grant":
                raise E2EError(
                    "INVALID_ARGUMENT",
                    f"permission {name!r} is {state!r}, but web only grants; leave the permission out instead",
                )
            if name not in validated:
                validated.append(name)
        return tuple(validated)
    if isinstance(permissions, (str, bytes)) or not isinstance(permissions, Sequence):
        raise E2EError("INVALID_ARGUMENT", "permissions must be a sequence of permission names or a mapping")
    validated = []
    for name in permissions:
        if not isinstance(name, str) or name not in allowed:
            raise E2EError("INVALID_ARGUMENT", f"unsupported permission {name!r} for {browser_type}")
        if name not in validated:
            validated.append(name)
    return tuple(validated)


_SAME_SITE_VALUES = frozenset({"Strict", "Lax", "None"})


def _apply_cookie_attributes(cookie: Mapping[str, Any], item: dict[str, Any]) -> None:
    if cookie.get("expires") is not None:
        expires = cookie["expires"]
        if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires):
            raise E2EError("INVALID_ARGUMENT", "cookie expires must be a finite unix timestamp")
        item["expires"] = expires
    http_only = cookie.get("http_only", cookie.get("httpOnly"))
    if http_only is not None:
        if type(http_only) is not bool:
            raise E2EError("INVALID_ARGUMENT", "cookie http_only must be a boolean")
        item["httpOnly"] = http_only
    if cookie.get("secure") is not None:
        if type(cookie["secure"]) is not bool:
            raise E2EError("INVALID_ARGUMENT", "cookie secure must be a boolean")
        item["secure"] = cookie["secure"]
    same_site = cookie.get("same_site", cookie.get("sameSite"))
    if same_site is not None:
        if not isinstance(same_site, str) or same_site not in _SAME_SITE_VALUES:
            raise E2EError("INVALID_ARGUMENT", "cookie same_site must be 'Strict', 'Lax', or 'None'")
        item["sameSite"] = same_site


def prepare_cookie_entry(
    cookie: Mapping[str, Any],
    *,
    base_scheme: str,
    resolve_url: Callable[[str], str],
) -> dict[str, Any]:
    """Validate and normalize one cookie mapping for Playwright's ``add_cookies``."""
    if not isinstance(cookie, Mapping) or not isinstance(cookie.get("name"), str) or not isinstance(cookie.get("value"), str):
        raise E2EError("INVALID_ARGUMENT", "each cookie requires string name and value")
    has_url, has_domain = cookie.get("url") is not None, cookie.get("domain") is not None
    if has_url == has_domain:
        raise E2EError("INVALID_ARGUMENT", "each cookie must set either url or domain, not both")
    if has_url:
        if cookie.get("path") is not None:
            raise E2EError("INVALID_ARGUMENT", "cookie cannot combine url with path")
        resolved = resolve_url(str(cookie["url"]))
        if urlsplit(resolved).scheme not in {"http", "https"}:
            raise E2EError("POLICY_DENIED", f"cookie URL must be http(s): {resolved}")
        item: dict[str, Any] = {"name": cookie["name"], "value": cookie["value"], "url": resolved}
    else:
        domain = str(cookie["domain"])
        resolved = resolve_url(f"{base_scheme}://{domain.lstrip('.')}")
        if urlsplit(resolved).scheme not in {"http", "https"}:
            raise E2EError("POLICY_DENIED", f"cookie domain must resolve to http(s): {domain}")
        item = {"name": cookie["name"], "value": cookie["value"], "domain": domain, "path": str(cookie.get("path") or "/")}
    _apply_cookie_attributes(cookie, item)
    return item


def read_cookies(context: Any) -> list[dict[str, Any]]:
    """Return normalized cookie dictionaries from a Playwright BrowserContext."""
    result: list[dict[str, Any]] = []
    for cookie in context.cookies():
        item: dict[str, Any] = {
            "name": cookie["name"],
            "value": cookie["value"],
            "domain": cookie["domain"],
            "path": cookie["path"],
            "http_only": cookie.get("httpOnly", False),
            "secure": cookie.get("secure", False),
        }
        if cookie.get("expires", -1) >= 0:
            item["expires"] = int(cookie["expires"])
        if "sameSite" in cookie:
            item["same_site"] = cookie["sameSite"]
        result.append(item)
    return result


def set_context_cookies(
    context: Any,
    cookies: Sequence[Mapping[str, Any]],
    *,
    base_url: str | None,
    resolve_url: Callable[[str], str],
) -> None:
    """Validate and add cookies to a Playwright BrowserContext."""
    if isinstance(cookies, (str, bytes)) or not isinstance(cookies, Sequence):
        raise E2EError("INVALID_ARGUMENT", "cookies must be a sequence of cookie dicts")
    base_scheme = "https" if urlsplit(base_url or "").scheme == "https" else "http"
    prepared = [
        prepare_cookie_entry(cookie, base_scheme=base_scheme, resolve_url=resolve_url)
        for cookie in cookies
    ]
    if prepared:
        context.add_cookies(prepared)


def clear_context_cookies(
    context: Any,
    *,
    name: str | re.Pattern[str] | None = None,
    domain: str | re.Pattern[str] | None = None,
    path: str | re.Pattern[str] | None = None,
) -> None:
    """Validate cookie filter arguments and clear matching cookies."""
    kwargs: dict[str, Any] = {}
    for key, value in (("name", name), ("domain", domain), ("path", path)):
        if value is not None:
            if not isinstance(value, (str, re.Pattern)):
                raise E2EError("INVALID_ARGUMENT", f"clear_cookies {key} must be a str or compiled re.Pattern")
            kwargs[key] = value
    context.clear_cookies(**kwargs)


def register_route(
    engine: Any,
    pattern: RoutePattern,
    handler: Callable[[WebRoute], Any],
) -> Callable[[], None]:
    """Install one validated session-scoped Playwright route handler with error latching."""
    if not callable(handler):
        raise E2EError("INVALID_ARGUMENT", "route handler must be callable")
    key = normalize_route_pattern(pattern)

    def matcher(url: str) -> bool:
        return route_pattern_matches(pattern, url)

    def pw_handler(pw_route: Any) -> None:
        wrapped = WebRoute(
            pw_route,
            resolve_url=engine.resolve_navigation,
            configured_headers=engine._configured_headers_for,
            note_abort=engine._note_route_abort,
            timeout_budget=getattr(engine, "_route_timeout_budget", None),
        )
        try:
            handler(wrapped)
            if not wrapped.decided:
                raise E2EError(
                    "ACTION_FAILED",
                    "route handler returned without calling fulfill, continue_, fallback, or abort",
                )
        except Exception as exc:
            engine._latch_error(
                exc if isinstance(exc, E2EError) else E2EError("ACTION_FAILED", f"route handler failed: {exc}")
            )
            if not wrapped.decided:
                with suppress(Exception):
                    wrapped._abort_now()

    entry = (key, matcher, pw_handler)
    engine.page.context.route(matcher, pw_handler)
    engine._routes.append(entry)
    active = True

    def unroute_this() -> None:
        nonlocal active
        if not active:
            return
        active = False
        if entry in engine._routes:
            engine._routes.remove(entry)
        with suppress(Exception):
            engine.page.context.unroute(matcher, pw_handler)

    return unroute_this


def unregister_route(engine: Any, pattern: RoutePattern) -> None:
    """Remove all session routes matching ``pattern``, newest first."""
    key = normalize_route_pattern(pattern)
    for index in range(len(engine._routes) - 1, -1, -1):
        stored_key, matcher, pw_handler = engine._routes[index]
        if stored_key != key:
            continue
        engine._routes.pop(index)
        with suppress(Exception):
            engine.page.context.unroute(matcher, pw_handler)


def unregister_all_routes(engine: Any) -> None:
    """Remove all user-registered routes on the engine's context."""
    while engine._routes:
        _, matcher, pw_handler = engine._routes.pop()
        with suppress(Exception):
            engine.page.context.unroute(matcher, pw_handler)


def _make_response_body_reader(response: Any, body_task: asyncio.Task[bytes], body_budget: Callable[[], float]):
    def read_body() -> bytes:
        budget = body_budget()

        async def wait() -> bytes:
            return await asyncio.wait_for(asyncio.shield(body_task), budget)

        try:
            return response._sync(wait())
        except TimeoutError:
            raise StepTimeout(
                "STEP_TIMEOUT",
                f"wait_for_response: response body did not finish within {budget:.3g}s",
            ) from None

    return make_body_reader("wait_for_response", read_body, lambda: response.request.failure)


def wait_for_matching_response(
    engine: Any,
    pattern: RoutePattern,
    *,
    timeout: float,
    body_budget: Callable[[], float],
    trigger: Callable[[], Any] | None = None,
) -> WebResponse:
    """Wait for a response matching ``pattern`` with separate header and body budgets."""
    normalize_route_pattern(pattern)
    if trigger is not None and not callable(trigger):
        raise E2EError("INVALID_ARGUMENT", "response trigger must be callable")
    page = engine.page
    body_task: asyncio.Task[bytes] | None = None
    running_trigger = False

    def release_body(task: asyncio.Task[bytes]) -> None:
        engine._pending_response_bodies.discard(task)
        if not task.cancelled():
            task.exception()

    def matches(response: Any) -> bool:
        nonlocal body_task
        if not route_pattern_matches(pattern, response.url):
            return False
        body_task = response._loop.create_task(response._impl_obj.body())
        engine._pending_response_bodies.add(body_task)
        body_task.add_done_callback(release_body)
        return True

    try:
        with page.expect_response(matches, timeout=max(1, timeout * 1000)) as pending:
            if trigger is not None:
                running_trigger = True
                trigger()
                running_trigger = False
        response = pending.value
    except BaseException as exc:
        if body_task is not None:
            body_task.cancel()
        if not running_trigger and isinstance(exc, PlaywrightTimeout):
            raise StepTimeout("STEP_TIMEOUT", "wait_for_response timed out") from None
        if not running_trigger and isinstance(exc, PlaywrightError):
            raise engine.translate(exc) from None
        raise

    assert body_task is not None
    reader = _make_response_body_reader(response, body_task, body_budget)
    return WebResponse(url=response.url, status=response.status, headers=response.headers, body_reader=reader)

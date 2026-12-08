"""Validation and context-option builders for Web hosts and WebSession creation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import re
import sys
from typing import Any

from ._utils import positive
from .browser import validate_media, validate_permissions
from .config import _BrowserSettings
from .errors import E2EError
from .protected_app import (
    ProtectedApp,
    normalize_base_url,
    read_init_script,
    validate_locale,
    validate_timezone_id,
    validate_user_agent,
)
from .semantics import init_script
from .storage_state import unwrap_storage_state
from .types import BrowserLease, Secret
from .video import validate_screencast_options

UNSET_VIEWPORT = object()
_TEST_ID_RE = re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*")
_VIDEO_MODES = frozenset({"off", "on", "retain-on-failure"})
_MIN_VIEWPORT = 200
_MAX_VIEWPORT = 4096


def validate_test_id_attribute(attribute: str) -> str:
    if not isinstance(attribute, str) or not _TEST_ID_RE.fullmatch(attribute):
        raise E2EError("INVALID_ARGUMENT", "test_id_attribute requires an attribute name")
    return attribute


def validate_viewport_option(viewport: Any) -> dict[str, int] | None | object:
    """Validate ``Web.session(viewport=...)``: ``UNSET_VIEWPORT``, ``None``, ``(w, h)``, or ``{width, height}``."""
    if viewport is UNSET_VIEWPORT or viewport is None:
        return viewport
    if isinstance(viewport, Mapping):
        if set(viewport.keys()) != {"width", "height"}:
            raise E2EError("INVALID_ARGUMENT", "viewport mapping must contain only 'width' and 'height'")
        width, height = viewport["width"], viewport["height"]
    elif isinstance(viewport, (tuple, list)) and len(viewport) == 2:
        width, height = viewport[0], viewport[1]
    else:
        raise E2EError("INVALID_ARGUMENT", "viewport must be (width, height), {'width': w, 'height': h}, or None")
    if (
        type(width) is not int
        or type(height) is not int
        or not (_MIN_VIEWPORT <= width <= _MAX_VIEWPORT and _MIN_VIEWPORT <= height <= _MAX_VIEWPORT)
    ):
        raise E2EError("INVALID_ARGUMENT", f"viewport width and height must be integers from {_MIN_VIEWPORT} to {_MAX_VIEWPORT}")
    return {"width": width, "height": height}


def validate_host_options(
    *,
    browser_type: str,
    test_id_attribute: str,
    chromium_sandbox: bool | None,
    launch_timeout: float | None,
    connect_timeout: float | None,
    cdp_url: Any,
    cdp_headers: dict[str, str] | None,
    provider: Any,
    provider_scope: str,
    reconnect_endpoint: Any,
) -> str:
    """Validate constructor arguments for ``Web`` and return the validated test-id attribute."""
    if browser_type not in {"chromium", "firefox", "webkit"}:
        raise E2EError("INVALID_ARGUMENT", "browser_type must be chromium, firefox or webkit")
    validated_attr = validate_test_id_attribute(test_id_attribute)
    if chromium_sandbox is not None and not isinstance(chromium_sandbox, bool):
        raise E2EError("INVALID_ARGUMENT", "chromium_sandbox must be a boolean")
    if launch_timeout is not None:
        positive(launch_timeout, "launch_timeout")
    if connect_timeout is not None:
        positive(connect_timeout, "connect_timeout")
    if cdp_url is not None and not ((isinstance(cdp_url, str) and cdp_url.strip()) or callable(cdp_url)):
        raise E2EError("INVALID_ARGUMENT", "cdp_url must be a non-empty URL string or callable resolver")
    if provider is not None and (not callable(provider) or cdp_url is not None or browser_type != "chromium"):
        raise E2EError("INVALID_ARGUMENT", "provider requires Chromium and an exclusive CDP lease factory")
    if provider_scope not in ("host", "session") or (provider_scope == "session" and provider is None):
        raise E2EError("INVALID_ARGUMENT", "provider_scope must be 'host' or 'session'; 'session' requires a provider")
    if cdp_headers is not None and not (cdp_url is not None or provider is not None):
        raise E2EError("INVALID_ARGUMENT", "cdp_headers requires a CDP endpoint or provider")
    if reconnect_endpoint is not None and (
        not (cdp_url is not None or provider is not None)
        or browser_type != "chromium"
        or not ((isinstance(reconnect_endpoint, str) and reconnect_endpoint.strip()) or callable(reconnect_endpoint))
    ):
        raise E2EError("INVALID_ARGUMENT", "reconnect_endpoint requires a Chromium CDP connection and endpoint")
    return validated_attr


def prepare_launch_options(
    *,
    browser_type: str,
    cdp_url: Any,
    provider: Any,
    headless: bool | None,
    executable_path: str | None,
    chromium_sandbox: bool | None,
    launch_options: dict[str, Any] | None,
    launch_timeout: float | None,
) -> dict[str, Any]:
    """Resolve Playwright launch options for a local browser process."""
    options = dict(launch_options or {})
    if cdp_url is not None or provider is not None:
        return options
    settings = _BrowserSettings.resolve(headless=headless if headless is not None else options.get("headless"))
    options["headless"] = settings.headless
    if browser_type == "chromium":
        if chromium_sandbox is not None:
            options["chromium_sandbox"] = chromium_sandbox
        else:
            options.setdefault("chromium_sandbox", sys.platform != "linux")
    if executable_path:
        options["executable_path"] = executable_path
    elif executable_path is None and browser_type == "chromium" and settings.executable_path:
        options.setdefault("executable_path", settings.executable_path)
    if launch_timeout is not None:
        options.setdefault("timeout", launch_timeout * 1000)
    options.setdefault("handle_sigint", False)
    options.setdefault("handle_sigterm", False)
    return options


def validate_persistent_constraints(
    *,
    scoped_provider: bool,
    has_active_sessions: bool,
    context_options: Mapping[str, Any] | None,
    headers: Mapping[str, Any] | None,
    basic_auth: Any,
    user_agent: str | None,
    locale: str | None,
    timezone_id: str | None,
    storage_state: Mapping[str, Any] | None,
    viewport: Any = UNSET_VIEWPORT,
) -> None:
    """Reject context-creation-only options when binding a persistent remote CDP context."""
    creation_only = [
        label
        for label, present in (
            ("context_options", bool(context_options)),
            ("headers", bool(headers)),
            ("basic_auth", basic_auth is not None),
            ("user_agent", user_agent is not None),
            ("locale", locale is not None),
            ("timezone_id", timezone_id is not None),
            ("storage_state", storage_state is not None),
        )
        if present
    ]
    if (has_active_sessions and not scoped_provider) or creation_only:
        detail = (
            ", ".join(creation_only) + " require a newly created context"
            if creation_only
            else "persistent CDP uses one session at a time"
        )
        raise E2EError(
            "INVALID_ARGUMENT",
            f"persistent CDP uses one session and the provider's context configuration ({detail})",
        )


def _apply_explicit_conflict(ctx_opts: dict[str, Any], key: str, value: Any, label: str | None = None) -> None:
    if value is None:
        return
    if key in ctx_opts and ctx_opts[key] != value:
        raise E2EError("INVALID_ARGUMENT", f"{label or key} conflicts with context_options.{key}")
    ctx_opts[key] = value


def _apply_viewport_option(ctx_opts: dict[str, Any], viewport: Any) -> None:
    if viewport is UNSET_VIEWPORT:
        return
    if viewport is None:
        if "viewport" in ctx_opts and ctx_opts["viewport"] is not None:
            raise E2EError("INVALID_ARGUMENT", "viewport=None conflicts with context_options.viewport")
        if "no_viewport" in ctx_opts and ctx_opts["no_viewport"] is False:
            raise E2EError("INVALID_ARGUMENT", "viewport=None conflicts with context_options.no_viewport")
        ctx_opts.pop("viewport", None)
        ctx_opts["no_viewport"] = True
        return
    if ctx_opts.get("no_viewport") is True:
        raise E2EError("INVALID_ARGUMENT", "viewport conflicts with context_options.no_viewport")
    _apply_explicit_conflict(ctx_opts, "viewport", viewport)


def build_context_options(
    *,
    context_options: Mapping[str, Any] | None,
    protected: ProtectedApp | None,
    user_agent: str | None,
    locale: str | None,
    timezone_id: str | None,
    media: Mapping[str, str],
    storage_state: dict[str, Any] | None,
    viewport: Any = UNSET_VIEWPORT,
    browser_type: str = "chromium",
) -> dict[str, Any]:
    """Assemble Playwright ``new_context`` options while rejecting explicit/dict conflicts."""
    ctx_opts = dict(context_options or {})
    if protected is not None:
        if protected.headers:
            if "service_workers" in ctx_opts and ctx_opts["service_workers"] != "block":
                raise E2EError("INVALID_ARGUMENT", "headers require service_workers='block'")
            ctx_opts["service_workers"] = "block"
        credentials = (
            protected.http_credentials(browser_type=browser_type)
            if isinstance(protected, ProtectedApp)
            else protected.http_credentials()
        )
        if credentials:
            if "http_credentials" in ctx_opts:
                raise E2EError("INVALID_ARGUMENT", "basic_auth conflicts with context_options.http_credentials")
            ctx_opts["http_credentials"] = credentials
    _apply_explicit_conflict(ctx_opts, "user_agent", user_agent)
    _apply_explicit_conflict(ctx_opts, "locale", locale)
    _apply_explicit_conflict(ctx_opts, "timezone_id", timezone_id)
    for key, value in media.items():
        _apply_explicit_conflict(ctx_opts, key, value)
    _apply_viewport_option(ctx_opts, viewport)
    if storage_state is not None:
        if "storage_state" in ctx_opts:
            raise E2EError("INVALID_ARGUMENT", "storage_state conflicts with context_options.storage_state")
        ctx_opts["storage_state"] = storage_state
    return ctx_opts


def _build_session_scripts(
    test_id_attribute: str,
    init_scripts: str | Path | Mapping[str, Any] | Sequence[str | Path | Mapping[str, Any]],
) -> list[str]:
    scripts = [init_script(test_id_attribute)]
    raw_scripts = (init_scripts,) if isinstance(init_scripts, (str, Path, Mapping)) else init_scripts
    for script in raw_scripts:
        scripts.append(read_init_script(script))
    return scripts


def prepare_session_config(
    *,
    browser_type: str,
    test_id_attribute: str,
    provider_scope: str,
    reconnect_endpoint: Any,
    host_lease: BrowserLease | None,
    has_active_sessions: bool,
    base_url: str | None,
    context_options: dict[str, Any] | None,
    storage_state: Mapping[str, Any] | None,
    init_scripts: str | Path | Sequence[str | Path],
    headers: Mapping[str, str | Secret] | None,
    basic_auth: tuple[str, str | Secret] | None,
    credential_origins: Sequence[str],
    user_agent: str | None,
    locale: str | None,
    timezone_id: str | None,
    color_scheme: str | None,
    reduced_motion: str | None,
    permissions: Sequence[str],
    viewport: Any,
    video: str,
    video_size: tuple[int, int] | None,
    video_quality: int | None,
) -> dict[str, Any]:
    """Validate all ``Web.session`` arguments and normalize them into a config bundle."""
    if video not in _VIDEO_MODES:
        raise E2EError("INVALID_ARGUMENT", "video must be 'off', 'on', or 'retain-on-failure'")
    validate_screencast_options(video_size, video_quality)
    validated_viewport = validate_viewport_option(viewport)
    normalized_base_url = normalize_base_url(base_url)
    scoped_provider = provider_scope == "session"
    host_persistent = reconnect_endpoint is not None or (
        host_lease is not None and (host_lease.persistent or host_lease.reconnect_endpoint is not None)
    )
    raw_inputs = {
        "context_options": context_options, "headers": headers, "basic_auth": basic_auth,
        "user_agent": user_agent, "locale": locale, "timezone_id": timezone_id,
        "storage_state": storage_state, "viewport": validated_viewport,
    }
    if host_persistent:
        validate_persistent_constraints(
            scoped_provider=scoped_provider, has_active_sessions=has_active_sessions, **raw_inputs,
        )
    protected = ProtectedApp.build(
        base_url=normalized_base_url, headers=headers, basic_auth=basic_auth, credential_origins=credential_origins,
    )
    return {
        "base_url": normalized_base_url,
        "scoped_provider": scoped_provider,
        "host_persistent": host_persistent,
        "normalized_state": unwrap_storage_state(storage_state) if storage_state is not None else None,
        "protected": protected,
        "user_agent": validate_user_agent(user_agent, headers),
        "locale": validate_locale(locale, headers),
        "timezone_id": validate_timezone_id(timezone_id),
        "media": validate_media(color_scheme=color_scheme, reduced_motion=reduced_motion),
        "granted": validate_permissions(permissions, browser_type),
        "viewport": validated_viewport,
        "session_scripts": _build_session_scripts(test_id_attribute, init_scripts),
        "raw_inputs": raw_inputs,
    }

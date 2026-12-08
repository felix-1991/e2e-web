"""Origin-scoped HTTP headers and Basic auth for protected web applications."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import available_timezones

from .errors import E2EError
from .types import Secret
from .url_policy import http_origin

_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# Horizontal tab (0x09) is permitted in HTTP field values (RFC 9110); CR/LF and other controls are not.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
# BCP 47 language tag (excluding private-use-only and undetermined "und").
_BCP47_TAG = re.compile(
    r"^(?P<lang>[A-Za-z]{2,3})"
    r"(?:-[A-Za-z]{3}){0,3}"
    r"(?:-[A-Za-z]{4})?"
    r"(?:-(?:[A-Za-z]{2}|[0-9]{3}))?"
    r"(?:-(?:[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*"
    r"(?:-[0-9A-WY-Za-wy-z](?:-[A-Za-z0-9]{2,8})+)*"
    r"(?:-x(?:-[A-Za-z0-9]{1,8})+)?$"
)
_KNOWN_TIMEZONES: frozenset[str] | None = None


def header_problem(name: str, value: object) -> str | None:
    """Return a validation error message for an HTTP header name/value, or None if valid."""
    if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
        return f"invalid HTTP header name: {name!r}"
    if not isinstance(value, str):
        return f"header {name!r} value must be a string"
    if _CONTROL_CHARS.search(value):
        return f"header {name!r} value contains control characters"
    return None


def validate_user_agent(user_agent: str | None, headers: Mapping[str, object] | None = None) -> str | None:
    """Validate a context User-Agent string and check for conflict with a user-agent header."""
    if user_agent is None:
        return None
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise E2EError("INVALID_ARGUMENT", "user_agent must be a non-empty string")
    if _CONTROL_CHARS.search(user_agent):
        raise E2EError("INVALID_ARGUMENT", "user_agent must not contain control characters")
    if headers and any(isinstance(k, str) and k.lower() == "user-agent" for k in headers):
        raise E2EError("INVALID_ARGUMENT", "user_agent conflicts with a user-agent header; set user_agent only")
    return user_agent


def validate_locale(locale: str | None, headers: Mapping[str, object] | None = None) -> str | None:
    """Validate a BCP 47 locale tag and check for conflict with an accept-language header."""
    if locale is None:
        return None
    if not isinstance(locale, str) or not locale:
        raise E2EError("INVALID_ARGUMENT", f"locale must be a BCP 47 language tag such as 'de-DE', got {locale!r}")
    match = _BCP47_TAG.fullmatch(locale)
    if match is None or match.group("lang").lower() == "und":
        raise E2EError("INVALID_ARGUMENT", f"locale must be a BCP 47 language tag such as 'de-DE', got {locale!r}")
    if headers and any(isinstance(k, str) and k.lower() == "accept-language" for k in headers):
        raise E2EError("INVALID_ARGUMENT", "locale conflicts with an accept-language header; set locale only")
    return locale


def validate_timezone_id(timezone_id: str | None) -> str | None:
    """Validate an IANA timezone name against the system tzdb (rejecting offsets and miscased names)."""
    global _KNOWN_TIMEZONES
    if timezone_id is None:
        return None
    if not isinstance(timezone_id, str) or not timezone_id or timezone_id.startswith(("+", "-")):
        raise E2EError("INVALID_ARGUMENT", f"timezone_id must be an IANA time zone such as 'Europe/Berlin', got {timezone_id!r}")
    if _KNOWN_TIMEZONES is None:
        _KNOWN_TIMEZONES = frozenset(available_timezones())
    if _KNOWN_TIMEZONES and timezone_id not in _KNOWN_TIMEZONES:
        raise E2EError("INVALID_ARGUMENT", f"timezone_id must be an IANA time zone such as 'Europe/Berlin', got {timezone_id!r}")
    return timezone_id


def read_init_script(script: str | Path | Mapping[str, Any]) -> str:
    """Validate and materialize one JavaScript init script from source text, Path, or ``{'path': ...}``."""
    if isinstance(script, Mapping):
        unknown = [key for key in script if key != "path"]
        if unknown:
            raise E2EError(
                "INVALID_ARGUMENT",
                f"init script mapping takes only 'path', got {', '.join(map(str, unknown))}",
            )
        target = script.get("path")
        if not isinstance(target, (str, Path)) or (isinstance(target, str) and not target.strip()):
            raise E2EError("INVALID_ARGUMENT", "init script path must be a non-empty string or Path")
        script = Path(target)
    if isinstance(script, Path):
        try:
            text = script.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise E2EError("INVALID_ARGUMENT", f"init script path cannot be read: {script} ({exc})") from None
        source_url = str(script.name).replace("\r", "").replace("\n", "")
        return f"{text}\n//# sourceURL={source_url}\n"
    if isinstance(script, str):
        return script
    raise E2EError(
        "INVALID_ARGUMENT",
        "init_scripts requires JavaScript strings, Path objects, or {'path': ...} mappings",
    )


def _canonical_origin(url: str, *, strict_origin: bool) -> str | None:
    """Return canonical ``scheme://host[:non_default_port]`` for HTTP(S) URLs."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    if strict_origin:
        if "*" in parts.hostname:
            return None
        if (
            parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
            or url.endswith(("?", "#"))
        ):
            return None
    try:
        port = parts.port
    except ValueError:
        return None
    if strict_origin and port == 0:
        return None
    return http_origin(url)


def _webkit_cannot_scope(origin: str) -> bool:
    """WebKit drops origin-scoped credentials on default ports or IPv6 hosts."""
    parts = urlsplit(origin)
    return parts.port is None or (parts.hostname is not None and ":" in parts.hostname)


def normalize_base_url(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not value or re.search(r"[\x00-\x20\x7f\\?#]", value):
            raise ValueError
        if "://" not in value:
            probe = urlsplit(f"https://{value}")
            value = f"{'http' if _loopback(probe.hostname) else 'https'}://{value}"
        parts = urlsplit(value)
        if (
            not _canonical_origin(value, strict_origin=False)
            or parts.username is not None
            or parts.password is not None
            or "*" in parts.hostname
            or parts.port == 0
        ):
            raise ValueError
        if parts.scheme == "http" and not _loopback(parts.hostname):
            raise ValueError
    except ValueError:
        raise E2EError(
            "INVALID_ARGUMENT",
            "base_url requires HTTPS or loopback HTTP with no credentials, query or fragment",
        ) from None
    return value


def _loopback(host: str | None) -> bool:
    if host:
        cleaned = host.lower().rstrip(".")
        if cleaned == "localhost" or cleaned.endswith(".localhost"):
            return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _collect_allowed_origins(base_url: str | None, credential_origins: Sequence[str]) -> frozenset[str]:
    allowed: set[str] = set()
    if base_url:
        base_origin = _canonical_origin(base_url, strict_origin=False)
        if base_origin:
            allowed.add(base_origin)
    for raw_origin in credential_origins:
        if not isinstance(raw_origin, str):
            raise E2EError("INVALID_ARGUMENT", "credential_origins entries must be HTTP(S) origin strings")
        parsed = _canonical_origin(raw_origin.strip(), strict_origin=True)
        if parsed is None:
            raise E2EError("INVALID_ARGUMENT", f"invalid credential origin: {raw_origin!r}")
        allowed.add(parsed)
    if not allowed:
        raise E2EError(
            "INVALID_ARGUMENT",
            "headers and basic_auth require an HTTP(S) base_url or explicit credential_origins",
        )
    return frozenset(allowed)


def _resolve_headers_map(
    headers: Mapping[str, str | Secret] | None,
) -> tuple[tuple[tuple[str, str], ...], list[str]]:
    if headers is None:
        return (), []
    if not isinstance(headers, Mapping):
        raise E2EError("INVALID_ARGUMENT", "headers must be a mapping of header names to strings or Secrets")
    resolved: dict[str, str] = {}
    seen_lower: set[str] = set()
    redactions: list[str] = []
    for name, raw_value in headers.items():
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            raise E2EError("INVALID_ARGUMENT", f"invalid HTTP header name: {name!r}")
        lower = name.lower()
        if lower in seen_lower:
            raise E2EError("INVALID_ARGUMENT", f"duplicate HTTP header: {name!r}")
        seen_lower.add(lower)
        if isinstance(raw_value, Secret):
            value = raw_value.value
            redactions.append(value)
        elif isinstance(raw_value, str):
            value = raw_value
        else:
            raise E2EError("INVALID_ARGUMENT", f"header {name!r} value must be a string or Secret")
        if _CONTROL_CHARS.search(value):
            raise E2EError("INVALID_ARGUMENT", f"header {name!r} value contains control characters")
        resolved[name] = value
    return tuple(resolved.items()), redactions


def _resolve_basic_auth(
    basic_auth: tuple[str, str | Secret] | None,
) -> tuple[tuple[str, str] | None, list[str]]:
    if basic_auth is None:
        return None, []
    if not isinstance(basic_auth, tuple) or len(basic_auth) != 2:
        raise E2EError("INVALID_ARGUMENT", "basic_auth must be a (username, password) tuple")
    username, raw_password = basic_auth
    if not isinstance(username, str) or not username or ":" in username or _CONTROL_CHARS.search(username):
        raise E2EError("INVALID_ARGUMENT", "basic_auth username must be a string without ':' or control chars")
    if isinstance(raw_password, Secret):
        password = raw_password.value
    elif isinstance(raw_password, str):
        password = raw_password
    else:
        raise E2EError("INVALID_ARGUMENT", "basic_auth password must be a string or Secret")
    if _CONTROL_CHARS.search(password):
        raise E2EError("INVALID_ARGUMENT", "basic_auth password contains control characters")
    encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    auth_header = f"Basic {encoded}"
    redactions = [token for token in (auth_header, encoded, encoded.rstrip("="), password) if token]
    return (username, password), redactions


@dataclass(frozen=True)
class ProtectedApp:
    """Origin-scoped HTTP authentication and initial-request headers."""

    origins: frozenset[str]
    headers: tuple[tuple[str, str], ...]
    redactions: tuple[str, ...]
    basic_auth: tuple[str, str] | None = None

    @classmethod
    def build(
        cls,
        *,
        base_url: str | None = None,
        headers: Mapping[str, str | Secret] | None = None,
        basic_auth: tuple[str, str | Secret] | None = None,
        credential_origins: Sequence[str] = (),
    ) -> ProtectedApp | None:
        if not headers and basic_auth is None:
            if credential_origins:
                raise E2EError("INVALID_ARGUMENT", "credential_origins requires headers or basic_auth")
            return None
        allowed = _collect_allowed_origins(normalize_base_url(base_url), credential_origins)
        resolved_headers, header_redactions = _resolve_headers_map(headers)
        credentials, auth_redactions = _resolve_basic_auth(basic_auth)
        unique_redactions = tuple(dict.fromkeys([*header_redactions, *auth_redactions]))
        return cls(
            origins=allowed,
            headers=resolved_headers,
            redactions=unique_redactions,
            basic_auth=credentials,
        )

    def matches_url(self, url: str) -> bool:
        origin = _canonical_origin(url, strict_origin=False)
        return origin is not None and origin in self.origins

    def configured_headers_for(self, url: str) -> dict[str, str] | None:
        """Return lowercase configured headers for matching origins, else None."""
        if not self.headers or not self.matches_url(url):
            return None
        return {name.lower(): value for name, value in self.headers}

    def http_credentials(self, *, browser_type: str = "chromium"):
        """Return Playwright ``http_credentials`` scoped to allowed origins (or unscoped on WebKit default/IPv6)."""
        if self.basic_auth is None:
            return None
        username, password = self.basic_auth
        if browser_type == "webkit" and any(_webkit_cannot_scope(origin) for origin in self.origins):
            return {"username": username, "password": password}
        credentials = [
            {"username": username, "password": password, "origin": origin}
            for origin in sorted(self.origins)
        ]
        return credentials[0] if len(credentials) == 1 else credentials

    def install(self, context) -> Callable[[], None]:
        """Install an origin-scoped context route; returns an idempotent unroute callback."""
        if not self.headers:
            return lambda: None

        def matcher(url: str) -> bool:
            return self.matches_url(url)

        def handle(route):
            merged = {key.lower(): value for key, value in route.request.headers.items()}
            for name, value in self.headers:
                merged[name.lower()] = value
            with suppress(Exception):
                route.fallback(headers=merged)

        context.route(matcher, handle)
        active = True

        def uninstall():
            nonlocal active
            if not active:
                return
            active = False
            with suppress(Exception):
                context.unroute(matcher, handle)

        return uninstall

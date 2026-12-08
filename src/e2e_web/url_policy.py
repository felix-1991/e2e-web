"""URL normalization, navigation policy, site boundaries, and URL matching."""

from __future__ import annotations

from functools import lru_cache
import re
from urllib.parse import urlsplit

from pydantic_core import Url

from .errors import E2EError

_SHARED_HOSTING_SUFFIXES = frozenset({
    "github.io",
    "vercel.app",
    "herokuapp.com",
    "netlify.app",
    "pages.dev",
    "appspot.com",
    "web.app",
    "cloudfront.net",
    "workers.dev",
})

_HTTP_SCHEMES = {"http", "https"}
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):", re.IGNORECASE)
_BARE_ORIGIN = re.compile(r"https?://[^/?#\\]+", re.IGNORECASE)


def _normalize_http(source: str) -> Url:
    parsed = Url(source)
    if parsed.scheme not in _HTTP_SCHEMES or not parsed.host:
        raise ValueError("expected an HTTP URL")
    # Chrome and the WHATWG URL serializer escape the caret in paths.
    if (path := parsed.path) and "^" in path:
        prefix_and_path, query, fragment = _split_reference(str(parsed))
        authority = prefix_and_path[:-len(path)]
        parsed = Url(authority + path.replace("^", "%5E") + query + fragment)
    return parsed


def _split_reference(value: str) -> tuple[str, str, str]:
    target, hash_mark, fragment = value.partition("#")
    path, question_mark, query = target.partition("?")
    return path, question_mark + query, hash_mark + fragment


def _resolve_http(value: str, base_url: str | None) -> Url:
    """Resolve HTTP references without collapsing empty path or query components."""
    path, query, fragment = _split_reference(value.strip(" "))
    path = path.replace("\\", "/")
    scheme_match = _SCHEME.match(path)
    source = path + query + fragment
    if base_url is None:
        return _normalize_http(source)
    try:
        base = _normalize_http(base_url)
    except ValueError:
        return _normalize_http(source)
    if scheme_match:
        remainder = path[scheme_match.end():]
        if scheme_match[1].lower() != base.scheme or remainder.startswith("//"):
            return _normalize_http(source)
        path = remainder
    if path.startswith("//"):
        return _normalize_http(f"{base.scheme}:{path}{query}{fragment}")
    parsed = urlsplit(str(base))
    if not path and not query:
        return _normalize_http(str(base).partition("#")[0] + fragment)
    if not path:
        path = parsed.path
    elif not path.startswith("/"):
        path = parsed.path.rpartition("/")[0] + "/" + path
    return _normalize_http(f"{base.scheme}://{parsed.netloc}{path}{query}{fragment}")


def _navigation_target(value: str, base_url: str | None) -> str:
    if value == "about:blank":
        return value
    if not value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("invalid URL characters")
    address, _, _ = _split_reference(value.strip(" "))
    authority = re.match(r"^(?:https?:)?/{2,}([^/]*)", address.replace("\\", "/"), re.IGNORECASE)
    if authority and "@" in authority[1]:
        raise ValueError("credentials in URL")
    parsed = _resolve_http(value, base_url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("credentials in URL")
    return str(parsed)


def navigation_url(value: str, base_url: str | None = None) -> str:
    """Apply the navigation policy before handing a URL to Playwright."""
    target = resolve_expected_url(value, base_url)
    if _BARE_ORIGIN.fullmatch(value) and target.endswith("/"):
        return target[:-1]
    return target


@lru_cache(maxsize=512)
def site_of(host: str) -> str:
    """Approximate a host's registrable domain when no public suffix list is bundled."""
    cleaned = host.lower().rstrip(".")
    if not cleaned or re.fullmatch(r"[0-9.]+", cleaned) or ":" in cleaned:
        return cleaned
    labels = cleaned.split(".")
    if len(labels) <= 2:
        return cleaned
    if ".".join(labels[-2:]) in _SHARED_HOSTING_SUFFIXES:
        return ".".join(labels[-3:])
    if len(labels[-1]) == 2 and len(labels[-2]) <= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def frame_on_site(frame_url: str, app_url: str | None) -> bool:
    """Return whether a child frame belongs to the configured application site.

    Third-party frames (ads, trackers, embeds) stay boundary nodes so stalled
    embeds never tax observation. Documents inheriting their parent's origin
    (`about:blank`, `about:srcdoc`) belong to the app; `data:` has an opaque
    origin and does not.
    """
    if not frame_url or frame_url in {"about:blank", "about:srcdoc"}:
        return True
    if not app_url:
        return False
    try:
        app = _normalize_http(app_url)
        frame = _normalize_http(frame_url)
    except ValueError:
        return False
    return site_of(frame.host) == site_of(app.host)


def http_origin(url: str) -> str | None:
    """Return a browser-serialized HTTP(S) origin without userinfo."""
    try:
        parsed = _normalize_http(url)
    except ValueError:
        return None
    authority = urlsplit(str(parsed)).netloc.rsplit("@", 1)[-1]
    return f"{parsed.scheme}://{authority}"


def normalize_url_for_comparison(url: str) -> str:
    """Serialize an HTTP(S) URL canonically for exact comparison."""
    try:
        return str(_normalize_http(url))
    except ValueError:
        return url


def resolve_expected_url(expected: str, base_url: str | None) -> str:
    """Resolve a navigation or comparison URL under the same policy."""
    try:
        return _navigation_target(expected, base_url)
    except ValueError:
        stripped = expected.strip(" ") if isinstance(expected, str) else ""
        has_valid_base = False
        if base_url is not None:
            try:
                _normalize_http(base_url)
                has_valid_base = True
            except ValueError:
                has_valid_base = False
        if (
            not has_valid_base
            and stripped
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped)
            and not _SCHEME.match(stripped)
            and not stripped.startswith("//")
        ):
            raise E2EError(
                "APP_URL_REQUIRED",
                f'navigation to "{expected}" requires an HTTP(S) base_url',
            ) from None
        raise E2EError(
            "POLICY_DENIED",
            "navigation requires a valid http/https URL or exact about:blank",
        ) from None


def validate_url_expectation(expected: str | re.Pattern[str]) -> str | re.Pattern[str]:
    """Validate an expected URL argument for `wait_for_url` or URL matchers."""
    if isinstance(expected, re.Pattern) and isinstance(expected.pattern, str):
        return expected
    if isinstance(expected, str) and expected:
        return expected
    raise E2EError("INVALID_ARGUMENT", "URL pattern must be a non-empty string or compiled regular expression")


def _apply_regex_ignore_case(pattern: re.Pattern[str], ignore_case: bool | None) -> re.Pattern[str]:
    if ignore_case is None:
        return pattern
    has_flag = bool(pattern.flags & re.IGNORECASE)
    if ignore_case == has_flag:
        return pattern
    flags = (pattern.flags | re.IGNORECASE) if ignore_case else (pattern.flags & ~re.IGNORECASE)
    return re.compile(pattern.pattern, flags)


def url_matches(
    current: str,
    expected: str | re.Pattern[str],
    *,
    base_url: str | None = None,
    ignore_case: bool | None = None,
) -> bool:
    """Compare a current URL to an expected string or regular expression.

    String expectations resolve relative paths against `base_url` and match the
    canonically serialized URL exactly (no glob wildcard expansion, so `?` in a
    query string is always a literal delimiter). Use `re.Pattern` for patterns.
    """
    validate_url_expectation(expected)
    if ignore_case is not None and type(ignore_case) is not bool:
        raise E2EError("INVALID_ARGUMENT", "ignore_case must be a boolean")
    actual = normalize_url_for_comparison(current)
    if isinstance(expected, re.Pattern):
        compiled = _apply_regex_ignore_case(expected, ignore_case)
        return compiled.search(actual) is not None
    try:
        target = resolve_expected_url(expected, base_url)
    except E2EError:
        return False
    if ignore_case:
        return actual.lower() == target.lower()
    return actual == target

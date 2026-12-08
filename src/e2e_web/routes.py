"""Session-scoped network routing with validated decisions and error latching."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from ._utils import canonical, positive
from .errors import E2EError, StepTimeout
from .protected_app import header_problem

_SAFE_REGEX_CHAR = re.compile(r"[A-Za-z0-9_-]")
_NO_JSON = object()
RoutePattern = str | re.Pattern[str]


@lru_cache(maxsize=256)
def compile_route_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a URL glob pattern: ``*`` stays in one segment, ``**`` crosses ``/``, ``?`` matches one char."""
    if not isinstance(pattern, str) or not pattern:
        raise E2EError("INVALID_ARGUMENT", "route pattern must be a non-empty string or compiled regex")
    parts = ["^"]
    index = 0
    length = len(pattern)
    while index < length:
        ch = pattern[index]
        if ch == "\\":
            index += 1
            if index < length:
                nxt = pattern[index]
                parts.append(nxt if _SAFE_REGEX_CHAR.fullmatch(nxt) else re.escape(nxt))
        elif ch == "*":
            if index + 1 < length and pattern[index + 1] == "*":
                index += 1
                parts.append(".*")
            else:
                parts.append("[^/]*")
        elif ch == "?":
            parts.append(".")
        else:
            parts.append(ch if _SAFE_REGEX_CHAR.fullmatch(ch) else re.escape(ch))
        index += 1
    parts.append("$")
    return re.compile("".join(parts))


def normalize_route_pattern(pattern: RoutePattern) -> tuple[str, Any]:
    """Validate a route pattern and return a canonical structural key."""
    if isinstance(pattern, str):
        compile_route_pattern(pattern)
        return ("str", pattern)
    if isinstance(pattern, re.Pattern) and isinstance(pattern.pattern, str):
        return ("regex", (pattern.pattern, pattern.flags))
    raise E2EError("INVALID_ARGUMENT", "route pattern must be a string or compiled text regex")


def route_pattern_matches(pattern: RoutePattern, url: str) -> bool:
    """Test whether a URL matches a string glob pattern or compiled regex."""
    if isinstance(pattern, str):
        return bool(compile_route_pattern(pattern).search(url))
    if isinstance(pattern, re.Pattern) and isinstance(pattern.pattern, str):
        return bool(pattern.search(url))
    raise E2EError("INVALID_ARGUMENT", "route pattern must be a string or compiled text regex")


def _validate_headers(api: str, headers: Mapping[str, str | None] | None, *,
                      kind: str) -> dict[str, str] | None:
    if headers is None:
        return None
    if not isinstance(headers, Mapping):
        raise E2EError("INVALID_ARGUMENT", f"{api} headers must be a mapping of names to strings")
    result: dict[str, str] = {}
    for name, value in headers.items():
        if value is None and kind == "request":
            if problem := header_problem(name, ""):
                raise E2EError("INVALID_ARGUMENT", f"{api} {problem}")
            continue
        if not isinstance(value, str):
            problem = header_problem(name, value)
            raise E2EError("INVALID_ARGUMENT", f"{api} {problem}")
        lines = value.split("\n") if kind == "response" and isinstance(name, str) and name.lower() == "set-cookie" else [value]
        for line in lines:
            problem = header_problem(name, line)
            if problem is not None:
                raise E2EError("INVALID_ARGUMENT", f"{api} {problem}")
        result[name] = value
    return result


@dataclass(frozen=True)
class WebRequest:
    """Immutable snapshot of an intercepted HTTP request."""

    url: str
    method: str
    headers: dict[str, str]
    post_data: str | None = None


class WebResponse:
    """Captured HTTP response whose body fails cleanly with ACTION_FAILED if unreadable."""

    def __init__(self, *, url: str, status: int, headers: Mapping[str, str],
                 body_reader: Callable[[], bytes]) -> None:
        self.url = url
        self.status = status
        self.headers = {k.lower(): v for k, v in headers.items()}
        self._body_reader = body_reader

    def body(self) -> bytes:
        """Return a copy of the response body bytes, raising ACTION_FAILED if unreadable."""
        return bytes(self._body_reader())

    def text(self, encoding: str = "utf-8", errors: str = "replace") -> str:
        """Decode the response body as text."""
        return self.body().decode(encoding, errors=errors)

    def json(self) -> Any:
        """Parse the response body as JSON."""
        return json.loads(self.text())


def make_body_reader(api: str, read_body: Callable[[], bytes],
                     failure_reason: Callable[[], str | None] | None = None, *,
                     eager: bool = False) -> Callable[[], bytes]:
    """Memoize the body or the error on the first read."""
    raw: bytes | None = None
    error: E2EError | None = None

    def body() -> bytes:
        nonlocal raw, error
        if raw is None and error is None:
            try:
                raw = bytes(read_body())
            except StepTimeout:
                raise
            except E2EError as exc:
                error = exc
            except Exception as exc:
                reason = (failure_reason() if callable(failure_reason) else None) or str(exc)
                error = E2EError("ACTION_FAILED", f"{api}: response body could not be read: {reason}")
        if error is not None:
            raise error from None
        return raw

    if eager:
        with suppress(E2EError):
            body()
    return body


class WebRoute:
    """Validated wrapper around one Playwright Route with single-decision enforcement."""

    def __init__(self, pw_route: Any, *,
                 resolve_url: Callable[[str], str],
                 configured_headers: Callable[[str], dict[str, str] | None],
                 note_abort: Callable[[Any], None],
                 default_timeout: float = 30.0,
                 timeout_budget: Callable[[], float] | None = None) -> None:
        self._route = pw_route
        self._resolve_url = resolve_url
        self._configured_headers = configured_headers
        self._note_abort = note_abort
        self._default_timeout = default_timeout
        self._timeout_budget = timeout_budget
        self.decided = False
        pw_req = pw_route.request
        self.request = WebRequest(
            url=pw_req.url,
            method=pw_req.method,
            headers=dict(pw_req.headers),
            post_data=pw_req.post_data,
        )

    def _mark_decided(self, verb: str) -> None:
        if self.decided:
            raise E2EError("ACTION_FAILED", f"route handler already decided; {verb} called twice")
        self.decided = True

    def _abort_now(self) -> None:
        self._note_abort(self._route.request)
        self._route.abort()

    def _decide_with(self, verb: str, action: Callable[[], None]) -> None:
        self._mark_decided(verb)
        try:
            action()
        except Exception:
            with suppress(Exception):
                self._abort_now()
            raise

    def fetch(self, *, timeout: float | None = None) -> WebResponse:
        """Fetch the upstream response without deciding the route or following redirects."""
        configured = self._configured_headers(self.request.url) or {}
        merged = {k.lower(): v for k, v in self.request.headers.items()}
        merged.update(configured)
        budget = self._timeout_budget() if (timeout is None and self._timeout_budget is not None) else self._default_timeout
        ms = (budget if timeout is None else positive(timeout, "route.fetch timeout")) * 1000
        try:
            response = self._route.fetch(headers=merged, timeout=max(1, ms), max_redirects=0)
        except PlaywrightTimeout:
            raise StepTimeout("STEP_TIMEOUT", "route.fetch timed out") from None
        try:
            reader = make_body_reader("route.fetch", response.body, eager=True)
            return WebResponse(url=response.url, status=response.status, headers=response.headers, body_reader=reader)
        finally:
            with suppress(Exception):
                response.dispose()

    def fulfill(self, *, status: int = 200, headers: Mapping[str, str] | None = None,
                content_type: str | None = None, json: Any = _NO_JSON,
                body: str | bytes | bytearray | memoryview | None = None,
                path: str | Path | None = None) -> None:
        """Fulfill the intercepted request once after strict option validation."""
        sources = [name for name, present in (("json", json is not _NO_JSON),
                   ("body", body is not None), ("path", path is not None)) if present]
        if len(sources) > 1:
            raise E2EError("INVALID_ARGUMENT", f"route.fulfill takes one of json, body, or path; got {' and '.join(sources)}")
        if type(status) is not int or not 100 <= status <= 599:
            raise E2EError("INVALID_ARGUMENT", "route.fulfill status must be an integer from 100 to 599")
        validated_headers = _validate_headers("route.fulfill", headers, kind="response") or {}
        resolved_content_type = content_type
        if resolved_content_type is None:
            for key, val in validated_headers.items():
                if key.lower() == "content-type":
                    resolved_content_type = val
                    break
        elif not isinstance(resolved_content_type, str) or not resolved_content_type:
            raise E2EError("INVALID_ARGUMENT", "route.fulfill content_type must be a non-empty string")
        elif problem := header_problem("content-type", resolved_content_type):
            raise E2EError("INVALID_ARGUMENT", f"route.fulfill {problem}")

        kwargs: dict[str, Any] = {"status": status, "headers": validated_headers}
        if resolved_content_type is not None:
            kwargs["content_type"] = resolved_content_type
        if json is not _NO_JSON:
            encoded = canonical(json)
            if json is None:
                kwargs["body"] = encoded
                kwargs.setdefault("content_type", "application/json")
            else:
                kwargs["json"] = json
        elif path is not None:
            if not isinstance(path, (str, Path)) or not str(path):
                raise E2EError("INVALID_ARGUMENT", "route.fulfill path must be a non-empty file path")
            resolved_path = Path(path).expanduser().resolve()
            if not resolved_path.is_file():
                raise E2EError("INVALID_ARGUMENT", f"route.fulfill path is not a readable file: {resolved_path}")
            kwargs["path"] = str(resolved_path)
        elif body is not None:
            if isinstance(body, str):
                kwargs["body"] = body
            elif isinstance(body, (bytes, bytearray, memoryview)):
                kwargs["body"] = bytes(body)
            else:
                raise E2EError("INVALID_ARGUMENT", "route.fulfill body must be str or bytes")
        else:
            kwargs["body"] = ""

        self._decide_with("fulfill", lambda: self._route.fulfill(**kwargs))

    def continue_(self, *, url: str | None = None, method: str | None = None,
                  headers: Mapping[str, str | None] | None = None,
                  post_data: str | bytes | None = None) -> None:
        """Continue the request to the network, merging configured protected-app headers."""
        kwargs: dict[str, Any] = {}
        target_url = self.request.url
        if url is not None:
            if not isinstance(url, str) or not url:
                raise E2EError("INVALID_ARGUMENT", "route.continue_ url must be a non-empty string")
            target_url = self._resolve_url(url)
            if urlsplit(self.request.url).scheme != urlsplit(target_url).scheme:
                raise E2EError(
                    "INVALID_ARGUMENT",
                    f"route.continue_ url must keep the request's {urlsplit(self.request.url).scheme} scheme",
                )
            kwargs["url"] = target_url
        if method is not None:
            if not isinstance(method, str) or not method:
                raise E2EError("INVALID_ARGUMENT", "route.continue_ method must be a non-empty string")
            kwargs["method"] = method
        replaced_headers = _validate_headers("route.continue_", headers, kind="request")
        configured = self._configured_headers(target_url)
        if replaced_headers is not None or configured is not None:
            base = replaced_headers if replaced_headers is not None else self.request.headers
            merged = {k.lower(): v for k, v in base.items()}
            if configured:
                merged.update(configured)
            kwargs["headers"] = merged
        if post_data is not None:
            if not isinstance(post_data, (str, bytes)):
                raise E2EError("INVALID_ARGUMENT", "route.continue_ post_data must be str or bytes")
            kwargs["post_data"] = post_data

        self._decide_with("continue_", lambda: self._route.continue_(**kwargs))

    def fallback(self) -> None:
        """Hand the request to the next matching route or the network."""
        self._decide_with("fallback", self._route.fallback)

    def abort(self) -> None:
        """Abort the intercepted request and record navigation abort attribution."""
        self._decide_with("abort", self._abort_now)

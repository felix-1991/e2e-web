"""Deadline-bounded HTTP transport with stall protection for model adapters."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import time
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request

from .errors import E2EError, StepTimeout
from .model_errors import detect_unserved_model, mark_unserved_model

MAX_RESPONSE_BYTES = 1_048_577
_READ_CHUNK_BYTES = 16_384


def error_body(exc: HTTPError) -> str:
    """Read a bounded diagnostic snippet from an HTTP error body."""
    try:
        return exc.read(4096).decode("utf-8", "replace")
    except Exception:
        return ""


def retry_after_seconds(exc: HTTPError) -> float:
    """Parse a standard Retry-After header in delta-seconds or HTTP-date form."""
    header = exc.headers.get("Retry-After") if exc.headers else None
    if not header:
        return 0.0
    try:
        return max(0.0, float(header))
    except ValueError:
        try:
            target = parsedate_to_datetime(header)
        except (TypeError, ValueError):
            return 0.0
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())


def _extract_response_socket(response: Any) -> Any | None:
    """Return the underlying socket for an HTTPResponse when available."""
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    return getattr(raw, "_sock", None)


def _update_socket_timeout(sock: Any | None, remaining: float) -> None:
    if sock is None:
        return
    setter = getattr(sock, "settimeout", None)
    if callable(setter):
        setter(max(0.001, remaining))


def read_response_bounded(
    response: Any,
    *,
    deadline: float,
    max_bytes: int = MAX_RESPONSE_BYTES,
    now: Callable[[], float] = time.monotonic,
) -> bytes:
    """Read a response body incrementally without ever exceeding a wall-clock deadline.

    Unlike `response.read(n)` with a per-recv socket timeout, this updates the
    underlying socket timeout before each `read1()` chunk on real HTTP responses
    so a slow trickle (e.g. one byte every 55ms) cannot extend the total read
    beyond `deadline`.
    """
    sock = _extract_response_socket(response)
    read1 = getattr(response, "read1", None)
    if not callable(read1):
        remaining = deadline - now()
        if remaining <= 0:
            raise TimeoutError("model response deadline elapsed")
        _update_socket_timeout(sock, remaining)
        data = response.read(max_bytes)
        if now() > deadline:
            raise TimeoutError("model response deadline elapsed")
        return data

    chunks: list[bytes] = []
    total = 0
    while total < max_bytes:
        remaining = deadline - now()
        if remaining <= 0:
            raise TimeoutError("model response deadline elapsed")
        _update_socket_timeout(sock, remaining)
        to_read = min(_READ_CHUNK_BYTES, max_bytes - total)
        chunk = read1(to_read)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if now() > deadline:
            raise TimeoutError("model response deadline elapsed")
    return b"".join(chunks)


def _classify_http_error(
    exc: HTTPError,
    *,
    attempt: int,
    max_retries: int,
    is_overflow: Callable[[str, str], bool],
) -> float:
    """Classify an HTTPError, raising if terminal or returning retry_after seconds."""
    with contextlib.closing(exc):
        detail = error_body(exc)
    retry_after = retry_after_seconds(exc)
    if exc.code == 413 or is_overflow(str(exc), detail):
        raise E2EError("CONTEXT_OVERFLOW", "the model request exceeded the context window") from None
    if exc.code in {401, 403, 404}:
        hint = ""
        if exc.code in {401, 403}:
            hint = " (check API key, permissions, and account billing)"
        elif exc.code == 404:
            hint = " (check endpoint URL and model name)"
        err = E2EError(
            "MODEL_UNAVAILABLE",
            f"provider HTTP status {exc.code}{hint}",
            details={"status": exc.code, "body": detail},
        )
        if explanation := detect_unserved_model(exc.code, detail):
            mark_unserved_model(err, explanation)
        raise err from None
    retryable = exc.code in {408, 409, 425, 429} or exc.code >= 500
    if not retryable or attempt >= max_retries:
        hint = " (provider may reject stateless 'store: false' requests)" if (
            exc.code == 400 and "store" in detail.lower()
        ) else ""
        err = E2EError(
            "MODEL_PROVIDER_FAILED",
            f"provider HTTP status {exc.code}{hint}",
            details={"status": exc.code, "body": detail},
        )
        if explanation := detect_unserved_model(exc.code, detail):
            mark_unserved_model(err, explanation)
        raise err from None
    return retry_after


def post_json_with_retries(
    *,
    endpoint: str,
    body: bytes,
    headers: dict[str, str],
    timeout: float,
    adapter_timeout: float,
    stall_seconds: float,
    max_retries: int,
    is_overflow: Callable[[str, str], bool],
    opener: Callable[..., Any],
    sleeper: Callable[[float], None],
    now: Callable[[], float] = time.monotonic,
) -> bytes:
    """Send a JSON POST request bounded by an overall wall-clock deadline and stall guard."""
    overall_deadline = now() + timeout

    for attempt in range(max_retries + 1):
        remaining = overall_deadline - now()
        if attempt and remaining <= 0.05:
            raise StepTimeout("STEP_TIMEOUT", "model request deadline elapsed")
        budget = timeout if attempt == 0 else remaining
        attempt_limit = min(budget, adapter_timeout, stall_seconds)
        if attempt_limit <= 0:
            raise StepTimeout("STEP_TIMEOUT", "model request deadline elapsed")
        attempt_deadline = min(overall_deadline, now() + attempt_limit)
        req = Request(endpoint, data=body, headers=headers)
        retry_after = 0.0

        try:
            with opener(req, timeout=attempt_limit) as response:
                return read_response_bounded(
                    response,
                    deadline=attempt_deadline,
                    max_bytes=MAX_RESPONSE_BYTES,
                    now=now,
                )
        except HTTPError as exc:
            retry_after = _classify_http_error(
                exc,
                attempt=attempt,
                max_retries=max_retries,
                is_overflow=is_overflow,
            )
        except (TimeoutError, OSError) as exc:
            is_timeout = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
            if now() >= overall_deadline:
                raise StepTimeout("STEP_TIMEOUT", "model request timed out") from None
            if attempt >= max_retries:
                if is_timeout:
                    raise E2EError("MODEL_PROVIDER_FAILED", "model request stalled after retries") from None
                raise E2EError("MODEL_PROVIDER_FAILED", "model network request failed") from None

        delay = min(max(2**attempt * 0.5, retry_after), max(0.0, overall_deadline - now() - 0.1))
        if delay > 0:
            sleeper(delay)

    raise E2EError("MODEL_PROVIDER_FAILED", "model request failed after retries")

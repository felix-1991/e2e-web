"""Playwright RPC timeout bounding, secret filling, and failure classification for BrowserEngine."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import asdict
import re
import time
from typing import Any

from playwright.sync_api import Page

from . import semantics
from ._playwright import _bounded_playwright
from .config import _ObservationSettings
from .errors import E2EError, StepTimeout
from .types import ObservationConfig, Secret

_POST_DISPATCH = re.compile(
    r"^\s*- (?:performing \w+ action|[\w ]+ action done|waiting for scheduled navigations to finish)\s*$",
    re.MULTILINE | re.IGNORECASE,
)
_DETACHED = re.compile(
    r"not attached|detached|execution context was destroyed|because of a navigation|"
    r"navigating and changing the content|resolved to hidden|no element|target closed|"
    r"target page, context or browser has been closed",
    re.IGNORECASE,
)
_ONE_TIME_CODE = """el => el.matches('[autocomplete~="one-time-code" i]')"""
_ANSI = re.compile(r"\x1b\[\d+(?:;\d+)*m")
_BLOCKER = re.compile(
    r"^(?:element is (?:not (?:visible|enabled|stable|editable)|outside of the viewport)|.+ intercepts pointer events)$",
    re.IGNORECASE,
)
_EDITABLE_CONTROL_CHECK = (
    "el => el.isContentEditable || el.tagName === 'TEXTAREA' || "
    "(el.tagName === 'INPUT' && !['button','submit','reset','checkbox','radio','file',"
    "'image','range','color','hidden'].includes(el.type))"
)


def read_page_title(page: Any, timeout: float) -> str:
    """Read a page title under ``timeout`` seconds."""
    if isinstance(page, Page):
        return _bounded_playwright(page, "title", end=time.monotonic() + timeout)
    return page.title()


def _may_have_committed(exc: Exception) -> bool:
    """Return True when a failed action's call log shows input was already dispatched."""
    log = getattr(exc, "_log", None)
    if log is None:
        log = getattr(exc, "log", None)
    lines = [str(line) for line in log] if isinstance(log, (list, tuple)) else []
    return bool(_POST_DISPATCH.search("\n".join([str(exc), *lines])))


def infer_browser_type(page: Any, explicit: str | None) -> str:
    """Determine the Playwright browser type name for ``page``."""
    if explicit is not None:
        return explicit
    try:
        browser = page.context.browser
        if browser is not None:
            return browser.browser_type.name
    except Exception:
        pass
    return "chromium"


def validate_observation_config(observation: ObservationConfig | None) -> ObservationConfig:
    """Resolve and validate observation size/frame/depth limits."""
    resolved = ObservationConfig(**_ObservationSettings.resolve().model_dump()) if observation is None else observation
    for key, value in asdict(resolved).items():
        low, high = (4096, 1048576) if key == "max_bytes" else (1, 100000)
        if type(value) is not int or not low <= value <= high:
            raise E2EError("INVALID_ARGUMENT", f"invalid observation limit {key}")
    if resolved.max_depth > 8 or resolved.max_frames > 100:
        raise E2EError("INVALID_ARGUMENT", "observation depth is at most 8 and frames at most 100")
    return resolved


def fill_secret_control(
    engine: Any,
    descriptor: dict[str, Any],
    secret: Secret,
    *,
    timeout: float,
    check_page: Any = None,
    resolved: Any = None,
) -> None:
    """Authorize an editable control, mark it secret for masking, and fill ``secret``."""
    end = time.monotonic() + timeout
    try:
        with engine._input_target(descriptor, timeout=timeout, resolved=resolved) as (target, _):
            editable_kind = target.evaluate(_EDITABLE_CONTROL_CHECK)
            if not editable_kind or not target.is_enabled() or not target.is_editable():
                raise E2EError("POLICY_DENIED", "secret target must be enabled and editable")
            if secret.purpose == "password" and target.evaluate(semantics.FIELD_PURPOSE) != "password":
                raise E2EError("POLICY_DENIED", "password secrets require a password field")
            if check_page:
                check_page()
            if engine.masked_vision:
                engine._ensure_control_semantics(target, end=end)
                target.evaluate(
                    "el => globalThis[Symbol.for('e2e.web.semantic.v1')].markSecretField(el)",
                    timeout=engine._remaining_ms(end),
                )
            target.fill(secret.value, timeout=engine._actionable_ms(end))
    except E2EError:
        raise
    except Exception as exc:
        translated = translate_playwright_error(exc, deadline_passed=time.monotonic() >= end)
        if secret.value and secret.value in str(translated):
            scrubbed = str(translated).replace(secret.value, f"<secret:{secret.name}>")
            prefix = f"{translated.code}: "
            if scrubbed.startswith(prefix):
                scrubbed = scrubbed[len(prefix) :]
            raise type(translated)(translated.code, scrubbed, details=translated.details) from None
        raise translated from None


def translate_playwright_error(exc: Exception, *, deadline_passed: bool = False) -> E2EError:
    """Classify Playwright failures without leaking potentially sensitive messages."""
    full_text = _ANSI.sub("", str(exc))
    detail = full_text.split("\nCall log:", 1)[0]
    if _may_have_committed(exc):
        return E2EError(
            "ACTION_MAY_HAVE_COMMITTED",
            "the browser failed after dispatching input; the action may have committed",
        )
    if "strict mode violation" in detail:
        return E2EError("LOCATOR_AMBIGUOUS", "locator matched multiple elements")
    if _DETACHED.search(detail):
        return E2EError("NODE_STALE", "the observed element is gone")
    log_lines = [line.strip().removeprefix("- ").strip() for line in full_text.splitlines()]
    blocker = next((line for line in reversed(log_lines) if _BLOCKER.match(line)), None)
    if blocker is None:
        actionable = re.search(
            r"intercepts pointer events|not visible|not stable|not enabled|not editable|"
            r"outside of the viewport|not a checkbox|did not change|Cannot (?:type|select|focus)",
            full_text,
            re.IGNORECASE,
        )
        blocker = actionable.group(0) if actionable else None
    if "Timeout" in type(exc).__name__ or "Timeout" in detail:
        message = f": {blocker}" if blocker else ""
        if deadline_passed:
            return StepTimeout("STEP_TIMEOUT", "browser operation timed out" + message)
        return E2EError("ACTION_FAILED", "element did not become actionable" + message)
    return E2EError("ACTION_FAILED", detail or "browser operation failed")


def safe_remove_listener(target: Any, event: str, listener: Any) -> None:
    """Remove an event listener if the target exposes ``remove_listener``."""
    remove = getattr(target, "remove_listener", None)
    if callable(remove):
        with suppress(Exception):
            remove(event, listener)

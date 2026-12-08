"""Playwright storage-state capture, validation, and versioned envelopes."""

from __future__ import annotations

from collections.abc import Mapping
import inspect
import json
import time
from typing import Any

from ._playwright import _bounded_playwright
from ._utils import canonical
from .errors import E2EError

STATE_FORMAT = "e2e-web-storage-state"
STATE_VERSION = 1


def capture_context_state(
    context: Any, *, envelope: bool = False, timeout: float | None = None,
) -> dict[str, Any]:
    """Capture cookies, localStorage, and IndexedDB from a Playwright BrowserContext."""
    method = getattr(context, "storage_state", None)
    if not callable(method):
        raise E2EError("UNSUPPORTED_CAPABILITY", "browser context does not support storage_state()")
    signature = inspect.signature(method)
    if "indexed_db" not in signature.parameters:
        raise E2EError(
            "UNSUPPORTED_CAPABILITY",
            "capture_state requires Playwright >= 1.51 with storage_state(indexed_db=True)",
        )
    if timeout is None:
        raw = dict(method(indexed_db=True))
    else:
        options = signature.bind(indexed_db=True)
        options.apply_defaults()
        raw = _bounded_playwright(context, "storage_state", end=time.monotonic() + timeout, **options.arguments)
    if envelope:
        return wrap_storage_state(raw)
    return raw


def wrap_storage_state(data: Mapping[str, Any]) -> dict[str, Any]:
    """Wrap raw Playwright storage state in a versioned, JSON-safe envelope."""
    normalized = unwrap_storage_state(data)
    return {
        "format": STATE_FORMAT,
        "version": STATE_VERSION,
        "data": normalized,
    }


def _is_raw_storage_state(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and isinstance(value.get("cookies"), list)
        and isinstance(value.get("origins"), list)
    )


def unwrap_storage_state(state: Any) -> dict[str, Any]:
    """Validate and clone a raw Playwright storage-state mapping or versioned envelope.

    Strings are always rejected so a state payload can never instruct Playwright
    to read an arbitrary file from disk.
    """
    if not isinstance(state, Mapping):
        raise E2EError("INVALID_ARGUMENT", "state must be a Playwright storage-state object")
    if "format" in state or "version" in state:
        if state.get("format") != STATE_FORMAT or state.get("version") != STATE_VERSION:
            raise E2EError(
                "INVALID_ARGUMENT",
                f"unsupported state format {state.get('format')!r}@{state.get('version')!r}",
            )
        payload = state.get("data")
        if not _is_raw_storage_state(payload):
            raise E2EError("INVALID_ARGUMENT", "state envelope data must be a storage-state object")
        return json.loads(canonical(dict(payload)))
    if not _is_raw_storage_state(state):
        raise E2EError("INVALID_ARGUMENT", "state must be a Playwright storage-state object")
    return json.loads(canonical(dict(state)))

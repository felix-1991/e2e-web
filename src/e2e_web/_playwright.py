"""Deadline adapters for synchronous Playwright calls without a public timeout."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from functools import cache
import inspect
import time
from typing import Any

from playwright._impl._sync_base import SyncBase
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api._generated import mapping

from .errors import E2EError, StepTimeout


def _bounded_playwright(obj: Any, method: str, *args: Any, end: float, **kwargs: Any) -> Any:
    return _call(obj, method, args, kwargs, end=end, mutating=False)


def dispose_handle(handle: Any, *, end: float) -> None:
    """Release an operation's handle without hiding its result or extending its deadline."""
    with suppress(PlaywrightError, StepTimeout):
        _bounded_playwright(handle, "dispose", end=end)


def _call(
    obj: Any, method: str, args: tuple[Any, ...], kwargs: dict[str, Any], *, end: float, mutating: bool,
) -> Any:
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise StepTimeout("STEP_TIMEOUT", f"{method} deadline elapsed")
    if not isinstance(obj, SyncBase):
        return getattr(obj, method)(*args, **kwargs)

    async def run() -> Any:
        positional = [mapping.to_impl(arg) for arg in args]
        operation = getattr(obj._impl_obj, method)(*positional, **mapping.to_impl(kwargs))
        return await asyncio.wait_for(operation, timeout=remaining)

    try:
        return mapping.from_maybe_impl(obj._sync(run()))
    except TimeoutError:
        if mutating:
            raise E2EError("ACTION_MAY_HAVE_COMMITTED", f"{method} timed out after input was sent") from None
        raise StepTimeout("STEP_TIMEOUT", f"{method} deadline elapsed") from None


def dispatch_input(obj: Any, method: str, *args: Any, end: float, **kwargs: Any) -> None:
    """Bound input dispatch without treating a lost acknowledgement as safe to retry."""
    if not isinstance(obj, SyncBase):
        _call(obj, method, args, kwargs, end=end, mutating=True)
        return
    signature = _input_signature(type(obj), method)
    options = signature.bind(obj, *args, **kwargs)
    options.apply_defaults()
    arguments = dict(options.arguments)
    arguments.pop("self")
    _call(obj, method, (), arguments, end=end, mutating=True)


def replace_keyboard_text(keyboard: Any, value: str, *, end: float) -> None:
    """Replace focused text, preserving dispatch uncertainty after the first key."""
    dispatch_input(keyboard, "press", "ControlOrMeta+A", end=end)
    try:
        dispatch_input(keyboard, "press", "Delete", end=end)
        dispatch_input(keyboard, "type", value, end=end)
    except StepTimeout:
        raise E2EError("ACTION_MAY_HAVE_COMMITTED", "timed out during keyboard text replacement") from None


@cache
def _input_signature(kind: type, method: str) -> inspect.Signature:
    return inspect.signature(getattr(kind, method))

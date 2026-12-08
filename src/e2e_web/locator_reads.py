"""Read values from tracked locators without returning secure fields."""

from __future__ import annotations

import time
from typing import Any

from .errors import E2EError
from .semantics import SECURE_FIELD_SELECTOR


_READ = """(el, {kind, name, secureSelector}) => {
    const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
    if (el.matches(secureSelector) || semantic?.isSecureField?.(el)) return {secure: true};
    if (kind === 'attribute') return {value: el.getAttribute(name)};
    if (kind === 'text') {
        const style = getComputedStyle(el);
        const raw = style.display === 'none' ? (el.textContent ?? '') : (el.innerText ?? el.textContent ?? '');
        return {value: raw.replace(/\\s+/g, ' ').trim()};
    }
    if (kind === 'values') {
        if (!el.matches('select[multiple]')) return {unsupported: true};
        return {value: Array.from(el.selectedOptions, option => option.value)};
    }
    if (el.matches('input,textarea,select,option')) return {value: el.value};
    if (el.isContentEditable) {
        const rendered = (el.innerText ?? '').replace(/\\uFEFF/g, '');
        const text = (el.textContent ?? '').replace(/\\uFEFF/g, '');
        return {value: text === '' || (rendered === '\\n' && !text.trim()) ? '' : rendered};
    }
    const role = semantic?.describe ? semantic.describe(el).role : (el.getAttribute('role') || '');
    if (['textbox', 'searchbox', 'combobox', 'spinbutton', 'slider', 'listbox', 'option'].includes(role)) {
        const info = semantic?.describe ? semantic.describe(el) : null;
        if (info && typeof info.value === 'string') return {value: info.value};
        return {value: el.getAttribute('aria-valuetext') ?? el.getAttribute('aria-valuenow') ?? ''};
    }
    return {unsupported: true};
}"""
_READ_ALL = f"(elements, options) => elements.map(el => ({_READ})(el, options))"
NO_INPUT_VALUE = object()


def _options(kind: str, name: str | None) -> dict[str, Any]:
    return {"kind": kind, "name": name, "secureSelector": SECURE_FIELD_SELECTOR}


def _value(result: dict[str, Any], *, allow_missing_value: bool = False) -> Any:
    if result.get("secure"):
        raise E2EError("POLICY_DENIED", "cannot read or assert the text, value, or attributes of a secure field")
    if result.get("unsupported"):
        if allow_missing_value:
            return NO_INPUT_VALUE
        raise E2EError("ACTION_FAILED", "the located element has no input value")
    return result["value"]


def read_locator(locator: Any, kind: str, *, name: str | None = None, timeout: float) -> str | None:
    return _value(locator.evaluate(_READ, _options(kind, name), timeout=max(1, timeout * 1000)))


def read_locator_list(
    locator: Any, kind: str, *, name: str | None = None, timeout: float, allow_missing_value: bool = False,
) -> list[Any]:
    from .browser import _bounded_playwright

    results = _bounded_playwright(
        locator, "evaluate_all", _READ_ALL, _options(kind, name), end=time.monotonic() + timeout,
    )
    return [_value(result, allow_missing_value=allow_missing_value) for result in results]

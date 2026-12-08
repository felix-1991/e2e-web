"""Assertion samples for values, roles, accessible names, visibility, counts, and states read through locators."""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any

from . import semantics
from .errors import E2EError
from .locator_reads import NO_INPUT_VALUE, read_locator_list

_SEMANTIC_PROBE = """(elements, {kind, initSource}) => {
    const key = Symbol.for('e2e.web.semantic.v1');
    if (!globalThis[key] && initSource) {
        (0, eval)(initSource);
    }
    const semantic = globalThis[key];
    return elements.map(el => {
        if (kind === 'attached') return true;
        if (kind === 'visible') {
            if (semantic?.renderedVisible) return Boolean(semantic.renderedVisible(el));
            if (semantic?.visible) return Boolean(semantic.visible(el));
            const style = getComputedStyle(el);
            const rect = el.getBoundingClientRect();
            return style.display !== 'none' && style.visibility === 'visible' && (rect.width > 0 || rect.height > 0);
        }
        if (kind === 'focused') {
            if (semantic?.describe) {
                if (!semantic.describe(el).focused) return false;
                let host = el.getRootNode?.()?.host ?? null;
                while (host) {
                    const root = host.getRootNode?.();
                    if (!root || root.activeElement !== host) return false;
                    host = root.host ?? null;
                }
                return true;
            }
            if (el.shadowRoot?.activeElement) return false;
            let cur = el;
            while (cur) {
                const root = cur.getRootNode?.();
                if (!root || root.activeElement !== cur) return false;
                cur = root.host ?? null;
            }
            return true;
        }
        if (semantic?.describe) {
            const info = semantic.describe(el);
            if (kind === 'role') return info.role ?? null;
            if (kind === 'name') return info.name ?? '';
            if (kind === 'disabled') return Boolean(info.disabled);
            if (kind === 'selected') return Boolean(info.selected);
            if (kind === 'expanded') return info.expanded === true;
            if (kind === 'checked') {
                const state = semantic.checkState ? semantic.checkState(el) : null;
                const checkable = state ? state.checkable : (
                    el.matches?.('input[type=checkbox i],input[type=radio i]') || el.hasAttribute?.('aria-checked')
                );
                const roleCheckable = ['checkbox','radio','switch','menuitemcheckbox','menuitemradio','option','treeitem'].includes(info.role);
                return (checkable || roleCheckable) ? Boolean(info.checked) : null;
            }
        }
        if (kind === 'role') return el.getAttribute('role') || el.tagName.toLowerCase();
        if (kind === 'name') return (el.getAttribute('aria-label') || el.textContent || '').replace(/\\s+/g, ' ').trim();
        if (kind === 'disabled') return el.matches?.(':disabled') || el.getAttribute('aria-disabled') === 'true';
        if (kind === 'selected') return el.matches('option') ? el.selected : el.getAttribute('aria-selected') === 'true';
        if (kind === 'checked') {
            if (el.matches?.('input[type=checkbox i],input[type=radio i]')) return Boolean(el.checked);
            if (el.hasAttribute?.('aria-checked')) return el.getAttribute('aria-checked') === 'true';
            return null;
        }
        if (el.matches('details')) return el.open;
        if (el.matches('summary') && el.parentElement?.matches('details')) return el.parentElement.open;
        return el.getAttribute('aria-expanded') === 'true';
    });
}"""

_MISSING = object()
_ROLE_CANONICAL = {"img": "image"}

MATCHERS = {
    "to_have_text": "text",
    "to_contain_text": "text",
    "to_have_value": "value",
    "to_have_values": "values",
    "to_have_attribute": "attribute",
    "to_be_visible": "visible",
    "to_be_hidden": "visible",
    "to_be_attached": "attached",
    "to_be_enabled": "disabled",
    "to_be_disabled": "disabled",
    "to_be_checked": "checked",
    "to_be_selected": "selected",
    "to_be_expanded": "expanded",
    "to_be_focused": "focused",
    "to_have_role": "role",
    "to_have_accessible_name": "name",
    "to_have_count": "count",
}

_STATE_FLAGS = {
    "to_be_visible": "visible",
    "to_be_attached": "attached",
    "to_be_enabled": "enabled",
    "to_be_checked": "checked",
}
_CASE_MATCHERS = frozenset({
    "to_have_text", "to_contain_text", "to_have_accessible_name", "to_have_attribute",
    "to_have_values",
})
_SEMANTIC_KINDS = frozenset({"visible", "attached", "disabled", "checked", "selected", "expanded", "focused", "role", "name"})


def canonical_role(role: str) -> str:
    """Normalize role aliases (`img` -> `image`) to the canonical vocabulary."""
    return _ROLE_CANONICAL.get(role, role)


def _match(actual: str | None, expected: str | re.Pattern[str], *, contains: bool, ignore_case: bool | None) -> bool:
    if actual is None:
        return False
    if isinstance(expected, re.Pattern):
        pattern = expected
        if ignore_case is not None:
            flags = pattern.flags | re.I if ignore_case else pattern.flags & ~re.I
            pattern = re.compile(pattern.pattern, flags)
        return pattern.search(actual) is not None
    if ignore_case:
        actual, expected = actual.casefold(), expected.casefold()
    return expected in actual if contains else actual == expected


def _as_text(value: Any, *, normalize: bool) -> str | re.Pattern[str]:
    if isinstance(value, str):
        return " ".join(value.split()) if normalize else value
    if isinstance(value, re.Pattern) and isinstance(value.pattern, str):
        return value
    raise E2EError("INVALID_ARGUMENT", "expected a string or compiled text regex")


def _require_bool_flag(name: str, value: Any, default: bool) -> bool:
    if value is None:
        return default
    if type(value) is not bool:
        raise E2EError("INVALID_ARGUMENT", f"{name} must be a boolean")
    return value


def _parse_expected(
    matcher: str,
    kind: str,
    args: tuple[Any, ...],
    state_flags: dict[str, Any],
) -> tuple[Any, str | None]:
    if kind == "visible" and not args:
        flag = False if matcher == "to_be_hidden" else _require_bool_flag("visible", state_flags.get("visible"), True)
        return flag, None
    if kind == "attached" and not args:
        return _require_bool_flag("attached", state_flags.get("attached"), True), None
    if kind == "disabled" and not args:
        if matcher == "to_be_disabled":
            return True, None
        return not _require_bool_flag("enabled", state_flags.get("enabled"), True), None
    if kind == "checked" and not args:
        return _require_bool_flag("checked", state_flags.get("checked"), True), None
    if kind in {"selected", "expanded", "focused"} and not args:
        return True, None
    if kind == "count" and len(args) == 1:
        if type(args[0]) is not int or args[0] < 0:
            raise E2EError("INVALID_ARGUMENT", "to_have_count requires a non-negative integer")
        return args[0], None
    if kind == "role" and len(args) == 1:
        if not isinstance(args[0], str) or not args[0].strip():
            raise E2EError("INVALID_ARGUMENT", "to_have_role requires a non-empty role string")
        return canonical_role(args[0].strip()), None
    if kind == "name" and len(args) == 1:
        return _as_text(args[0], normalize=True), None
    if kind == "attribute" and len(args) in {1, 2}:
        attribute = args[0]
        if not isinstance(attribute, str) or not attribute.strip():
            raise E2EError("INVALID_ARGUMENT", "expected a non-empty attribute name")
        if len(args) == 1 or args[1] is None:
            return _MISSING, attribute
        return _as_text(args[1], normalize=True), attribute
    if kind in {"text", "value", "values"} and len(args) == 1:
        return LocatorMatch._text_expected(kind, args[0]), None
    raise E2EError("INVALID_ARGUMENT", f"invalid arguments for {matcher}")


@dataclass(frozen=True)
class LocatorMatch:
    kind: str
    expected: Any
    attribute: str | None
    contains: bool
    ignore_case: bool | None

    @classmethod
    def create(
        cls,
        matcher: str,
        args: tuple[Any, ...],
        *,
        ignore_case: bool | None,
        state_flags: dict[str, Any] | None = None,
    ) -> LocatorMatch:
        kind = MATCHERS[matcher]
        flags = state_flags or {}
        for name, value in flags.items():
            if value is not None and name != _STATE_FLAGS.get(matcher):
                raise E2EError("INVALID_ARGUMENT", f"{matcher} does not take {name}")
        if ignore_case is not None:
            if type(ignore_case) is not bool:
                raise E2EError("INVALID_ARGUMENT", "ignore_case must be a boolean")
            if matcher not in _CASE_MATCHERS or (kind == "attribute" and (len(args) == 1 or args[1] is None)):
                raise E2EError("INVALID_ARGUMENT", f"{matcher} does not take ignore_case for this assertion")
        expected, attribute = _parse_expected(matcher, kind, args, flags)
        return cls(kind, expected, attribute, matcher == "to_contain_text", ignore_case)

    @staticmethod
    def _text_expected(kind: str, expected: Any) -> Any:
        if isinstance(expected, (list, tuple)) and kind in {"text", "values"}:
            return tuple(_as_text(item, normalize=kind == "text") for item in expected)
        if kind == "values":
            raise E2EError("INVALID_ARGUMENT", "expected a list of selected values")
        return _as_text(expected, normalize=kind == "text")

    @property
    def description(self) -> str:
        if self.kind == "visible":
            return "visible" if self.expected else "hidden"
        if self.kind == "attached":
            return "attached" if self.expected else "detached"
        if self.kind == "disabled":
            return "disabled" if self.expected else "enabled"
        if self.kind == "checked":
            return "checked" if self.expected else "unchecked"
        if self.kind in {"selected", "expanded", "focused"}:
            return self.kind
        if self.kind == "count":
            return f"count {self.expected}"
        if self.expected is _MISSING:
            return f"attribute {self.attribute!r} to be present"
        if self.kind == "role":
            return f"role {self.expected!r}"
        if self.kind == "name":
            return f"accessible name {self.expected!r}"
        return f"{self.attribute or self.kind} {self.expected!r}"

    def sample(
        self,
        locator: Any,
        timeout: float,
        *,
        test_id_attribute: str = "data-testid",
        frame_hidden: bool = False,
    ) -> tuple[bool | None, str]:
        if self.kind == "count":
            from .browser import _bounded_playwright

            count = _bounded_playwright(locator, "count", end=time.monotonic() + timeout)
            return count == self.expected, f"count {count}"
        values = self._read(locator, timeout, test_id_attribute=test_id_attribute)
        if self.kind == "text" and isinstance(self.expected, tuple):
            return self._match_sequence(values), repr(values)
        if not values:
            if self.kind == "visible":
                return (self.expected is False), "no node"
            if self.kind == "attached":
                return (self.expected is False), "no node"
            return None, "no node"
        if len(values) != 1:
            raise E2EError("LOCATOR_AMBIGUOUS", "locator matched multiple elements")
        if frame_hidden and self.kind in {"visible", "focused"}:
            return self._evaluate_single(False)
        return self._evaluate_single(values[0])

    def _evaluate_single(self, value: Any) -> tuple[bool | None, str]:
        if value is NO_INPUT_VALUE:
            return None, "no input value"
        if self.kind == "visible":
            shown = value is True
            return shown is self.expected, "visible" if shown else "hidden"
        if self.kind == "attached":
            return self.expected is True, "attached"
        if self.kind == "disabled":
            disabled = value is True
            return disabled is self.expected, "disabled" if disabled else "enabled"
        if self.kind == "checked":
            if value is None:
                return None, "not checkable"
            checked = value is True
            return checked is self.expected, "checked" if checked else "unchecked"
        if self.kind == "values":
            return self._match_sequence(value), repr(value)
        if self.kind in {"selected", "expanded", "focused"}:
            return value is True, repr(value)
        if self.kind == "role":
            actual_role = canonical_role(value) if isinstance(value, str) else None
            return actual_role == self.expected, f"role {actual_role!r}"
        if self.kind == "name":
            normalized = " ".join(value.split()) if isinstance(value, str) else ""
            return self._match_one(normalized, self.expected), f"accessible name {normalized!r}"
        if self.expected is _MISSING:
            return value is not None, repr(value)
        if self.kind == "attribute" and value is not None:
            value = " ".join(value.split())
        return self._match_one(value, self.expected), repr(value)

    def _read(self, locator: Any, timeout: float, *, test_id_attribute: str) -> list[Any]:
        from .browser import _bounded_playwright

        if self.kind in _SEMANTIC_KINDS:
            payload = {"kind": self.kind, "initSource": semantics.init_script(test_id_attribute)}
            return _bounded_playwright(
                locator, "evaluate_all", _SEMANTIC_PROBE, payload, end=time.monotonic() + timeout,
            )
        return read_locator_list(
            locator, self.kind, name=self.attribute, timeout=timeout, allow_missing_value=True,
        )

    def _match_one(self, actual: str | None, expected: str | re.Pattern[str]) -> bool:
        return _match(actual, expected, contains=self.contains, ignore_case=self.ignore_case)

    def _match_sequence(self, values: list[str]) -> bool:
        if self.contains:
            candidates = iter(values)
            return all(any(self._match_one(value, expected) for value in candidates) for expected in self.expected)
        return len(values) == len(self.expected) and all(
            self._match_one(value, expected) for value, expected in zip(values, self.expected)
        )

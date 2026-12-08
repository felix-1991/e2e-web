"""Key grammar parser and validator matching upstream engine contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
import unicodedata

from .errors import E2EError

KEY_MODIFIERS: tuple[str, ...] = ("Shift", "Control", "Alt", "Meta", "ControlOrMeta")
KEY_NAMES: tuple[str, ...] = (
    "Enter",
    "Escape",
    "Tab",
    "Backspace",
    "Delete",
    "Insert",
    "Space",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "F1",
    "F2",
    "F3",
    "F4",
    "F5",
    "F6",
    "F7",
    "F8",
    "F9",
    "F10",
    "F11",
    "F12",
)

_MODIFIER_SET = frozenset(KEY_MODIFIERS)
_NAME_SET = frozenset(KEY_NAMES)
_NON_PRINTABLE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


@dataclass(frozen=True)
class ParsedKey:
    """One parsed key specification: ordered modifiers plus a named key or single character."""

    modifiers: tuple[str, ...]
    kind: Literal["named", "char"]
    value: str


def is_key_modifier(value: Any) -> bool:
    """Return True when ``value`` is one of the supported key modifier names."""
    return isinstance(value, str) and value in _MODIFIER_SET


def _is_printable_char(text: str) -> bool:
    if len(text) != 1:
        return False
    return unicodedata.category(text) not in _NON_PRINTABLE_CATEGORIES


def parse_key(key: str) -> ParsedKey | None:
    """Parse a key string such as ``'Enter'``, ``'Control+a'``, or ``'Shift++'``.

    Returns ``None`` for unknown key names, repeated modifiers, bare modifiers,
    non-printable control characters, or multi-character strings.
    """
    if not isinstance(key, str) or not key:
        return None
    if key == "+":
        return ParsedKey(modifiers=(), kind="char", value="+")
    if key.endswith("+") and len(key) > 1:
        if key[-2] != "+":
            return None
        prefix = key[:-2]
        if not prefix:
            return None
        parts = [*prefix.split("+"), "+"]
    else:
        parts = key.split("+")
    last = parts.pop()
    if not last:
        return None
    modifiers: list[str] = []
    for part in parts:
        if part not in _MODIFIER_SET or part in modifiers:
            return None
        modifiers.append(part)
    if last in _NAME_SET:
        return ParsedKey(modifiers=tuple(modifiers), kind="named", value=last)
    if _is_printable_char(last):
        return ParsedKey(modifiers=tuple(modifiers), kind="char", value=last)
    return None


def require_key(key: Any, *, allow_bare_modifier: bool = False) -> str:
    """Validate a key specification, raising ``INVALID_ARGUMENT`` when invalid."""
    if allow_bare_modifier and is_key_modifier(key):
        return key
    if isinstance(key, str) and parse_key(key) is not None:
        return key
    modifiers = ", ".join(KEY_MODIFIERS)
    names = ", ".join(KEY_NAMES)
    raise E2EError(
        "INVALID_ARGUMENT",
        f"press key {key!r} is not a valid key: use zero or more modifiers ({modifiers}) "
        f'and one key joined by "+", where the key is a single printable character or one of {names} '
        '(for example "Enter", "Control+a", "Shift+Tab")',
    )

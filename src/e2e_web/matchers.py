"""Asymmetric matchers and structural equality helpers for value and poll expectations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any

from .errors import E2EError

_MISSING = object()


class AsymmetricMatcher:
    """Protocol-style base class for stand-in matchers used inside value expectations."""

    def asymmetric_match(self, other: Any) -> bool:
        raise NotImplementedError

    def __str__(self) -> str:
        return self.__class__.__name__

    __repr__ = __str__


class _AnyMatcher(AsymmetricMatcher):
    def __init__(self, expected_type: type | tuple[type, ...]) -> None:
        if isinstance(expected_type, tuple):
            if not expected_type or not all(isinstance(item, type) for item in expected_type):
                raise E2EError("INVALID_ARGUMENT", "any_of requires a type or non-empty tuple of types")
            self._types = expected_type
        elif isinstance(expected_type, type):
            self._types = (expected_type,)
        else:
            raise E2EError("INVALID_ARGUMENT", "any_of requires a type or tuple of types")

    def asymmetric_match(self, other: Any) -> bool:
        if type(other) is bool and bool not in self._types:
            return False
        return isinstance(other, self._types)

    def __str__(self) -> str:
        names = " | ".join(cls.__name__ for cls in self._types)
        return f"Any<{names}>"


class _AnythingMatcher(AsymmetricMatcher):
    def asymmetric_match(self, other: Any) -> bool:
        return other is not None

    def __str__(self) -> str:
        return "Anything"


class _ObjectContainingMatcher(AsymmetricMatcher):
    def __init__(self, sample: Mapping[str, Any]) -> None:
        if not isinstance(sample, Mapping):
            raise E2EError("INVALID_ARGUMENT", "object_containing requires a mapping")
        self._sample = dict(sample)

    def asymmetric_match(self, other: Any) -> bool:
        if not isinstance(other, Mapping):
            return False
        return all(key in other and structural_equal(other[key], expected) for key, expected in self._sample.items())

    def __str__(self) -> str:
        return f"ObjectContaining({self._sample!r})"


class _ArrayContainingMatcher(AsymmetricMatcher):
    def __init__(self, sample: Sequence[Any]) -> None:
        if isinstance(sample, (str, bytes, bytearray)) or not isinstance(sample, Sequence):
            raise E2EError("INVALID_ARGUMENT", "array_containing requires a sequence")
        self._sample = tuple(sample)

    def asymmetric_match(self, other: Any) -> bool:
        if isinstance(other, (str, bytes, bytearray)) or not isinstance(other, Sequence):
            return False
        return all(any(structural_equal(candidate, expected) for candidate in other) for expected in self._sample)

    def __str__(self) -> str:
        return f"ArrayContaining({list(self._sample)!r})"


class _StringContainingMatcher(AsymmetricMatcher):
    def __init__(self, sample: str) -> None:
        if not isinstance(sample, str):
            raise E2EError("INVALID_ARGUMENT", "string_containing requires a string")
        self._sample = sample

    def asymmetric_match(self, other: Any) -> bool:
        return isinstance(other, str) and self._sample in other

    def __str__(self) -> str:
        return f"StringContaining({self._sample!r})"


class _StringMatchingMatcher(AsymmetricMatcher):
    def __init__(self, sample: str | re.Pattern[str]) -> None:
        if isinstance(sample, str):
            try:
                self._pattern = re.compile(sample)
            except re.error as exc:
                raise E2EError("INVALID_ARGUMENT", f"invalid regular expression: {exc}") from None
        elif isinstance(sample, re.Pattern) and isinstance(sample.pattern, str):
            self._pattern = sample
        else:
            raise E2EError("INVALID_ARGUMENT", "string_matching requires a string or compiled regex")

    def asymmetric_match(self, other: Any) -> bool:
        return isinstance(other, str) and self._pattern.search(other) is not None

    def __str__(self) -> str:
        return f"StringMatching({self._pattern.pattern!r})"


def any_of(expected_type: type | tuple[type, ...]) -> AsymmetricMatcher:
    """Match any instance of ``expected_type`` (excluding ``bool`` for ``int``)."""
    return _AnyMatcher(expected_type)


def anything() -> AsymmetricMatcher:
    """Match any value except ``None``."""
    return _AnythingMatcher()


def object_containing(sample: Mapping[str, Any]) -> AsymmetricMatcher:
    """Match a mapping containing every key/value pair of ``sample`` recursively."""
    return _ObjectContainingMatcher(sample)


def array_containing(sample: Sequence[Any]) -> AsymmetricMatcher:
    """Match a sequence containing every element of ``sample`` in any order."""
    return _ArrayContainingMatcher(sample)


def string_containing(sample: str) -> AsymmetricMatcher:
    """Match a string containing ``sample`` as a substring."""
    return _StringContainingMatcher(sample)


def string_matching(sample: str | re.Pattern[str]) -> AsymmetricMatcher:
    """Match a string tested true by ``sample``."""
    return _StringMatchingMatcher(sample)


def is_same_value(actual: Any, expected: Any) -> bool:
    """Strict value identity matching ``Object.is`` semantics (including NaN and bool/int separation)."""
    if isinstance(actual, float) and isinstance(expected, float) and math.isnan(actual) and math.isnan(expected):
        return True
    if type(actual) is bool or type(expected) is bool:
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        if actual == 0 and expected == 0:
            return math.copysign(1.0, float(actual)) == math.copysign(1.0, float(expected))
        return actual == expected
    if isinstance(actual, (str, bytes, tuple, frozenset)) and type(actual) is type(expected):
        return actual == expected
    return actual is expected


def structural_equal(actual: Any, expected: Any) -> bool:
    """Recursive structural equality supporting ``AsymmetricMatcher`` stand-ins."""
    if isinstance(expected, AsymmetricMatcher):
        return expected.asymmetric_match(actual)
    if isinstance(actual, float) and isinstance(expected, float) and math.isnan(actual) and math.isnan(expected):
        return True
    if type(actual) is bool or type(expected) is bool:
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, Mapping) and isinstance(expected, Mapping):
        if len(actual) != len(expected):
            return False
        return all(key in actual and structural_equal(actual[key], val) for key, val in expected.items())
    if (
        isinstance(actual, Sequence)
        and isinstance(expected, Sequence)
        and not isinstance(actual, (str, bytes, bytearray))
        and not isinstance(expected, (str, bytes, bytearray))
    ):
        if len(actual) != len(expected):
            return False
        return all(structural_equal(left, right) for left, right in zip(actual, expected, strict=True))
    if isinstance(actual, (set, frozenset)) and isinstance(expected, (set, frozenset)):
        if len(actual) != len(expected):
            return False
        return all(any(structural_equal(item, candidate) for candidate in actual) for item in expected)
    return actual == expected


def matches_object(actual: Any, expected: Any) -> bool:
    """Match every key of ``expected`` recursively against ``actual`` (allowing extra keys)."""
    if isinstance(expected, AsymmetricMatcher):
        return expected.asymmetric_match(actual)
    if isinstance(actual, Mapping) and isinstance(expected, Mapping):
        return all(key in actual and matches_object(actual[key], val) for key, val in expected.items())
    if (
        isinstance(actual, Sequence)
        and isinstance(expected, Sequence)
        and not isinstance(actual, (str, bytes, bytearray))
        and not isinstance(expected, (str, bytes, bytearray))
    ):
        if len(actual) != len(expected):
            return False
        return all(matches_object(left, right) for left, right in zip(actual, expected, strict=True))
    return structural_equal(actual, expected)


def parse_property_path(path: str | Sequence[str | int]) -> tuple[str | int, ...]:
    """Parse a dotted property path or explicit key/index sequence."""
    if isinstance(path, str):
        parts = tuple(part for part in path.split(".") if part != "")
        if not parts or path.startswith(".") or path.endswith(".") or ".." in path:
            raise E2EError("INVALID_ARGUMENT", f"invalid property path: {path!r}")
        return parts
    if isinstance(path, Sequence) and not isinstance(path, (bytes, bytearray)) and path:
        if any(not isinstance(part, (str, int)) or isinstance(part, bool) for part in path):
            raise E2EError("INVALID_ARGUMENT", "property path segments must be strings or integers")
        return tuple(path)
    raise E2EError("INVALID_ARGUMENT", "to_have_property requires a dotted string or non-empty key sequence")


def read_property_path(value: Any, segments: tuple[str | int, ...]) -> tuple[bool, Any]:
    """Traverse mappings, sequences, or object attributes along ``segments``."""
    current = value
    for segment in segments:
        if isinstance(current, Mapping):
            if segment in current:
                current = current[segment]
                continue
            return False, _MISSING
        if isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            index = segment if isinstance(segment, int) else (int(segment) if segment.isdigit() else None)
            if index is not None and -len(current) <= index < len(current):
                current = current[index]
                continue
            return False, _MISSING
        if isinstance(segment, str) and hasattr(current, segment):
            current = getattr(current, segment)
            continue
        return False, _MISSING
    return True, current

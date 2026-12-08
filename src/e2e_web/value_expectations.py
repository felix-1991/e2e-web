"""Value expectations and generic polling expectations matching upstream core matchers."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence, Sized
import math
import re
from typing import Any

from ._utils import positive
from .errors import AssertionFailed, E2EError
from .matchers import (
    AsymmetricMatcher,
    is_same_value,
    matches_object,
    parse_property_path,
    read_property_path,
    structural_equal,
)
from .poll_samples import poll_assertion

_UNSET = object()
_FATAL_POLL_CODES = frozenset({"CANCELLED", "SESSION_CLOSED", "CONCURRENT_OPERATION", "INVALID_ARGUMENT"})


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _format_failure(matcher: str, detail: str, *, negated: bool, message: str | None) -> AssertionFailed:
    prefix = f"{message}: " if message else ""
    neg = "not." if negated else ""
    return AssertionFailed("ASSERTION_FAILED", f"{prefix}expect.{neg}{matcher} failed: {detail}")


def _check_contains(actual: Any, expected: Any) -> tuple[bool | None, str]:
    if isinstance(actual, str):
        if not isinstance(expected, str):
            return None, f"to_contain on a string requires a string, got {expected!r}"
        return expected in actual, f"string {actual!r} vs substring {expected!r}"
    if isinstance(actual, Mapping):
        matched = any(structural_equal(key, expected) for key in actual)
        return matched, f"mapping keys {list(actual.keys())!r} vs {expected!r}"
    if isinstance(actual, Iterable) and not isinstance(actual, (bytes, bytearray)):
        items = list(actual)
        matched = any(structural_equal(item, expected) for item in items)
        return matched, f"collection {items!r} vs {expected!r}"
    return None, f"to_contain requires a string or collection, got {actual!r}"


def _check_regex(actual: Any, pattern: str | re.Pattern[str]) -> tuple[bool | None, str]:
    if isinstance(pattern, str):
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise E2EError("INVALID_ARGUMENT", f"invalid regular expression: {exc}") from None
    elif isinstance(pattern, re.Pattern) and isinstance(pattern.pattern, str):
        compiled = pattern
    else:
        raise E2EError("INVALID_ARGUMENT", "to_match requires a string or compiled regex")
    if not isinstance(actual, str):
        return None, f"to_match requires a string, got {actual!r}"
    return compiled.search(actual) is not None, f"string {actual!r} vs /{compiled.pattern}/"


def _check_close_to(actual: Any, expected: float, digits: int) -> tuple[bool | None, str]:
    if not _is_number(expected):
        raise E2EError("INVALID_ARGUMENT", f"to_be_close_to expected must be a number, got {expected!r}")
    if type(digits) is not int or digits < 0:
        raise E2EError("INVALID_ARGUMENT", f"to_be_close_to digits must be a non-negative integer, got {digits!r}")
    if not _is_number(actual):
        return None, f"to_be_close_to requires a number, got {actual!r}"
    if math.isinf(actual) and math.isinf(expected):
        return actual == expected, f"{actual!r} vs {expected!r}"
    if math.isnan(actual) or math.isnan(expected):
        return False, f"{actual!r} vs {expected!r}"
    tolerance = (10.0 ** (-digits)) / 2.0
    return abs(float(actual) - float(expected)) < tolerance, f"{actual!r} vs {expected!r} (digits={digits})"


def _check_number_order(
    actual: Any,
    expected: float,
    comparator: Callable[[float, float], bool],
    relation: str,
) -> tuple[bool | None, str]:
    if not _is_number(expected) or math.isnan(expected):
        raise E2EError("INVALID_ARGUMENT", f"expected bound must be a valid number, got {expected!r}")
    if not _is_number(actual) or math.isnan(actual):
        return None, f"numeric comparison ({relation}) requires a valid number, got {actual!r}"
    return comparator(float(actual), float(expected)), f"{actual!r} vs {relation} {expected!r}"


def _check_property(actual: Any, path: str | Sequence[str | int], expected: Any) -> tuple[bool, str]:
    segments = parse_property_path(path)
    found, value = read_property_path(actual, segments)
    if not found:
        return False, f"property {path!r} not found on {actual!r}"
    if expected is _UNSET:
        return True, f"property {path!r} exists with value {value!r}"
    return structural_equal(value, expected), f"property {path!r} value {value!r} vs {expected!r}"


def _run_schema(actual: Any, validator: Any) -> tuple[bool, Any, str]:
    if isinstance(validator, Mapping):
        from jsonschema import Draft202012Validator, SchemaError, ValidationError

        try:
            Draft202012Validator.check_schema(validator)
            Draft202012Validator(validator).validate(actual)
            return True, actual, ""
        except SchemaError as exc:
            raise E2EError("INVALID_ARGUMENT", f"invalid JSON schema: {exc.message}") from None
        except ValidationError as exc:
            return False, actual, exc.message
    model_validate = getattr(validator, "model_validate", None)
    if callable(model_validate):
        try:
            return True, model_validate(actual), ""
        except Exception as exc:
            return False, actual, str(exc)
    if callable(validator):
        try:
            return True, validator(actual), ""
        except Exception as exc:
            return False, actual, str(exc)
    raise E2EError(
        "INVALID_ARGUMENT",
        "to_match_schema requires a JSON schema dict, callable validator, or schema with model_validate",
    )


class ValueExpectation:
    """Synchronous value assertions with soft-failure recording and negation."""

    def __init__(
        self,
        session: Any,
        actual: Any,
        *,
        soft: bool = False,
        negated: bool = False,
        message: str | None = None,
    ) -> None:
        self._session = session
        self._actual = actual
        self._soft = soft
        self._negated = negated
        self._message = message

    @property
    def not_(self) -> ValueExpectation:
        return ValueExpectation(
            self._session,
            self._actual,
            soft=self._soft,
            negated=not self._negated,
            message=self._message,
        )

    def _fail_direct(self, matcher: str, detail: str) -> None:
        error = _format_failure(matcher, detail, negated=self._negated, message=self._message)
        if self._soft and self._session._soft_failures.keep(error):
            return
        raise error

    def _finish(self, matcher: str, matched: bool | None, detail: str) -> None:
        if matched is None:
            self._fail_direct(matcher, detail)
            return
        passed = (not matched) if self._negated else matched
        if passed:
            self._session._confirm()
            return
        self._fail_direct(matcher, detail)

    def to_be(self, expected: Any) -> None:
        self._finish("to_be", is_same_value(self._actual, expected), f"expected {expected!r}, observed {self._actual!r}")

    def to_equal(self, expected: Any) -> None:
        self._finish("to_equal", structural_equal(self._actual, expected), f"expected {expected!r}, observed {self._actual!r}")

    def to_match_object(self, expected: Mapping[str, Any] | Sequence[Any]) -> None:
        is_seq = lambda v: isinstance(v, Sequence) and not isinstance(v, (str, bytes, bytearray))
        if not (isinstance(expected, Mapping) or is_seq(expected)):
            raise E2EError("INVALID_ARGUMENT", f"to_match_object requires a mapping or sequence, got {expected!r}")
        if not (isinstance(self._actual, Mapping) or is_seq(self._actual)):
            self._fail_direct("to_match_object", f"to_match_object requires a mapping or sequence, got {self._actual!r}")
            return
        self._finish("to_match_object", matches_object(self._actual, expected), f"expected object matching {expected!r}, observed {self._actual!r}")

    def to_be_truthy(self) -> None:
        self._finish("to_be_truthy", bool(self._actual), f"observed {self._actual!r}")

    def to_be_falsy(self) -> None:
        self._finish("to_be_falsy", not bool(self._actual), f"observed {self._actual!r}")

    def to_be_none(self) -> None:
        self._finish("to_be_none", self._actual is None, f"observed {self._actual!r}")

    to_be_null = to_be_none
    to_be_undefined = to_be_none

    def to_be_defined(self) -> None:
        self._finish("to_be_defined", self._actual is not None, f"observed {self._actual!r}")

    def to_have_length(self, expected: int) -> None:
        if type(expected) is not int or expected < 0:
            raise E2EError("INVALID_ARGUMENT", f"to_have_length requires a non-negative integer, got {expected!r}")
        if not isinstance(self._actual, Sized):
            self._fail_direct("to_have_length", f"to_have_length requires a sized value, got {self._actual!r}")
            return
        actual_len = len(self._actual)
        self._finish("to_have_length", actual_len == expected, f"expected length {expected}, observed {actual_len}")

    def to_have_property(self, path: str | Sequence[str | int], expected: Any = _UNSET) -> None:
        matched, detail = _check_property(self._actual, path, expected)
        self._finish("to_have_property", matched, detail)

    def to_contain(self, expected: Any) -> None:
        matched, detail = _check_contains(self._actual, expected)
        self._finish("to_contain", matched, detail)

    def to_match(self, pattern: str | re.Pattern[str]) -> None:
        matched, detail = _check_regex(self._actual, pattern)
        self._finish("to_match", matched, detail)

    def to_be_greater_than(self, expected: float) -> None:
        matched, detail = _check_number_order(self._actual, expected, lambda a, b: a > b, "greater than")
        self._finish("to_be_greater_than", matched, detail)

    def to_be_greater_than_or_equal(self, expected: float) -> None:
        matched, detail = _check_number_order(self._actual, expected, lambda a, b: a >= b, "greater than or equal to")
        self._finish("to_be_greater_than_or_equal", matched, detail)

    def to_be_less_than(self, expected: float) -> None:
        matched, detail = _check_number_order(self._actual, expected, lambda a, b: a < b, "less than")
        self._finish("to_be_less_than", matched, detail)

    def to_be_less_than_or_equal(self, expected: float) -> None:
        matched, detail = _check_number_order(self._actual, expected, lambda a, b: a <= b, "less than or equal to")
        self._finish("to_be_less_than_or_equal", matched, detail)

    def to_be_close_to(self, expected: float, digits: int = 2) -> None:
        matched, detail = _check_close_to(self._actual, expected, digits)
        self._finish("to_be_close_to", matched, detail)

    def to_match_schema(self, validator: Any) -> Any:
        matched, parsed, err = _run_schema(self._actual, validator)
        self._finish("to_match_schema", matched, err or f"value {self._actual!r} matched schema")
        return parsed if (matched and not self._negated) else None

    def to_satisfy(self, predicate: Callable[[Any], Any], *, label: str = "to_satisfy") -> None:
        if not callable(predicate):
            raise E2EError("INVALID_ARGUMENT", "to_satisfy requires a callable predicate")
        self._finish(label, bool(predicate(self._actual)), f"observed {self._actual!r}")


class PollExpectation:
    """Polls an arbitrary synchronous probe until a value matcher succeeds or times out."""

    def __init__(
        self,
        session: Any,
        probe: Callable[[], Any],
        *,
        timeout: float = 5.0,
        interval: float = 0.1,
        soft: bool = False,
        negated: bool = False,
        message: str | None = None,
    ) -> None:
        if not callable(probe):
            raise E2EError("INVALID_ARGUMENT", "expect_poll requires a callable probe")
        positive(timeout, "assertion timeout")
        positive(interval, "poll interval")
        self._session = session
        self._probe = probe
        self._timeout = timeout
        self._interval = interval
        self._soft = soft
        self._negated = negated
        self._message = message

    @property
    def not_(self) -> PollExpectation:
        return PollExpectation(
            self._session,
            self._probe,
            timeout=self._timeout,
            interval=self._interval,
            soft=self._soft,
            negated=not self._negated,
            message=self._message,
        )

    def _run_poll(self, label: str, predicate: Callable[[Any], bool | None]) -> Any:
        last_value: list[Any] = []

        def sample(_deadline: Any) -> tuple[bool | None, str]:
            try:
                value = self._probe()
            except E2EError as exc:
                if exc.code in _FATAL_POLL_CODES:
                    raise
                return None, f"probe error: {exc}"
            except Exception as exc:
                return None, f"probe error: {exc}"
            last_value[:] = [value]
            verdict = predicate(value)
            if verdict is None:
                return None, f"value {value!r}"
            return bool(verdict), f"value {value!r}"

        def record_or_raise(sess: Any, err: AssertionFailed, is_soft: bool) -> None:
            if is_soft and sess._soft_failures.keep(err):
                return
            raise err

        poll_assertion(
            self._session,
            api=label,
            expected_label=label,
            timeout=self._timeout,
            interval=self._interval,
            negated=self._negated,
            soft=self._soft,
            sample=sample,
            record_or_raise=record_or_raise,
            hold_step=False,
            message=self._message,
            negation_grace=0.0,
        )
        return last_value[0] if last_value else None

    def to_be(self, expected: Any) -> None:
        self._run_poll(f"to_be({expected!r})", lambda value: is_same_value(value, expected))

    def to_equal(self, expected: Any) -> None:
        self._run_poll(f"to_equal({expected!r})", lambda value: structural_equal(value, expected))

    def to_match_object(self, expected: Mapping[str, Any] | Sequence[Any]) -> None:
        is_seq = lambda v: isinstance(v, Sequence) and not isinstance(v, (str, bytes, bytearray))
        if not (isinstance(expected, Mapping) or is_seq(expected)):
            raise E2EError("INVALID_ARGUMENT", f"to_match_object requires a mapping or sequence, got {expected!r}")
        self._run_poll(
            f"to_match_object({expected!r})",
            lambda value: matches_object(value, expected) if (isinstance(value, Mapping) or is_seq(value)) else None,
        )

    def to_be_truthy(self) -> None:
        self._run_poll("to_be_truthy()", bool)

    def to_be_falsy(self) -> None:
        self._run_poll("to_be_falsy()", lambda value: not bool(value))

    def to_be_none(self) -> None:
        self._run_poll("to_be_none()", lambda value: value is None)

    to_be_null = to_be_none
    to_be_undefined = to_be_none

    def to_be_defined(self) -> None:
        self._run_poll("to_be_defined()", lambda value: value is not None)

    def to_have_length(self, expected: int) -> None:
        if type(expected) is not int or expected < 0:
            raise E2EError("INVALID_ARGUMENT", f"to_have_length requires a non-negative integer, got {expected!r}")
        self._run_poll(
            f"to_have_length({expected})",
            lambda value: (len(value) == expected) if isinstance(value, Sized) else None,
        )

    def to_have_property(self, path: str | Sequence[str | int], expected: Any = _UNSET) -> None:
        parse_property_path(path)
        label = f"to_have_property({path!r})" if expected is _UNSET else f"to_have_property({path!r}, {expected!r})"
        self._run_poll(label, lambda value: _check_property(value, path, expected)[0])

    def to_contain(self, item: Any) -> None:
        self._run_poll(f"to_contain({item!r})", lambda value: _check_contains(value, item)[0])

    def to_match(self, pattern: str | re.Pattern[str]) -> None:
        _check_regex("", pattern)
        desc = pattern.pattern if isinstance(pattern, re.Pattern) else pattern
        self._run_poll(f"to_match({desc!r})", lambda value: _check_regex(value, pattern)[0])

    def to_be_greater_than(self, expected: float) -> None:
        _check_number_order(0, expected, lambda a, b: a > b, "greater than")
        self._run_poll(
            f"to_be_greater_than({expected!r})",
            lambda value: _check_number_order(value, expected, lambda a, b: a > b, "greater than")[0],
        )

    def to_be_greater_than_or_equal(self, expected: float) -> None:
        _check_number_order(0, expected, lambda a, b: a >= b, "greater than or equal to")
        self._run_poll(
            f"to_be_greater_than_or_equal({expected!r})",
            lambda value: _check_number_order(value, expected, lambda a, b: a >= b, "greater than or equal to")[0],
        )

    def to_be_less_than(self, expected: float) -> None:
        _check_number_order(0, expected, lambda a, b: a < b, "less than")
        self._run_poll(
            f"to_be_less_than({expected!r})",
            lambda value: _check_number_order(value, expected, lambda a, b: a < b, "less than")[0],
        )

    def to_be_less_than_or_equal(self, expected: float) -> None:
        _check_number_order(0, expected, lambda a, b: a <= b, "less than or equal to")
        self._run_poll(
            f"to_be_less_than_or_equal({expected!r})",
            lambda value: _check_number_order(value, expected, lambda a, b: a <= b, "less than or equal to")[0],
        )

    def to_be_close_to(self, expected: float, digits: int = 2) -> None:
        _check_close_to(0, expected, digits)
        self._run_poll(
            f"to_be_close_to({expected!r}, digits={digits})",
            lambda value: _check_close_to(value, expected, digits)[0],
        )

    def to_match_schema(self, validator: Any) -> Any:
        if (
            not isinstance(validator, Mapping)
            and not callable(validator)
            and not callable(getattr(validator, "model_validate", None))
        ):
            raise E2EError(
                "INVALID_ARGUMENT",
                "to_match_schema requires a JSON schema dict, callable validator, or schema with model_validate",
            )
        if isinstance(validator, Mapping):
            from jsonschema import Draft202012Validator, SchemaError

            try:
                Draft202012Validator.check_schema(validator)
            except SchemaError as exc:
                raise E2EError("INVALID_ARGUMENT", f"invalid JSON schema: {exc.message}") from None
        parsed_box: list[Any] = []

        def check(value: Any) -> bool:
            ok, parsed, _ = _run_schema(value, validator)
            if ok:
                parsed_box[:] = [parsed]
            return ok

        self._run_poll("to_match_schema", check)
        return None if self._negated else (parsed_box[0] if parsed_box else None)

    def to_satisfy(self, predicate: Callable[[Any], Any], *, label: str = "to_satisfy") -> None:
        if not callable(predicate):
            raise E2EError("INVALID_ARGUMENT", "to_satisfy requires a callable predicate")
        self._run_poll(label, lambda value: bool(predicate(value)))

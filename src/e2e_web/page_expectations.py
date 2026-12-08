"""Soft failure collector and page/URL/title/class polling helpers for VerifiedExpectation."""

from __future__ import annotations

import re
import time
from typing import Any

from ._utils import positive
from .errors import AssertionFailed, E2EError
from .locator_expectations import LocatorMatch
from .url_policy import resolve_expected_url, url_matches, validate_url_expectation
from .web_locator import WebLocator


class SoftFailureCollector:
    """Accumulates soft assertion failures until explicitly flushed or session close."""

    def __init__(self) -> None:
        self._failures: list[AssertionFailed] = []
        self._open = True

    @property
    def count(self) -> int:
        return len(self._failures)

    def keep(self, error: AssertionFailed) -> bool:
        """Record a soft failure while open; return False once closed."""
        if not self._open:
            return False
        self._failures.append(error)
        return True

    def flush(self) -> AssertionFailed | None:
        """Return a combined AssertionFailed for accumulated failures without closing."""
        if not self._failures:
            return None
        failures = list(self._failures)
        self._failures.clear()
        return self._combine(failures)

    def close(self) -> AssertionFailed | None:
        """Close collection and return the combined AssertionFailed, if any."""
        self._open = False
        return self.flush()

    @staticmethod
    def _combine(failures: list[AssertionFailed]) -> AssertionFailed:
        count = len(failures)
        noun = "assertion" if count == 1 else "assertions"
        lines = [f"{count} soft {noun} failed"]
        for index, failure in enumerate(failures, start=1):
            detail = str(failure).replace("\n", "\n   ")
            lines.append(f"{index}. {detail}")
        return AssertionFailed("ASSERTION_FAILED", "\n".join(lines))


def record_or_raise(session: Any, error: AssertionFailed, *, soft: bool) -> None:
    if soft and session._soft_failures.keep(error):
        return
    raise error


def normalize_timeout(default_timeout: float, override: float | None) -> float:
    effective = default_timeout if override is None else override
    positive(effective, "assertion timeout")
    return effective


def matches_text_value(actual: str, expected: str | re.Pattern[str]) -> bool:
    normalized = " ".join(actual.split())
    if isinstance(expected, re.Pattern):
        return expected.search(normalized) is not None
    if isinstance(expected, str):
        return normalized == " ".join(expected.split())
    raise E2EError("INVALID_ARGUMENT", "expected text must be a string or compiled regular expression")


def describe_expected_url(expected: str | re.Pattern[str], base_url: str | None) -> str:
    if isinstance(expected, re.Pattern):
        return repr(expected.pattern)
    try:
        return resolve_expected_url(expected, base_url)
    except E2EError:
        return expected


def prefix_message(message: str | None, text: str) -> str:
    return f"{message}: {text}" if message else text


def poll_url_expectation(
    expectation: Any,
    expected: str | re.Pattern[str],
    *,
    ignore_case: bool | None,
    timeout: float | None,
    interval: float,
    negated: bool,
) -> None:
    """Poll the active page URL using canonical URL normalization."""
    if not expectation._is_page_target():
        raise E2EError("INVALID_ARGUMENT", "to_have_url requires a Page or WebSession target")
    validate_url_expectation(expected)
    if ignore_case is not None and not isinstance(ignore_case, bool):
        raise E2EError("INVALID_ARGUMENT", "ignore_case must be a boolean")
    effective_timeout = normalize_timeout(expectation._timeout, timeout)
    positive(interval, "poll interval")
    base_url = expectation._base_url()
    suffix = " (ignoring case)" if ignore_case else ""
    label = f"URL {describe_expected_url(expected, base_url)}{suffix}"

    def sample(deadline: Any) -> tuple[bool, str]:
        current = expectation._session._read_browser(deadline, lambda _left: expectation._resolve_target().url)
        return url_matches(current, expected, base_url=base_url, ignore_case=ignore_case), f"URL {current}"

    expectation._poll(
        api="to_have_url",
        expected_label=label,
        timeout=effective_timeout,
        interval=interval,
        negated=negated,
        sample=sample,
    )


def poll_title_expectation(
    expectation: Any,
    expected: str | re.Pattern[str],
    *,
    timeout: float | None,
    interval: float,
    negated: bool,
) -> None:
    """Poll the active page document title against an exact string or regex."""
    if not expectation._is_page_target():
        raise E2EError("INVALID_ARGUMENT", "to_have_title requires a Page or WebSession target")
    matches_text_value("", expected)
    effective_timeout = normalize_timeout(expectation._timeout, timeout)
    positive(interval, "poll interval")
    label = f"title {expected.pattern!r}" if isinstance(expected, re.Pattern) else f"title {expected!r}"

    def sample(deadline: Any) -> tuple[bool, str]:
        from .browser import read_page_title

        title = expectation._session._read_browser(
            deadline,
            lambda left: read_page_title(expectation._resolve_target(), left),
        )
        return matches_text_value(title, expected), f"title {title!r}"

    expectation._poll(
        api="to_have_title",
        expected_label=label,
        timeout=effective_timeout,
        interval=interval,
        negated=negated,
        sample=sample,
    )


def poll_class_expectation(
    expectation: Any,
    locator: Any,
    pattern: Any,
    *,
    timeout: float | None,
    interval: float,
    negated: bool,
) -> None:
    """Poll an element's whitespace-normalized ``class`` attribute."""
    if not callable(getattr(locator, "get_attribute", None)) or not callable(getattr(locator, "count", None)):
        raise E2EError("INVALID_ARGUMENT", "to_have_class requires a Playwright Locator target")
    matches_text_value("", pattern)
    effective_timeout = normalize_timeout(expectation._timeout, timeout)
    positive(interval, "poll interval")
    label = f"class {pattern.pattern!r}" if isinstance(pattern, re.Pattern) else f"class {pattern!r}"

    if isinstance(locator, WebLocator):
        if locator._session is not expectation._session:
            raise E2EError("INVALID_ARGUMENT", "the locator must belong to the assertion's Web session")
        condition = LocatorMatch.create("to_have_attribute", ("class", pattern), ignore_case=None)

        def sample_tracked(deadline: Any) -> tuple[bool | None, str]:
            matched, observed = expectation._session._read_browser(
                deadline,
                lambda left: locator._sample(condition, expectation._session.engine, left),
            )
            return matched, ("no class attribute" if observed == "None" else observed)

        expectation._poll(
            api="to_have_class", expected_label=label, timeout=effective_timeout, interval=interval,
            negated=negated, sample=sample_tracked,
        )
        return

    def sample_raw(deadline: Any) -> tuple[bool | None, str]:
        def read(left: float) -> tuple[bool, str | None]:
            from .browser import _bounded_playwright

            end = time.monotonic() + left
            target = expectation._resolve_target(locator, end=end)
            if _bounded_playwright(target, "count", end=end) == 0:
                return False, None
            return True, target.get_attribute("class", timeout=max(1, (end - time.monotonic()) * 1000))

        found, value = expectation._session._read_browser(deadline, read)
        if not found:
            return None, "no node"
        if value is None:
            return False, "no class attribute"
        normalized = " ".join(value.split())
        return matches_text_value(normalized, pattern), f"class {value!r}"

    expectation._poll(
        api="to_have_class", expected_label=label, timeout=effective_timeout, interval=interval,
        negated=negated, sample=sample_raw,
    )

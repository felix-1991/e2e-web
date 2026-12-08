"""Verified Playwright matchers, browser-level assertions, soft failures, and visual baselines."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urlsplit

from ._utils import positive
from .errors import AssertionFailed, E2EError
from .locator_expectations import MATCHERS, LocatorMatch
from .page_expectations import (
    SoftFailureCollector,
    describe_expected_url as _describe_expected_url,
    matches_text_value as _matches_text_value,
    normalize_timeout as _normalize_timeout,
    poll_class_expectation,
    poll_title_expectation,
    poll_url_expectation,
    prefix_message as _prefix_message,
    record_or_raise as _record_or_raise,
)
from .poll_samples import NEGATION_GRACE, poll_assertion
from .screenshot_expectations import run_screenshot_expectation
from .value_expectations import PollExpectation, ValueExpectation
from .visual_baselines import VisualComparison, compare_png_bytes, compare_png_with_diff
from .web_locator import WebLocator
from .web_screen import WebScreen

_UNSET = object()

__all__ = [
    "SoftFailureCollector",
    "VerifiedExpectation",
    "PollExpectation",
    "ValueExpectation",
    "VisualComparison",
    "compare_png_bytes",
    "compare_png_with_diff",
]


class VerifiedExpectation:
    """Playwright auto-waiting matchers, browser-level assertions, and screenshot baselines."""

    def __init__(
        self,
        session: Any,
        target: Any = None,
        *,
        timeout: float = 5.0,
        soft: bool = False,
        negated: bool = False,
        message: str | None = None,
        negation_grace: float = NEGATION_GRACE,
    ) -> None:
        positive(timeout, "assertion timeout")
        if isinstance(negation_grace, bool) or not isinstance(negation_grace, (int, float)) or negation_grace < 0:
            raise E2EError("INVALID_ARGUMENT", "negation_grace must be a non-negative number of seconds")
        self._session = session
        self._target = session if target is None else target
        self._timeout = timeout
        self._soft = soft
        self._negated = negated
        self._message = message
        self._negation_grace = float(negation_grace)
        if isinstance(target, WebLocator) and target._session is not session:
            raise E2EError("INVALID_ARGUMENT", "the locator must belong to the assertion's Web session")

    def _resolve_target(self, target: Any = _UNSET, *, end: float | None = None) -> Any:
        if target is _UNSET:
            target = self._target
        if target is self._session or target is self._session.screen:
            return self._session.page
        if isinstance(target, WebLocator):
            engine = self._session._require_browser("expect")
            if target._session is not self._session:
                raise E2EError("INVALID_ARGUMENT", "the locator must belong to the assertion's Web session")
            bounded_end = time.monotonic() + self._timeout if end is None else end
            return target._resolve(engine, end=bounded_end)
        return target

    @property
    def not_(self) -> VerifiedExpectation:
        """Return a negated view of this expectation."""
        return VerifiedExpectation(
            self._session,
            self._target,
            timeout=self._timeout,
            soft=self._soft,
            negated=not self._negated,
            message=self._message,
            negation_grace=self._negation_grace,
        )

    def _is_scoped_screen(self) -> bool:
        return isinstance(self._target, WebScreen) and not isinstance(self._target, WebLocator) and not self._target._root

    def _is_page_target(self) -> bool:
        target = self._target
        if target is self._session or target is self._session.screen:
            return True
        return callable(getattr(target, "title", None)) and hasattr(target, "url")

    def _base_url(self) -> str | None:
        from .browser import BrowserEngine

        engine = self._session.engine
        if isinstance(engine, BrowserEngine) and engine.base_url and urlsplit(engine.base_url).scheme in {"http", "https"}:
            return engine.base_url
        return getattr(self._resolve_target(), "url", None)

    def _poll(
        self,
        *,
        api: str,
        expected_label: str,
        timeout: float,
        interval: float | None,
        negated: bool,
        sample: Callable[[Any], tuple[bool | None, str]],
    ) -> None:
        poll_assertion(
            self._session,
            api=api,
            expected_label=expected_label,
            timeout=timeout,
            interval=interval,
            negated=negated,
            soft=self._soft,
            sample=sample,
            record_or_raise=lambda sess, err, is_soft: _record_or_raise(sess, err, soft=is_soft),
            hold_step=True,
            message=self._message,
            negation_grace=self._negation_grace,
        )

    def to_have_url(
        self,
        expected: str | re.Pattern[str],
        *,
        ignore_case: bool | None = None,
        timeout: float | None = None,
        interval: float = 0.05,
        _negated: bool | None = None,
    ) -> None:
        """Poll the page URL using canonical URL normalization (no glob wildcards)."""
        poll_url_expectation(
            self,
            expected,
            ignore_case=ignore_case,
            timeout=timeout,
            interval=interval,
            negated=self._negated if _negated is None else _negated,
        )

    def not_to_have_url(
        self,
        expected: str | re.Pattern[str],
        *,
        ignore_case: bool | None = None,
        timeout: float | None = None,
        interval: float = 0.05,
    ) -> None:
        self.to_have_url(expected, ignore_case=ignore_case, timeout=timeout, interval=interval, _negated=not self._negated)

    def to_have_title(
        self,
        expected: str | re.Pattern[str],
        *,
        timeout: float | None = None,
        interval: float = 0.05,
        _negated: bool | None = None,
    ) -> None:
        """Poll the active page title against an exact string or regex."""
        poll_title_expectation(
            self,
            expected,
            timeout=timeout,
            interval=interval,
            negated=self._negated if _negated is None else _negated,
        )

    def not_to_have_title(
        self,
        expected: str | re.Pattern[str],
        *,
        timeout: float | None = None,
        interval: float = 0.05,
    ) -> None:
        self.to_have_title(expected, timeout=timeout, interval=interval, _negated=not self._negated)

    def to_have_class(
        self,
        expected_or_target: Any,
        expected: Any = _UNSET,
        *,
        timeout: float | None = None,
        interval: float = 0.05,
        _negated: bool | None = None,
    ) -> None:
        """Poll an element's whitespace-normalized ``class`` attribute."""
        locator, pattern = (self._target, expected_or_target) if expected is _UNSET else (expected_or_target, expected)
        poll_class_expectation(
            self,
            locator,
            pattern,
            timeout=timeout,
            interval=interval,
            negated=self._negated if _negated is None else _negated,
        )

    def not_to_have_class(
        self,
        expected_or_target: Any,
        expected: Any = _UNSET,
        *,
        timeout: float | None = None,
        interval: float = 0.05,
    ) -> None:
        self.to_have_class(expected_or_target, expected, timeout=timeout, interval=interval, _negated=not self._negated)

    def to_have_role(self, role: str, *, timeout: float | None = None, _negated: bool | None = None) -> None:
        """Poll the target locator's canonical semantic role (``img`` aliases ``image``)."""
        if self._is_page_target():
            raise E2EError("INVALID_ARGUMENT", "to_have_role requires a locator target")
        negated = self._negated if _negated is None else _negated
        self._run_tracked_matcher("to_have_role", (role,), timeout=timeout, ignore_case=None, negated=negated)

    def not_to_have_role(self, role: str, *, timeout: float | None = None) -> None:
        self.to_have_role(role, timeout=timeout, _negated=not self._negated)

    def to_have_accessible_name(
        self,
        expected: str | re.Pattern[str],
        *,
        ignore_case: bool | None = None,
        timeout: float | None = None,
        _negated: bool | None = None,
    ) -> None:
        """Poll the target locator's computed accessible name."""
        if self._is_page_target():
            raise E2EError("INVALID_ARGUMENT", "to_have_accessible_name requires a locator target")
        negated = self._negated if _negated is None else _negated
        self._run_tracked_matcher(
            "to_have_accessible_name", (expected,), timeout=timeout, ignore_case=ignore_case, negated=negated,
        )

    def not_to_have_accessible_name(
        self,
        expected: str | re.Pattern[str],
        *,
        ignore_case: bool | None = None,
        timeout: float | None = None,
    ) -> None:
        self.to_have_accessible_name(expected, ignore_case=ignore_case, timeout=timeout, _negated=not self._negated)

    def to_be_focused(self, *, timeout: float | None = None, _negated: bool | None = None) -> None:
        """Poll whether the target locator currently holds focus (piercing open/closed shadow roots)."""
        if self._is_page_target():
            raise E2EError("INVALID_ARGUMENT", "to_be_focused requires a locator target")
        negated = self._negated if _negated is None else _negated
        self._run_tracked_matcher("to_be_focused", (), timeout=timeout, ignore_case=None, negated=negated)

    def not_to_be_focused(self, *, timeout: float | None = None) -> None:
        self.to_be_focused(timeout=timeout, _negated=not self._negated)

    def to_have_screenshot(
        self,
        baseline_path: str | Path,
        *,
        timeout: float | None = None,
        max_diff_ratio: float | None = None,
        max_diff_pixel_ratio: float | None = None,
        pixel_tolerance: int = 0,
        max_diff_pixels: int | None = None,
        threshold: float | None = None,
        diff_path: str | Path | None = None,
        mask: Sequence[Any] | None = None,
        mask_color: str = "#ff00ff",
        update: bool = False,
        create_missing: bool = False,
        interval: float = 0.1,
        _negated: bool | None = None,
    ) -> None:
        """Compare the target's screenshot against a PNG baseline with optional locator masking."""
        if self._is_scoped_screen():
            raise E2EError(
                "INVALID_ARGUMENT",
                "to_have_screenshot compares the whole screen or one locator; call it on session.screen or a locator inside the frame",
            )
        if max_diff_ratio is not None and max_diff_pixel_ratio is not None and max_diff_ratio != max_diff_pixel_ratio:
            raise E2EError("INVALID_ARGUMENT", "pass either max_diff_ratio or max_diff_pixel_ratio, not conflicting values")
        effective_ratio = max_diff_pixel_ratio if max_diff_ratio is None else max_diff_ratio
        run_screenshot_expectation(
            self._session,
            lambda end: self._resolve_target(end=end),
            baseline_path,
            timeout=_normalize_timeout(self._timeout, timeout),
            max_diff_ratio=effective_ratio,
            pixel_tolerance=pixel_tolerance,
            max_diff_pixels=max_diff_pixels,
            threshold=threshold,
            diff_path=diff_path,
            mask=mask,
            mask_color=mask_color,
            viewport_subject=isinstance(self._target, WebLocator),
            update=update,
            create_missing=create_missing,
            interval=interval,
            negated=self._negated if _negated is None else _negated,
            soft=self._soft,
            message=self._message,
            negation_grace=self._negation_grace,
            record_or_raise=lambda sess, err, is_soft: _record_or_raise(sess, err, soft=is_soft),
        )

    def not_to_have_screenshot(
        self,
        baseline_path: str | Path,
        *,
        timeout: float | None = None,
        max_diff_ratio: float | None = None,
        max_diff_pixel_ratio: float | None = None,
        pixel_tolerance: int = 0,
        max_diff_pixels: int | None = None,
        threshold: float | None = None,
        mask: Sequence[Any] | None = None,
        mask_color: str = "#ff00ff",
        interval: float = 0.1,
    ) -> None:
        self.to_have_screenshot(
            baseline_path,
            timeout=timeout,
            max_diff_ratio=max_diff_ratio,
            max_diff_pixel_ratio=max_diff_pixel_ratio,
            pixel_tolerance=pixel_tolerance,
            max_diff_pixels=max_diff_pixels,
            threshold=threshold,
            mask=mask,
            mask_color=mask_color,
            interval=interval,
            _negated=not self._negated,
        )

    def _resolve_playwright_matcher_name(self, name: str) -> str:
        if not self._negated:
            return name
        if name.startswith("not_to_"):
            return name.removeprefix("not_")
        return f"not_{name}"

    def __getattr__(self, name: str):
        if not name.startswith(("to_", "not_to_")):
            raise AttributeError(name)
        resolved_name = self._resolve_playwright_matcher_name(name)
        matcher = resolved_name.removeprefix("not_")
        if isinstance(self._target, WebLocator) and matcher in MATCHERS:
            return self._tracked_matcher(matcher, negated=resolved_name.startswith("not_"))
        return self._playwright_matcher(name, resolved_name)

    def _playwright_matcher(self, original_name: str, resolved_name: str):
        from playwright.sync_api import LocatorAssertions, PageAssertions, expect

        matchers = PageAssertions if self._is_page_target() else LocatorAssertions
        if not hasattr(matchers, resolved_name):
            raise AttributeError(original_name)

        def check(*args: Any, **kwargs: Any) -> None:
            raw_timeout = kwargs.pop("timeout", None)
            effective_timeout = _normalize_timeout(self._timeout, raw_timeout)
            requested_ms = effective_timeout * 1000
            try:
                with self._session._step("verify", resolved_name, effective_timeout) as (_, deadline):
                    def run(left: float) -> None:
                        end = time.monotonic() + left
                        method = getattr(expect(self._resolve_target(end=end)), resolved_name)
                        left_ms = max(1, (end - time.monotonic()) * 1000)
                        method(*args, timeout=min(requested_ms, left_ms), **kwargs)

                    try:
                        self._session._read_browser(deadline, run)
                    except AssertionError as exc:
                        detail = str(exc).strip()
                        base = f"{resolved_name}: {detail}" if detail else resolved_name
                        raise AssertionFailed("ASSERTION_FAILED", _prefix_message(self._message, base)) from None
                    deadline.remaining()
                    self._session._confirm()
            except AssertionFailed as exc:
                _record_or_raise(self._session, exc, soft=self._soft)

        return check

    def _run_tracked_matcher(
        self,
        matcher: str,
        args: tuple[Any, ...],
        *,
        timeout: float | None,
        ignore_case: bool | None,
        negated: bool,
        state_flags: dict[str, Any] | None = None,
    ) -> None:
        condition = LocatorMatch.create(matcher, args, ignore_case=ignore_case, state_flags=state_flags)
        test_id_attr = getattr(self._session.engine, "test_id_attribute", "data-testid")

        def read(left: float) -> tuple[bool | None, str]:
            if isinstance(self._target, WebLocator):
                return self._target._sample(condition, self._session.engine, left)
            return condition.sample(self._resolve_target(), left, test_id_attribute=test_id_attr)

        def sample(deadline: Any) -> tuple[bool | None, str]:
            try:
                return self._session._read_browser(deadline, read)
            except E2EError as exc:
                if exc.code == "LOCATOR_AMBIGUOUS" and self._message:
                    detail = str(exc).removeprefix(f"{exc.code}: ")
                    raise E2EError("LOCATOR_AMBIGUOUS", _prefix_message(self._message, detail)) from None
                raise

        self._poll(
            api=matcher,
            expected_label=condition.description,
            timeout=_normalize_timeout(self._timeout, timeout),
            interval=None,
            negated=negated,
            sample=sample,
        )

    def _tracked_matcher(self, matcher: str, *, negated: bool):
        def check(
            *args: Any,
            timeout: float | None = None,
            ignore_case: bool | None = None,
            visible: bool | None = None,
            attached: bool | None = None,
            enabled: bool | None = None,
            checked: bool | None = None,
        ) -> None:
            flags = {"visible": visible, "attached": attached, "enabled": enabled, "checked": checked}
            self._run_tracked_matcher(
                matcher, args, timeout=timeout, ignore_case=ignore_case, negated=negated, state_flags=flags,
            )

        return check

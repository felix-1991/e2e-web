"""Visual screenshot baseline assertions with locator masking, stability polling, and diff artifacts."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import os
from pathlib import Path
import time
from typing import Any

from ._utils import positive
from .errors import AssertionFailed, E2EError
from .poll_samples import SampleHistory, run_poll_loop
from .screenshot_capture import make_screenshot_capture, validate_mask_locators
from .visual_baselines import (
    VisualComparison,
    compare_png_with_diff,
    replace_baseline,
    save_visual_diff_artifacts,
    validate_png_bytes,
    validate_tolerance,
)


def _record_missing_baseline(
    session: Any,
    path: Path,
    *,
    capture_fn: Callable[[Any], bytes | None],
    deadline: Any,
    message: str | None,
) -> None:
    actual = None
    try:
        actual = capture_fn(deadline)
    except Exception:
        pass
    if actual is not None:
        saved = save_visual_diff_artifacts(session.artifacts_dir, path.stem, actual=actual)
        if saved:
            session._event("visual_diff", time.monotonic(), baseline=str(path), artifacts=saved)
    prefix = f"{message}: " if message else ""
    raise AssertionFailed(
        "ASSERTION_FAILED",
        f"{prefix}screenshot baseline not found: {path} (pass update=True to create it)",
    )


def _save_unsettled_artifacts(session: Any, path: Path, last_pair: list[bytes]) -> None:
    if len(last_pair) != 2 or session.artifacts_dir is None:
        return
    diff_res = compare_png_with_diff(last_pair[1], last_pair[0], render_diff=True)
    saved = save_visual_diff_artifacts(
        session.artifacts_dir, f"{path.stem}.unsettled",
        actual=last_pair[1], expected=last_pair[0], diff_png=diff_res.diff_png,
    )
    if saved:
        session._event("visual_diff", time.monotonic(), baseline=str(path), artifacts=saved)


def _update_baseline_stable(
    session: Any,
    path: Path,
    *,
    label: str,
    timeout: float,
    interval: float,
    capture_fn: Callable[[Any], bytes | None],
    message: str | None,
    soft: bool,
    record_or_raise: Callable[[Any, AssertionFailed, bool], None],
    fail_for_review: bool = False,
) -> None:
    previous: bytes | None = None
    last_pair: list[bytes] = []

    def stable_sample(deadline: Any) -> tuple[bool | None, str]:
        nonlocal previous
        current = capture_fn(deadline)
        if current is None:
            previous = None
            return None, "no visible screenshot target"
        if previous is None:
            matched, detail = False, "one screenshot captured"
        else:
            last_pair[:] = [previous, current]
            result = compare_png_with_diff(current, previous, render_diff=False)
            matched, detail = result.matched, result.detail
        previous = current
        return matched, detail

    try:
        with session._step("verify", label, timeout) as (_, deadline):
            try:
                run_poll_loop(
                    session, step_label=label, expected_label="two stable screenshots",
                    deadline=deadline, interval=interval, negated=False,
                    sample=stable_sample, message=message,
                )
            except AssertionFailed:
                _save_unsettled_artifacts(session, path, last_pair)
                raise
            deadline.remaining()
            assert previous is not None
            replace_baseline(path, previous)
            resolved = path.resolve()
            session._written_baselines.add(resolved)
            if fail_for_review:
                unreviewed = getattr(session, "_unreviewed_baselines", None)
                if unreviewed is not None:
                    unreviewed.add(resolved)
                prefix = f"{message}: " if message else ""
                raise AssertionFailed(
                    "ASSERTION_FAILED",
                    f"{prefix}no stored screenshot at {path}; wrote this run's there for review and re-run",
                )
            session._confirm()
    except AssertionFailed as exc:
        record_or_raise(session, exc, soft)


def _check_unreviewed_baseline(
    session: Any,
    path: Path,
    *,
    negated: bool,
    update: bool,
    message: str | None,
    soft: bool,
    record_or_raise: Callable[[Any, AssertionFailed, bool], None],
) -> bool:
    unreviewed = getattr(session, "_unreviewed_baselines", ())
    if path.exists() and (negated or not update) and path.resolve() in unreviewed:
        prefix = f"{message}: " if message else ""
        err = AssertionFailed(
            "ASSERTION_FAILED",
            f"{prefix}{path} was written earlier in this run and is not reviewed yet; review it and re-run",
        )
        record_or_raise(session, err, soft)
        return True
    return False


def run_screenshot_expectation(
    session: Any,
    resolve_target: Callable[[float], Any],
    baseline_path: str | Path,
    *,
    timeout: float,
    max_diff_ratio: float | None,
    pixel_tolerance: int,
    max_diff_pixels: int | None,
    threshold: float | None,
    diff_path: str | Path | None,
    mask: Sequence[Any] | None,
    mask_color: str,
    viewport_subject: bool,
    update: bool,
    create_missing: bool = False,
    interval: float,
    negated: bool,
    soft: bool,
    message: str | None,
    negation_grace: float,
    record_or_raise: Callable[[Any, AssertionFailed, bool], None],
) -> None:
    """Compare a Page or Locator screenshot against a PNG baseline with optional masking and diff artifacts."""
    positive(interval, "screenshot poll interval")
    validate_tolerance(max_diff_ratio, pixel_tolerance, max_diff_pixels, threshold=threshold)
    mask_locators, mask_rgb = validate_mask_locators(session, mask, mask_color)
    path = Path(baseline_path)
    label = f"to_have_screenshot({path.name})"
    if update and negated:
        raise E2EError("INVALID_ARGUMENT", "update=True cannot be combined with a negated screenshot assertion")
    if create_missing and negated:
        raise E2EError("INVALID_ARGUMENT", "create_missing=True cannot be combined with a negated screenshot assertion")
    if _check_unreviewed_baseline(
        session, path, negated=negated, update=update, message=message, soft=soft, record_or_raise=record_or_raise,
    ):
        return
    capture_fn = make_screenshot_capture(
        session, resolve_target, viewport_subject=viewport_subject, mask_locators=mask_locators, mask_rgb=mask_rgb,
    )
    compare = lambda actual, expected, *, render_diff=False: compare_png_with_diff(
        actual, expected, max_diff_ratio=max_diff_ratio, pixel_tolerance=pixel_tolerance,
        max_diff_pixels=max_diff_pixels, threshold=threshold, render_diff=render_diff,
    )
    if update or (not path.exists() and create_missing and not os.environ.get("CI")):
        _update_baseline_stable(
            session, path, label=label, timeout=timeout, interval=interval, capture_fn=capture_fn,
            message=message, soft=soft, record_or_raise=record_or_raise,
            fail_for_review=(not update),
        )
        return
    if not path.exists():
        try:
            with session._step("verify", label, timeout) as (_, deadline):
                _record_missing_baseline(session, path, capture_fn=capture_fn, deadline=deadline, message=message)
        except AssertionFailed as exc:
            record_or_raise(session, exc, soft)
        return
    expected = path.read_bytes()
    validate_png_bytes(expected, path)
    _poll_against_baseline(
        session, path, expected=expected, label=label, timeout=timeout, interval=interval,
        negated=negated, soft=soft, capture_fn=capture_fn, compare=compare, diff_path=diff_path,
        message=message, negation_grace=negation_grace, record_or_raise=record_or_raise,
    )


def _poll_against_baseline(
    session: Any,
    path: Path,
    *,
    expected: bytes,
    label: str,
    timeout: float,
    interval: float,
    negated: bool,
    soft: bool,
    capture_fn: Callable[[Any], bytes | None],
    compare: Callable[..., VisualComparison],
    diff_path: str | Path | None,
    message: str | None,
    negation_grace: float,
    record_or_raise: Callable[[Any, AssertionFailed, bool], None],
) -> None:
    last_actual: list[bytes] = []

    def sample(deadline: Any) -> tuple[bool | None, str]:
        captured = capture_fn(deadline)
        if captured is None:
            return None, "no visible screenshot target"
        last_actual[:] = [captured]
        result = compare(captured, expected, render_diff=False)
        return result.matched, result.detail

    step_label = f"not.{label}" if negated else label
    history = SampleHistory(step_label, redact=session._ledger.redact_cut)
    try:
        with session._step("verify", step_label, timeout, check_exit_deadline=False) as (_, deadline):
            status = "failed"
            try:
                run_poll_loop(
                    session, step_label=step_label, expected_label=f"screenshot matching {path.name}",
                    deadline=deadline, interval=interval, negated=negated, sample=sample,
                    history=history, message=message, negation_grace=negation_grace,
                )
                status = "passed"
                session._confirm()
            except AssertionFailed as exc:
                if not negated and last_actual:
                    diff_result = compare(last_actual[0], expected, render_diff=True)
                    saved = save_visual_diff_artifacts(
                        session.artifacts_dir, path.stem, actual=last_actual[0],
                        expected=expected, diff_png=diff_result.diff_png, diff_path=diff_path,
                    )
                    if saved:
                        session._event("visual_diff", time.monotonic(), baseline=str(path), artifacts=saved)
                raise exc
            finally:
                history.emit(session, status)
    except AssertionFailed as exc:
        record_or_raise(session, exc, soft)

"""Regression tests for visual tolerance and baseline writes without a browser."""

from unittest.mock import Mock

import pytest

from e2e_web import AssertionFailed, CacheConfig, E2EError, WebSession
from e2e_web.image import _encode
from e2e_web.visual_baselines import compare_png_bytes
from test_contract import Engine


def test_pixel_count_and_ratio_limits_both_apply():
    original = _encode(bytearray([0, 0, 0, 0, 0, 0]), 2, 1, 3)
    changed = _encode(bytearray([1, 0, 0, 0, 0, 0]), 2, 1, 3)
    assert compare_png_bytes(changed, original, max_diff_pixels=1)[0]
    assert compare_png_bytes(changed, original, pixel_tolerance=1)[0]
    assert not compare_png_bytes(changed, original, max_diff_pixels=1, max_diff_ratio=0.3)[0]
    assert not compare_png_bytes(changed, original, max_diff_pixels=0, max_diff_ratio=1)[0]
    opaque_rgba = _encode(bytearray([0, 0, 0, 255, 0, 0, 0, 255]), 2, 1, 4)
    assert compare_png_bytes(opaque_rgba, original)[0]


def test_baseline_update_waits_for_stability_and_preserves_old_file_on_failure(tmp_path):
    old = _encode(bytearray([0, 0, 0]), 1, 1, 3)
    new = _encode(bytearray([255, 255, 255]), 1, 1, 3)
    baseline = tmp_path / "stable.png"
    baseline.write_bytes(old)
    target = Mock()
    target.screenshot.side_effect = [new, old, new, new]
    with WebSession(Engine(), name="baseline", app_identity="app", cache=CacheConfig(mode="off")) as session:
        expectation = session.expect(target)
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            expectation.to_have_screenshot(baseline, update=True, max_diff_pixels=-1)
        target.screenshot.assert_not_called()

        expectation.to_have_screenshot(baseline, update=True, interval=0.01)
        assert target.screenshot.call_count == 4
        assert baseline.read_bytes() == new

        target.screenshot.side_effect = lambda **_: old if target.screenshot.call_count % 2 else new
        with pytest.raises(AssertionFailed, match="two stable screenshots"):
            expectation.to_have_screenshot(baseline, update=True, max_diff_pixels=1, timeout=0.06, interval=0.01)
        assert baseline.read_bytes() == new

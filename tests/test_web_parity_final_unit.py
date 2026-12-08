"""Unit tests for final Web parity additions: matchers, value/poll assertions, masking, viewport, and validation."""

from __future__ import annotations

from pathlib import Path
import re
from unittest.mock import Mock

import pytest

from e2e_web import (
    AssertionFailed,
    CacheConfig,
    E2EError,
    Web,
    WebSession,
    any_of,
    anything,
    array_containing,
    object_containing,
    string_containing,
    string_matching,
)
from e2e_web.browser import BrowserEngine
from e2e_web.image import _encode
from e2e_web.sdk_config import UNSET_VIEWPORT, build_context_options, validate_persistent_constraints, validate_viewport_option
from e2e_web.visual_baselines import compare_png_bytes, fill_png_boxes, parse_hex_color
from test_contract import Engine


def _session() -> WebSession:
    return WebSession(Engine(), name="parity-final", app_identity="app", cache=CacheConfig(mode="off"))


def test_asymmetric_matchers_and_value_expectations():
    with _session() as session:
        payload = {
            "id": 42,
            "name": "Ada Lovelace",
            "active": True,
            "score": 98.504,
            "tags": ["math", "engine", "web"],
            "meta": {"city": "London", "rank": 1},
            "empty": None,
        }
        session.expect_value(payload).to_equal(
            {
                "id": any_of(int),
                "name": string_containing("Lovelace"),
                "active": any_of(bool),
                "score": any_of((int, float)),
                "tags": array_containing(["web", "math"]),
                "meta": object_containing({"city": string_matching(r"^Lon")}),
                "empty": None,
            }
        )
        # bool must not match any_of(int)
        session.expect_value({"flag": True}).not_.to_equal({"flag": any_of(int)})
        session.expect_value(payload).to_match_object({"id": 42, "meta": {"city": "London"}})
        session.expect_value(payload).to_have_property("meta.city", "London")
        session.expect_value(payload).to_have_property(["tags", 1], "engine")
        session.expect_value(payload).not_.to_have_property("meta.missing")
        session.expect_value(payload["tags"]).to_have_length(3)
        session.expect_value(payload["tags"]).to_contain("web")
        session.expect_value(payload["name"]).to_contain("Ada")
        session.expect_value(payload["name"]).to_match(r"Ada\s+Lovelace")
        session.expect_value(payload["empty"]).to_be_none()
        session.expect_value(payload["empty"]).to_be_null()
        session.expect_value(payload["id"]).to_be_defined()
        session.expect_value(payload["id"]).to_be(42)
        session.expect_value(float("nan")).to_be(float("nan"))
        session.expect_value(True).not_.to_be(1)
        session.expect_value(payload["id"]).to_be_greater_than(40)
        session.expect_value(payload["id"]).to_be_greater_than_or_equal(42)
        session.expect_value(payload["id"]).to_be_less_than(50)
        session.expect_value(payload["id"]).to_be_less_than_or_equal(42)
        session.expect_value(payload["score"]).to_be_close_to(98.50, digits=2)

        parsed = session.expect_value({"count": "7"}).to_match_schema(lambda raw: int(raw["count"]))
        assert parsed == 7

        class _FakeModel:
            @staticmethod
            def model_validate(raw):
                if "ok" not in raw:
                    raise ValueError("missing ok")
                return raw["ok"]

        assert session.expect_value({"ok": True}).to_match_schema(_FakeModel) is True

        with pytest.raises(AssertionFailed, match="checkout total: expect.to_be_close_to"):
            session.expect_value(10.5, message="checkout total").to_be_close_to(11.0, digits=2)


def test_soft_value_expectations_collect_failures():
    with _session() as session:
        session.expect_soft_value(1, message="first").to_be(2)
        session.expect_soft_value([1, 2], message="second").to_have_length(5)
        with pytest.raises(AssertionFailed) as exc_info:
            session.assert_no_soft_errors()
        text = str(exc_info.value)
        assert "2 soft assertions failed" in text
        assert "first:" in text and "second:" in text


def test_poll_expectation_extended_matchers_and_message():
    with _session() as session:
        counter = {"n": 0}

        def next_state():
            counter["n"] += 1
            return {"step": counter["n"], "items": list(range(counter["n"])), "ratio": 0.501 * counter["n"]}

        session.expect_poll(next_state, timeout=0.5, interval=0.01).to_match_object({"step": 3})
        session.expect_poll(lambda: {"a": {"b": [10, 20]}}, timeout=0.2, interval=0.01).to_have_property("a.b.1", 20)
        session.expect_poll(lambda: "abc", timeout=0.2, interval=0.01).to_have_length(3)
        session.expect_poll(lambda: 4.999, timeout=0.2, interval=0.01).to_be_close_to(5.0, digits=2)
        session.expect_poll(lambda: 10, timeout=0.2, interval=0.01).to_be_greater_than(9)
        session.expect_poll(lambda: 10, timeout=0.2, interval=0.01).to_be_less_than_or_equal(10)
        session.expect_poll(lambda: None, timeout=0.2, interval=0.01).to_be_none()
        session.expect_poll(lambda: 1, timeout=0.2, interval=0.01).to_be_defined()
        assert session.expect_poll(lambda: "42", timeout=0.2, interval=0.01).to_match_schema(int) == 42

        with pytest.raises(AssertionFailed, match="order sync: expect.to_equal"):
            session.expect_poll(lambda: "pending", timeout=0.06, interval=0.01, message="order sync").to_equal("paid")


def test_negation_grace_requires_continuous_truth():
    fake_page = Mock(url="https://app.example/a")
    fake_page.is_closed = Mock(return_value=False)
    fake_page.wait_for_timeout = Mock(return_value=None)
    fake_page.context = Mock(pages=[fake_page], browser=None)
    urls = iter(["https://app.example/a", "https://app.example/a", "https://app.example/target", "https://app.example/target"])
    type(fake_page).url = property(lambda self: next(urls, "https://app.example/target"))

    engine = BrowserEngine(fake_page, base_url="https://app.example")
    with WebSession(engine, name="grace", app_identity="app", cache=CacheConfig(mode="off")) as session:
        # Initially not /target, then flips to /target within the grace window -> MUST FAIL!
        with pytest.raises(AssertionFailed, match="URL"):
            session.expect(negation_grace=0.15).not_.to_have_url("/target", timeout=0.18, interval=0.02)


def test_parse_hex_color_and_fill_png_boxes():
    assert parse_hex_color("#ff00ff") == (255, 0, 255)
    assert parse_hex_color("#0A1b2C") == (10, 27, 44)
    for bad in ("ff00ff", "#fff", "#12345g", 123):
        with pytest.raises(E2EError, match="mask_color"):
            parse_hex_color(bad)  # type: ignore[arg-type]

    # Two 4x2 images that differ only at pixels (2..3, 0..1)
    img_a = _encode(bytearray([10, 20, 30] * 8), 4, 2, 3)
    raw_b = bytearray([10, 20, 30] * 8)
    for row in range(2):
        for col in (2, 3):
            idx = (row * 4 + col) * 3
            raw_b[idx : idx + 3] = bytes([200, 50, 90])
    img_b = _encode(raw_b, 4, 2, 3)
    assert not compare_png_bytes(img_a, img_b)[0]

    mask_box = [{"x": 2, "y": 0, "width": 2, "height": 2}]
    masked_a = fill_png_boxes(img_a, mask_box, (255, 0, 255))
    masked_b = fill_png_boxes(img_b, mask_box, (255, 0, 255))
    assert compare_png_bytes(masked_a, masked_b)[0]


def test_viewport_option_and_conflict_validation():
    assert validate_viewport_option(UNSET_VIEWPORT) is UNSET_VIEWPORT
    assert validate_viewport_option(None) is None
    assert validate_viewport_option((1024, 768)) == {"width": 1024, "height": 768}
    assert validate_viewport_option({"width": 800, "height": 600}) == {"width": 800, "height": 600}

    for invalid in ((100, 600), (800, 5000), (True, 600), {"width": 800}, "800x600"):
        with pytest.raises(E2EError, match="viewport"):
            validate_viewport_option(invalid)

    opts = build_context_options(
        context_options={}, protected=None, user_agent=None, locale=None, timezone_id=None,
        media={}, storage_state=None, viewport=None,
    )
    assert opts == {"no_viewport": True}

    with pytest.raises(E2EError, match="viewport"):
        build_context_options(
            context_options={"viewport": {"width": 800, "height": 600}}, protected=None,
            user_agent=None, locale=None, timezone_id=None, media={}, storage_state=None, viewport=None,
        )
    with pytest.raises(E2EError, match="viewport"):
        build_context_options(
            context_options={"no_viewport": True}, protected=None,
            user_agent=None, locale=None, timezone_id=None, media={}, storage_state=None,
            viewport={"width": 800, "height": 600},
        )
    # Persistent CDP allows viewport (applied per page via set_viewport_size),
    # while still rejecting context-creation-only options like locale.
    validate_persistent_constraints(
        scoped_provider=False, has_active_sessions=False, context_options=None, headers=None,
        basic_auth=None, user_agent=None, locale=None, timezone_id=None, storage_state=None,
        viewport={"width": 800, "height": 600},
    )


def test_role_filter_and_set_input_files_validation():
    fake_page = Mock(url="https://app.example/")
    fake_page.context = Mock(pages=[fake_page], browser=None)
    engine = BrowserEngine(fake_page, base_url="https://app.example")
    with WebSession(engine, name="val", app_identity="app", cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="level"):
            session.screen.get_by_role("heading", level=7)
        with pytest.raises(E2EError, match="level"):
            session.screen.get_by_role("heading", level=True)  # type: ignore[arg-type]
        with pytest.raises(E2EError, match="checked"):
            session.screen.get_by_role("checkbox", checked="yes")  # type: ignore[arg-type]
        with pytest.raises(E2EError, match="visible"):
            session.screen.get_by_role("button").filter(visible="yes")  # type: ignore[arg-type]
        with pytest.raises(E2EError, match="non-empty"):
            session.screen.locator("input[type=file]").set_input_files(["   "])
        with pytest.raises(E2EError, match="mask_color"):
            session.expect(fake_page).to_have_screenshot(Path("x.png"), mask_color="bad")


def test_emulate_media_and_init_script_step_labels():
    fake_page = Mock(url="https://app.example/")
    fake_page.is_closed = Mock(return_value=False)
    fake_page.context = Mock(pages=[fake_page], browser=None)
    engine = BrowserEngine(fake_page, base_url="https://app.example")
    with WebSession(engine, name="labels", app_identity="app", cache=CacheConfig(mode="off")) as session:
        session.emulate_media(color_scheme="dark", reduced_motion="reduce")
        session.add_init_script("window.__flag = 1;")
        assert "color_scheme: dark" in session.steps[0].instruction
        assert "reduced_motion: reduce" in session.steps[0].instruction
        assert "window.__flag" not in session.steps[1].instruction
        assert "source" in session.steps[1].instruction

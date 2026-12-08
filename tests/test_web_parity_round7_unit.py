"""Unit tests for Round 7 web parity additions and soundness fixes."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
from unittest.mock import Mock

import pytest

from e2e_web import (
    BrowserEngine,
    CacheConfig,
    DoctorCheck,
    E2EError,
    AssertionFailed,
    FunctionExecutor,
    Secret,
    Unique,
    Web,
    WebSession,
    run_web_doctor,
)
from e2e_web._utils import Ledger, template
from e2e_web.agent_support import MAX_INSTRUCTION_BYTES, validate_instruction
from e2e_web.browser_locators import test_id_regex_selector as build_test_id_regex_selector
from e2e_web.browser_network import validate_permissions
from e2e_web.protected_app import read_init_script
from e2e_web.session_browser import _init_script_label
from e2e_web.visual_baselines import validate_png_bytes


class _StubEngine:
    name = "stub"

    def observe(self, *, timeout: float):
        return {"id": "obs-1", "url": "https://app.example/", "tree": '- button "Go"', "nodes": [], "frames": []}

    def perform(self, action, *, timeout: float):
        return None

    def fill_secret(self, descriptor, secret, *, timeout: float):
        return None


def _stub_session(executor=None) -> WebSession:
    return WebSession(
        _StubEngine(),
        name="round7-unit",
        app_identity="app",
        executor=executor or FunctionExecutor(lambda req, *, timeout: {"done": True, "summary": "ok"}),
        cache=CacheConfig(mode="off"),
    )


def test_validate_png_bytes_rejects_corrupt_and_non_png_files(tmp_path: Path):
    bad = tmp_path / "corrupt.png"
    bad.write_bytes(b"not a png at all")
    with pytest.raises(E2EError, match="not a PNG") as exc_info:
        validate_png_bytes(bad.read_bytes(), bad)
    assert exc_info.value.code == "INVALID_ARGUMENT"

    # Valid minimal 2x2 PNG passes cleanly
    from e2e_web.image import _encode

    valid_png = _encode(bytearray([255, 0, 0, 255] * 4), 2, 2, 4)
    validate_png_bytes(valid_png, bad)


def test_value_expectation_negated_type_preconditions_fail_soundly():
    with _stub_session() as s:
        with pytest.raises(AssertionFailed, match="requires a mapping"):
            s.expect_value(42).not_.to_match_object({"a": 1})
        with pytest.raises(AssertionFailed, match="sized value"):
            s.expect_value(42).not_.to_have_length(3)
        with pytest.raises(AssertionFailed, match="string or collection"):
            s.expect_value(42).not_.to_contain(1)
        with pytest.raises(AssertionFailed, match="requires a string"):
            s.expect_value(42).not_.to_match("42")
        with pytest.raises(AssertionFailed, match="valid number"):
            s.expect_value("abc").not_.to_be_greater_than(1)
        with pytest.raises(AssertionFailed, match="requires a number"):
            s.expect_value(True).not_.to_be_close_to(1.0)
        # Valid type still supports negation cleanly
        s.expect_value({"a": 1}).not_.to_match_object({"a": 2})
        s.expect_value("hello").not_.to_match("world")
        s.expect_value(5).not_.to_be_greater_than(10)


def test_poll_expectation_retries_transient_probe_errors_and_propagates_fatal():
    with _stub_session() as s:
        calls = 0

        def flaky_probe():
            nonlocal calls
            calls += 1
            if calls < 3:
                raise RuntimeError("temporary backend hiccup")
            return "ready"

        s.expect_poll(flaky_probe, timeout=1.0, interval=0.01).to_equal("ready")
        assert calls == 3

        # Persistent transient error reports probe error in AssertionFailed
        with pytest.raises(AssertionFailed, match="probe error: still down"):
            s.expect_poll(lambda: (_ for _ in ()).throw(RuntimeError("still down")), timeout=0.08, interval=0.01).to_equal("ok")

        # Fatal E2EError codes propagate immediately instead of polling
        with pytest.raises(E2EError, match="bad arg") as exc_info:
            s.expect_poll(
                lambda: (_ for _ in ()).throw(E2EError("INVALID_ARGUMENT", "bad arg")),
                timeout=1.0,
                interval=0.01,
            ).to_equal("ok")
        assert exc_info.value.code == "INVALID_ARGUMENT"


def test_keyboard_safe_step_labels_and_secret_rejection():
    fake_keyboard = Mock()
    fake_page = Mock(url="https://app.example/", keyboard=fake_keyboard, mouse=Mock())
    fake_page.context = Mock(pages=[fake_page], browser=None)
    engine = BrowserEngine(fake_page, base_url="https://app.example")

    with WebSession(engine, name="kb", app_identity="app", cache=CacheConfig(mode="off")) as s:
        s.keyboard.down("Shift")
        s.keyboard.press("Control+a")
        s.keyboard.up("Shift")
        s.keyboard.type("super-sensitive-text")

        labels = [(step.api, step.instruction) for step in s.steps]
        assert labels == [
            ("keyboard.down", "Shift"),
            ("keyboard.press", "Control+a"),
            ("keyboard.up", "Shift"),
            ("keyboard.type", "20 chars"),
        ]
        assert "super-sensitive-text" not in s.steps[-1].instruction

        with pytest.raises(E2EError, match="fill_secret"):
            s.keyboard.type(Secret("pw", "my-secret-value", "password"))  # type: ignore[arg-type]


def test_ledger_project_cycle_redacted_key_collision_and_unique_alignment():
    ledger = Ledger()

    # 1. Cycle detection
    cyclic: dict = {}
    cyclic["self"] = cyclic
    with pytest.raises(E2EError, match="cycle"):
        ledger.project(cyclic)

    cyclic_list: list = []
    cyclic_list.append(cyclic_list)
    with pytest.raises(E2EError, match="cycle"):
        ledger.project({"items": cyclic_list})

    # 2. Redacted key collision
    secret = Secret("tok", "s3cr3tToken99", "api token")
    ledger.register(secret)
    with pytest.raises(E2EError, match="collide after secret redaction"):
        ledger.project({"s3cr3tToken99": 1, "<secret:tok>": 2})

    # 3. Unique slot aligns with redacted key & value
    projected, slots = ledger.project({"key_s3cr3tToken99": Unique("order-s3cr3tToken99-77")})
    assert "key_<secret:tok>" in projected
    assert projected["key_<secret:tok>"] == "order-<secret:tok>-77"
    assert list(slots.values()) == ["order-<secret:tok>-77"]
    templated = template(projected, slots)
    assert templated["key_<secret:tok>"].startswith("{{e2e_unique:")


def test_instruction_validation_nfc_and_8kib_limit():
    # Combining accent normalizes to NFC
    decomposed = "Click cafe\u0301"
    normalized = validate_instruction(decomposed, "act")
    assert normalized == "Click caf\u00e9"

    # Exactly 8192 UTF-8 bytes passes
    assert len(validate_instruction("a" * MAX_INSTRUCTION_BYTES, "act").encode("utf-8")) == MAX_INSTRUCTION_BYTES

    # 8193 UTF-8 bytes rejected across act, assert_, wait_for, extract
    too_long = "a" * (MAX_INSTRUCTION_BYTES + 1)
    with _stub_session() as s:
        with pytest.raises(E2EError, match="exceeds 8192 bytes"):
            s.agent.act(too_long)
        with pytest.raises(E2EError, match="exceeds 8192 bytes"):
            s.agent.assert_(too_long)
        with pytest.raises(E2EError, match="exceeds 8192 bytes"):
            s.agent.wait_for(too_long)
        with pytest.raises(E2EError, match="exceeds 8192 bytes"):
            s.agent.extract(too_long)


def test_doctor_checks_init_scripts_and_browser_modes(tmp_path: Path):
    script = tmp_path / "boot.js"
    script.write_text("window.__boot = true;", encoding="utf-8")

    # Local host with installed browser and readable init script
    local_web = Web(browser_type="chromium")
    checks = local_web.doctor(init_scripts=[{"path": script}], is_installed=lambda _: True)
    assert checks == (
        DoctorCheck("init-scripts", "pass", "1 script reads"),
        DoctorCheck("browser", "pass", "chromium is installed"),
    )

    # Local host with missing browser warns
    missing_checks = local_web.doctor(is_installed=lambda _: False)
    assert missing_checks[0].id == "browser" and missing_checks[0].status == "warn"

    # Missing init script fails
    bad_checks = run_web_doctor(
        browser_type="chromium",
        init_scripts=[{"path": tmp_path / "missing.js"}],
        is_installed=lambda _: True,
    )
    assert bad_checks[0].id == "init-scripts" and bad_checks[0].status == "fail"

    # CDP & provider skip local browser binary check
    cdp_web = Web(cdp_url="ws://127.0.0.1:9222/devtools/browser/1")
    assert cdp_web.doctor() == (DoctorCheck("browser", "skip", "the browser is attached over CDP"),)

    @contextmanager
    def fake_provider():
        yield "ws://127.0.0.1:9222/devtools/browser/1"

    prov_web = Web(provider=fake_provider)
    assert prov_web.doctor() == (DoctorCheck("browser", "skip", "browsers come from the configured provider"),)


def test_permissions_mapping_and_init_script_path_mapping(tmp_path: Path):
    assert validate_permissions({"clipboard-read": "grant", "notifications": "grant"}, "chromium") == (
        "clipboard-read",
        "notifications",
    )
    with pytest.raises(E2EError, match="only grants"):
        validate_permissions({"notifications": "deny"}, "chromium")
    with pytest.raises(E2EError, match="only grants"):
        validate_permissions({"geolocation": "reset"}, "firefox")
    with pytest.raises(E2EError, match="unsupported permission"):
        validate_permissions({"camera": "grant"}, "firefox")

    js_file = tmp_path / "setup.js"
    js_file.write_text("window.__fromPath = 1;", encoding="utf-8")
    loaded = read_init_script({"path": str(js_file)})
    assert "window.__fromPath = 1;" in loaded
    assert "//# sourceURL=setup.js" in loaded
    assert _init_script_label({"path": str(js_file)}) == "add init script (setup.js)"

    with pytest.raises(E2EError, match="takes only 'path'"):
        read_init_script({"path": str(js_file), "extra": 1})
    with pytest.raises(E2EError, match="non-empty string or Path"):
        read_init_script({"path": "   "})


def test_test_id_regex_selector_compilation():
    assert build_test_id_regex_selector("data-qa", re.compile(r"^item-\d+$")) == "internal:testid=[data-qa=/^item-\\d+$/]"
    assert build_test_id_regex_selector("data-qa", re.compile(r"save/submit", re.I)) == r"internal:testid=[data-qa=/save\/submit/i]"
    assert build_test_id_regex_selector("data-qa", re.compile(r'a>>"b"')) == r'internal:testid=[data-qa=/a\>\>\"b\"/]'

"""Unit and local-HTTP regression tests for Web parity fixes and modular splits."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import struct
from threading import Thread
import time
from types import SimpleNamespace
from unittest.mock import Mock
import zlib

import pytest

from e2e_web import (
    AssertionFailed,
    BrowserEngine,
    BrowserLease,
    CacheConfig,
    ChatCompletionsExecutor,
    E2EError,
    FunctionExecutor,
    ProviderVideo,
    StepTimeout,
    VideoSegment,
    Web,
    WebSession,
)
from e2e_web.cdp import normalize_cdp_target, verify_shadow_tracking
from e2e_web.expectations import SoftFailureCollector, compare_png_bytes
from e2e_web.poll_samples import locator_poll_delay
from e2e_web.provider_hints import apply_provider_hints, prompt_cache_key, speaks_anthropic, supports_openai_cache_key
from e2e_web.storage_state import STATE_FORMAT, STATE_VERSION, capture_context_state, unwrap_storage_state, wrap_storage_state
from e2e_web.url_policy import frame_on_site, normalize_url_for_comparison, url_matches
from e2e_web.video import validate_screencast_options


@pytest.mark.parametrize(("elapsed", "delay"), [(0, 0.02), (0.013, 0.037), (0.044, 0.056), (0.112, 0.088)])
def test_locator_poll_schedule_is_anchored_to_first_read(elapsed, delay):
    assert locator_poll_delay(elapsed) == pytest.approx(delay)


def _solid_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    row = b"\x00" + bytes(rgba) * width
    raw = row * height

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def test_url_matches_exact_normalized_strings_and_rejects_glob_wildcards():
    base = "http://127.0.0.1:8080/app/"
    assert url_matches("http://127.0.0.1:8080/p?x=1", "/p?x=1", base_url=base)
    # P1-2: `?` must be a literal query delimiter, never a glob single-char wildcard.
    assert not url_matches("http://127.0.0.1:8080/pXx=1", "/p?x=1", base_url=base)
    assert not url_matches("http://127.0.0.1:8080/stream?mode=json", "/str*?mode=*", base_url=base)
    assert url_matches("http://127.0.0.1:8080/stream?mode=json", re.compile(r"/str.*mode=json$"), base_url=base)
    assert url_matches("http://example.com:80/a/b", "http://EXAMPLE.COM/a/./c/../b")
    assert url_matches("https://example.com:443", "https://example.com/")
    assert url_matches("https://example.com/Items?Sort=Asc", "/items?sort=asc", base_url="https://example.com/", ignore_case=True)
    assert not url_matches("https://example.com/Items", re.compile(r"/items", re.IGNORECASE), ignore_case=False)
    assert normalize_url_for_comparison("about:blank") == "about:blank"
    assert url_matches("about:blank", "about:blank")
    assert url_matches("https://example.com/base/a//b?", "a//b?", base_url="https://example.com/base/start?q=1")
    assert url_matches("https://example.com/base?old=1#", "#", base_url="https://example.com/base?old=1")
    assert url_matches("https://example.com/base?", "?", base_url="https://example.com/base?old=1")
    assert url_matches("https://example.com/a%20b", "https://example.com/remove/%2e%2e/a b")
    assert url_matches(
        "https://xn--fsqu00a.test/caf%C3%A9?%27%E9%80%89%20%E9%A1%B9#%E9%A1%B5",
        "https://例子.test/café?'选 项#页",
    )
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        url_matches("https://example.com/", "")


def test_app_site_url_prefers_configured_base_url_over_active_page_url():
    page = Mock()
    page.url = "https://foreign.example.org/checkout"
    page.context = Mock(pages=[page], browser=None)
    engine = BrowserEngine(page, base_url="https://app.example.com/")
    assert engine.app_site_url == "https://app.example.com/"
    assert not frame_on_site("https://foreign.example.org/widget", engine.app_site_url)
    assert frame_on_site("https://sub.example.com/widget", engine.app_site_url)

    unconfigured = BrowserEngine(page, base_url=None)
    assert unconfigured.app_site_url == "https://foreign.example.org/checkout"
    assert frame_on_site("https://foreign.example.org/widget", unconfigured.app_site_url)


def test_slow_trickling_model_response_respects_total_wall_clock_deadline(monkeypatch):
    from e2e_web import models

    timeouts_seen: list[float] = []

    class FakeSocket:
        def settimeout(self, value: float) -> None:
            timeouts_seen.append(value)

    class TricklingResponse:
        def __init__(self) -> None:
            self._payload = b'{"choices":[{"message":{"content":"{\\"done\\":true}"}}]}'
            self._pos = 0
            self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=FakeSocket()))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read1(self, n: int = -1) -> bytes:
            if self._pos >= len(self._payload):
                return b""
            time.sleep(0.055)
            chunk = self._payload[self._pos : self._pos + 1]
            self._pos += 1
            return chunk

    monkeypatch.setattr(models, "urlopen", lambda req, *, timeout: TricklingResponse())
    executor = ChatCompletionsExecutor(
        endpoint="http://127.0.0.1:9999/chat/completions",
        model="trickle-test",
        api_key="test",
        timeout=5,
    )
    started = time.monotonic()
    with pytest.raises(StepTimeout):
        executor.complete({"kind": "act", "observation": {"url": "about:blank", "nodes": []}}, timeout=0.2)
    elapsed = time.monotonic() - started
    assert elapsed < 0.45, f"trickling response exceeded total budget: {elapsed:.3f}s"
    assert len(timeouts_seen) >= 2 and timeouts_seen[-1] < timeouts_seen[0]


def test_storage_state_envelope_validation_and_playwright_version_floor():
    pyproject = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert "playwright>=1.51" in pyproject

    raw = {"cookies": [{"name": "sid", "value": "1"}], "origins": []}
    envelope = wrap_storage_state(raw)
    assert envelope == {"format": STATE_FORMAT, "version": STATE_VERSION, "data": raw}
    assert unwrap_storage_state(envelope) == raw
    assert unwrap_storage_state(raw) == raw

    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        unwrap_storage_state("/etc/passwd")  # Never allow filesystem path strings.
    with pytest.raises(E2EError, match="unsupported state format"):
        unwrap_storage_state({"format": "other", "version": 1, "data": raw})

    class OldContext:
        def storage_state(self, path=None):
            return raw

    with pytest.raises(E2EError, match="Playwright >= 1.51"):
        capture_context_state(OldContext())

    class ModernContext:
        def storage_state(self, *, path=None, indexed_db=False):
            assert indexed_db is True
            return raw

    assert capture_context_state(ModernContext(), envelope=True) == envelope


def test_encrypted_session_state_authenticates_metadata_and_rejects_expired_data(monkeypatch):
    pytest.importorskip("cryptography")
    import json

    from e2e_web import Secret, SessionState

    key = b"k" * 32
    raw = {"cookies": [{"value": "storage-private"}], "origins": []}
    monkeypatch.setattr("e2e_web.session_state.time.time", lambda: 100)
    saved = SessionState._capture("demo", raw, (Secret("token", "registered-private"),), 110)
    encrypted = saved.export(key=key)
    assert b"storage-private" not in encrypted and b"registered-private" not in encrypted
    assert SessionState.from_bytes(encrypted, key=key)._restore("demo") == (
        raw, (Secret("token", "registered-private"),),
    )
    with pytest.raises(E2EError, match="SESSION_INVALID"):
        SessionState.from_bytes(encrypted, key=b"x" * 32)
    changed = json.loads(encrypted)
    changed["expires_at"] = 120
    with pytest.raises(E2EError, match="SESSION_INVALID"):
        SessionState.from_bytes(json.dumps(changed).encode(), key=key)
    monkeypatch.setattr("e2e_web.session_state.time.time", lambda: 110)
    with pytest.raises(E2EError, match="SESSION_EXPIRED"):
        SessionState.from_bytes(encrypted, key=key)


def test_browser_lease_normalization_and_shadow_tracking_verification():
    lease = BrowserLease(
        endpoint="ws://remote.test/cdp",
        headers={"X-Lease": "abc"},
        reconnect_endpoint="ws://remote.test/reconnect",
        persistent=True,
        id="lease-1",
    )
    endpoint, headers, parsed = normalize_cdp_target(lease, {"X-Base": "1"})
    assert endpoint == "ws://remote.test/cdp"
    assert headers == {"X-Base": "1", "X-Lease": "abc"}
    assert parsed is lease

    ok_frame = SimpleNamespace(is_detached=lambda: False, evaluate=lambda expr, arg=None: True)
    verify_shadow_tracking(SimpleNamespace(frames=[ok_frame]))

    missing_frame = SimpleNamespace(is_detached=lambda: False, evaluate=lambda expr, arg=None: False)
    with pytest.raises(E2EError, match="closed shadow root tracking is unavailable"):
        verify_shadow_tracking(SimpleNamespace(frames=[ok_frame, missing_frame]))


def test_context_options_explicit_conflict_and_service_workers_enforcement():
    with pytest.raises(E2EError, match="user_agent conflicts with context_options.user_agent"):
        Web._build_context_options(
            context_options={"user_agent": "Other/1.0"},
            protected=None,
            user_agent="Explicit/2.0",
            locale=None,
            timezone_id=None,
            media={},
            storage_state=None,
        )

    protected = SimpleNamespace(headers={"X-Token": "1"}, http_credentials=lambda: None)
    with pytest.raises(E2EError, match="service_workers='block'"):
        Web._build_context_options(
            context_options={"service_workers": "allow"},
            protected=protected,
            user_agent=None,
            locale=None,
            timezone_id=None,
            media={},
            storage_state=None,
        )

    built = Web._build_context_options(
        context_options={},
        protected=protected,
        user_agent="Explicit/2.0",
        locale="en-US",
        timezone_id="UTC",
        media={"color_scheme": "dark"},
        storage_state={"cookies": [], "origins": []},
    )
    assert built["service_workers"] == "block"
    assert built["user_agent"] == "Explicit/2.0"
    assert built["color_scheme"] == "dark"
    assert built["storage_state"] == {"cookies": [], "origins": []}


def test_soft_failures_poll_expectation_and_png_comparison(tmp_path):
    collector = SoftFailureCollector()
    assert collector.keep(AssertionFailed("ASSERTION_FAILED", "first check"))
    assert collector.keep(AssertionFailed("ASSERTION_FAILED", "second check"))
    combined = collector.close()
    assert combined is not None
    assert "2 soft assertions failed" in str(combined)
    assert "1. ASSERTION_FAILED: first check" in str(combined)
    assert "2. ASSERTION_FAILED: second check" in str(combined)
    assert collector.close() is None
    assert not collector.keep(AssertionFailed("ASSERTION_FAILED", "late"))

    class FakeEngine:
        name = "fake"

        def observe(self, *, timeout):
            return {"id": "obs1", "url": "https://app.test/", "nodes": []}

        def perform(self, action, *, timeout):
            return None

        def fill_secret(self, descriptor, secret, *, timeout):
            return None

    counter = {"n": 0}
    with WebSession(
        FakeEngine(),
        name="poll",
        app_identity="app",
        executor=FunctionExecutor(lambda req, *, timeout: {"done": True}),
        cache=CacheConfig(mode="off"),
    ) as session:
        from e2e_web import StepRecord
        session._pending.append({"confirmed": False, "row": StepRecord(0, "act", "probe")})

        def probe():
            counter["n"] += 1
            return counter["n"]

        session.expect_poll(probe, timeout=1.0, interval=0.01).to_equal(3)
        assert session._pending[0]["confirmed"] is True
        session.expect_poll(lambda: "hello world", timeout=0.5).to_match(r"world$")
        session.expect_poll(lambda: [1, 2], timeout=0.5).not_.to_contain(9)
        session.expect_poll(lambda: False, timeout=0.05, interval=0.01, soft=True).to_be_truthy()
        with pytest.raises(AssertionFailed, match="1 soft assertion failed"):
            session.assert_no_soft_errors()

    img_a = _solid_png(4, 4, (10, 20, 30, 255))
    img_b = _solid_png(4, 4, (12, 20, 30, 255))
    img_c = _solid_png(2, 2, (10, 20, 30, 255))
    assert compare_png_bytes(img_a, img_a)[0] is True
    assert compare_png_bytes(img_a, img_b, pixel_tolerance=0)[0] is False
    assert compare_png_bytes(img_a, img_b, pixel_tolerance=2)[0] is True
    assert compare_png_bytes(img_a, img_c)[0] is False


def test_provider_hints_and_video_options_and_browser_cache_identity(tmp_path):
    assert speaks_anthropic("anthropic/claude-sonnet-4-5", "https://openrouter.ai/api/v1/chat/completions")
    assert supports_openai_cache_key("gpt-4.1", "https://api.openai.com/v1/chat/completions")
    assert not supports_openai_cache_key("deepseek-chat", "https://api.deepseek.com/chat/completions")

    anth_payload = {
        "model": "anthropic/claude-sonnet-4-5",
        "messages": [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": [{"type": "text", "text": "turn 1", "cache_control": {"type": "ephemeral"}}]},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "turn 2"},
        ],
    }
    hinted = apply_provider_hints(
        anth_payload,
        model="anthropic/claude-sonnet-4-5",
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        system_prompt="rules",
    )
    assert hinted["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in hinted["messages"][1]["content"][0]
    assert hinted["messages"][-1]["content"][0]["cache_control"] == {"type": "ephemeral"}

    openai_payload = {"model": "gpt-4.1", "messages": [{"role": "system", "content": "rules"}]}
    hinted_oai = apply_provider_hints(
        openai_payload,
        model="gpt-4.1",
        endpoint="https://api.openai.com/v1/chat/completions",
        system_prompt="rules",
    )
    assert hinted_oai["prompt_cache_key"] == prompt_cache_key("rules")
    assert hinted_oai["store"] is False

    untouched = apply_provider_hints(
        openai_payload,
        model="deepseek-chat",
        endpoint="https://api.deepseek.com/chat/completions",
        system_prompt="rules",
    )
    assert untouched == openai_payload

    assert validate_screencast_options((800, 600), 80) == ({"width": 800, "height": 600}, 80)
    with pytest.raises(E2EError, match="video_size"):
        validate_screencast_options((0, 600), None)
    with pytest.raises(E2EError, match="video_quality"):
        validate_screencast_options(None, 101)

    video_file = tmp_path / "provider.webm"
    video_file.write_bytes(b"webm")
    pv = ProviderVideo(lambda timeout: video_file, retain_on_failure=True)
    segments = pv.stop()
    assert len(segments) == 1 and segments[0].path == video_file
    assert pv.stop() == segments
    pv.close(failed=False)
    assert not video_file.exists()

    link_pv = ProviderVideo(lambda timeout: "https://provider.test/recordings/123")
    link_segments = link_pv.stop()
    assert link_segments == (VideoSegment(path=None, started_at=link_pv.started_at, url="https://provider.test/recordings/123"),)

    # Browser type enters cache identity when non-default (firefox/webkit)
    fake_page = Mock(url="about:blank")
    fake_page.context = Mock(pages=[fake_page], browser=None)
    ff_engine = BrowserEngine(fake_page, browser_type="firefox")
    cr_engine = BrowserEngine(fake_page, browser_type="chromium")
    ff_session = WebSession(ff_engine, name="t", app_identity="app", cache=CacheConfig(mode="off"))
    cr_session = WebSession(cr_engine, name="t", app_identity="app", cache=CacheConfig(mode="off"))
    assert ff_session._identity["browser"] == "firefox"
    assert "browser" not in cr_session._identity


def test_protected_app_webkit_http_credentials_fallback():
    from e2e_web.protected_app import ProtectedApp

    default_http = ProtectedApp.build(base_url="http://127.0.0.1/home", basic_auth=("alice", "secret"))
    assert default_http is not None
    assert default_http.http_credentials(browser_type="chromium") == {
        "username": "alice", "password": "secret", "origin": "http://127.0.0.1",
    }
    assert default_http.http_credentials(browser_type="webkit") == {
        "username": "alice", "password": "secret",
    }

    default_https = ProtectedApp.build(base_url="https://app.example/home", basic_auth=("alice", "secret"))
    assert default_https is not None
    assert "origin" not in default_https.http_credentials(browser_type="webkit")

    ipv6_app = ProtectedApp.build(base_url="http://[::1]:8080/home", basic_auth=("alice", "secret"))
    assert ipv6_app is not None
    assert "origin" not in ipv6_app.http_credentials(browser_type="webkit")
    assert ipv6_app.http_credentials(browser_type="chromium")["origin"] == "http://[::1]:8080"

    custom_port = ProtectedApp.build(base_url="http://127.0.0.1:8443/home", basic_auth=("alice", "secret"))
    assert custom_port is not None
    assert custom_port.http_credentials(browser_type="webkit") == {
        "username": "alice", "password": "secret", "origin": "http://127.0.0.1:8443",
    }

    built = Web._build_context_options(
        context_options={},
        protected=default_http,
        user_agent=None,
        locale=None,
        timezone_id=None,
        media={},
        storage_state=None,
        browser_type="webkit",
    )
    assert built["http_credentials"] == {"username": "alice", "password": "secret"}


def test_computed_style_allowlist_and_strict_validation():
    from e2e_web import COMPUTED_STYLE_PROPERTIES
    from e2e_web.browser_controls import validate_computed_style_properties

    assert "color" in COMPUTED_STYLE_PROPERTIES
    assert "background-color" in COMPUTED_STYLE_PROPERTIES
    assert "display" in COMPUTED_STYLE_PROPERTIES
    assert validate_computed_style_properties(["color", "display"], strict=True) == ["color", "display"]
    assert validate_computed_style_properties(["--theme-accent"], strict=False) == ["--theme-accent"]
    with pytest.raises(E2EError, match="supported properties"):
        validate_computed_style_properties(["--theme-accent"], strict=True)
    with pytest.raises(E2EError, match="invalid CSS property name"):
        validate_computed_style_properties(["bad name!"], strict=False)
    with pytest.raises(E2EError, match="non-empty sequence"):
        validate_computed_style_properties([], strict=False)


def test_browser_keyboard_mouse_and_locator_validation():
    from e2e_web import BrowserKeyboard, BrowserMouse

    fake_keyboard = Mock()
    fake_mouse = Mock()
    fake_page = Mock(url="https://app.example/dashboard")
    fake_page.keyboard = fake_keyboard
    fake_page.mouse = fake_mouse
    fake_page.title = Mock(return_value="Dashboard")
    fake_page.locator = Mock(side_effect=lambda sel: f"loc:{sel}")
    fake_page.frame_locator = Mock(side_effect=lambda sel: f"frame:{sel}")
    fake_page.context = Mock(pages=[fake_page], browser=None)

    engine = BrowserEngine(fake_page, base_url="https://app.example")
    with WebSession(engine, name="controls", app_identity="app", cache=CacheConfig(mode="off")) as session:
        assert isinstance(session.keyboard, BrowserKeyboard)
        assert isinstance(session.mouse, BrowserMouse)
        assert session.url() == "https://app.example/dashboard"
        assert session.title() == "Dashboard"
        assert session.locator("#submit") == "loc:#submit"
        assert session.frame_locator("iframe#pay") == "frame:iframe#pay"

        with pytest.raises(E2EError, match="non-empty selector"):
            session.locator("   ")
        with pytest.raises(E2EError, match="non-empty selector"):
            session.frame_locator("")

        session.keyboard.down("Shift")
        session.keyboard.press("KeyA")
        session.keyboard.up("Shift")
        session.keyboard.type("hello")
        fake_keyboard.down.assert_called_once_with("Shift")
        fake_keyboard.press.assert_called_once_with("KeyA")
        fake_keyboard.up.assert_called_once_with("Shift")
        fake_keyboard.type.assert_called_once_with("hello")

        with pytest.raises(E2EError, match="non-empty string"):
            session.keyboard.press("")
        with pytest.raises(E2EError, match="text must be a string"):
            session.keyboard.type(123)  # type: ignore[arg-type]

        session.mouse.move(10, 20, steps=2)
        session.mouse.down(button="left", click_count=1)
        session.mouse.wheel(0, 120)
        session.mouse.up(button="left", click_count=1)
        fake_mouse.move.assert_called_once_with(10.0, 20.0, steps=2)
        fake_mouse.down.assert_called_once_with(button="left", click_count=1)
        fake_mouse.wheel.assert_called_once_with(0.0, 120.0)
        fake_mouse.up.assert_called_once_with(button="left", click_count=1)

        with pytest.raises(E2EError, match="finite number"):
            session.mouse.move(float("nan"), 10)
        with pytest.raises(E2EError, match="finite number"):
            session.mouse.wheel(True, 0)  # type: ignore[arg-type]
        with pytest.raises(E2EError, match="button"):
            session.mouse.down(button="extra")  # type: ignore[arg-type]
        with pytest.raises(E2EError, match="click_count"):
            session.mouse.up(click_count=0)

        # Browser-level expectations with .not_ and canonical URL matching
        session.expect().to_have_url("/dashboard", timeout=0.2)
        session.expect(session).to_have_url("/DASHBOARD", ignore_case=True, timeout=0.2)
        session.expect().not_.to_have_url("/login", timeout=0.2)
        session.expect().to_have_title("Dashboard", timeout=0.2)
        session.expect().not_.to_have_title("Login", timeout=0.2)
        with pytest.raises(AssertionFailed, match="URL"):
            session.expect().to_have_url("/other", timeout=0.05)
        with pytest.raises(AssertionFailed, match="title"):
            session.expect().not_.to_have_title("Dashboard", timeout=0.05)

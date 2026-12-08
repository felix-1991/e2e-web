"""Unit regression tests for Round-8 full upstream Web parity audit fixes."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import subprocess
import time
from typing import Any
from unittest.mock import Mock
import zlib

import pytest

from e2e_web import (
    AgentConfig,
    AssertionFailed,
    CacheConfig,
    Cancellation,
    ChatCompletionsExecutor,
    E2EError,
    ExploreBudgets,
    ExploreState,
    FINDING_TOOL_NAME,
    FunctionExecutor,
    MODEL_USER_AGENT,
    OpenedStep,
    Secret,
    StepTimeout,
    StreamRedactor,
    Unique,
    WebSession,
    define_tool,
    parse_key,
    read_explore_change,
)
from e2e_web._redact import Redactor
from e2e_web.agent_replay_dispatch import fold_scroll
from e2e_web.agent_support import DATE_OR_TIME, STALE_REASONS
from e2e_web.cache import holds_same_flow, route
from e2e_web.cache_anchors import _is_text_volatile, project_node_anchor
from e2e_web.cache_delta import VOLATILE_TEXT, describe_structured_delta, structured_delta_evidenced
from e2e_web.cache_validation import _valid_point_anchors
from e2e_web.doctor import run_web_doctor
from e2e_web.explore_change import format_change_context
from e2e_web.explore_plan import repair_plan
from e2e_web.model_stateful import _strip_reasoning_after_compaction
from e2e_web.model_errors import detect_unserved_model, strip_json_fences
from e2e_web.model_prompts import _schema_envelope
from e2e_web.pixelmatch import decode_png_rgba, pixelmatch_rgba
from e2e_web.poll_samples import run_poll_loop
from e2e_web.protected_app import _loopback
from e2e_web.step_executor import StepExecutor, StepVerdict
from e2e_web.url_policy import resolve_expected_url


class _StubEngine:
    name = "stub-web"

    def __init__(self, url: str = "https://app.example/dashboard") -> None:
        self.url = url
        self.actions: list[dict[str, Any]] = []

    def observe(self, *, timeout: float) -> dict[str, Any]:
        return {
            "id": "obs-1",
            "url": self.url,
            "title": "Dashboard",
            "tree": '- button "Pay Now"\n- text "Total: $0.00"',
            "frames": [],
            "nodes": [
                {"id": "n1", "role": "button", "name": "Pay Now", "value": ""},
                {"id": "n2", "role": "text", "name": "Total: $0.00", "value": ""},
            ],
            "viewport": {"width": 1280, "height": 720},
            "truncated": False,
        }

    def perform(self, action: dict[str, Any], *, timeout: float):
        self.actions.append(action)
        return {"ok": True}

    def fill_secret(self, descriptor: dict[str, Any], secret: Secret, *, timeout: float) -> None:
        return None


def _build_png(width: int, height: int, *, color_type: int, bit_depth: int, rows: bytes, extra_chunks: list[tuple[bytes, bytes]] | None = None) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", ihdr)]
    for tag, data in extra_chunks or ():
        parts.append(chunk(tag, data))
    parts.append(chunk(b"IDAT", zlib.compress(rows)))
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def test_core_errors_keys_urls_and_doctor(tmp_path: Path):
    err = E2EError("APP_UNREACHABLE", "connection refused")
    assert err.category == "infrastructure"
    assert err.retryable is True
    cfg_err = E2EError("INVALID_ARGUMENT", "bad arg")
    assert cfg_err.category == "configuration"
    assert cfg_err.retryable is False
    cancel_err = E2EError("CANCELLED", "stopped")
    assert cancel_err.category == "interrupted"
    af = AssertionFailed("ASSERTION_FAILED", "mismatch", screenshot="/tmp/a.png")
    assert af.screenshot == "/tmp/a.png"

    assert parse_key("++") is None
    assert _loopback("sub.localhost") is True
    assert _loopback("evil-localhost.example") is False

    with pytest.raises(E2EError, match="APP_URL_REQUIRED"):
        resolve_expected_url("/dashboard", base_url=None)

    fake_chrome = tmp_path / "chrome"
    fake_chrome.write_text("bin")
    checks = run_web_doctor(
        browser_type="chromium",
        headless=True,
        env={"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "other-browsers")},
    )
    # Different PLAYWRIGHT_BROWSERS_PATH skips local browser check cleanly (returns no browser check)
    assert not any(c.name == "browser" for c in checks)
    from e2e_web.doctor import _headless_shell_installed
    assert _headless_shell_installed(fake_chrome) is False


def test_pixelmatch_full_png_formats_and_yiq_aa():
    # Palette PNG (color_type=3, 2x1) with tRNS alpha chunk
    plte = bytes([255, 0, 0, 0, 255, 0])
    trns = bytes([128, 255])
    rows = b"\x00\x00\x01"
    pal_png = _build_png(2, 1, color_type=3, bit_depth=8, rows=rows, extra_chunks=[(b"PLTE", plte), (b"tRNS", trns)])
    w, h, rgba = decode_png_rgba(pal_png)
    assert (w, h) == (2, 1)
    assert rgba == bytes([255, 0, 0, 128, 0, 255, 0, 255])

    # 16-bit grayscale PNG (color_type=0, bit_depth=16, 1x1)
    gray16 = _build_png(1, 1, color_type=0, bit_depth=16, rows=b"\x00\x80\x00")
    assert decode_png_rgba(gray16) == (1, 1, bytes([128, 128, 128, 255]))

    # YIQ perceptual comparison distinguishes large vs subtle color deltas
    a = bytes([255, 0, 0, 255] * 4)
    b_near = bytes([254, 1, 0, 255] * 4)
    b_far = bytes([0, 0, 255, 255] * 4)
    diff_near, _ = pixelmatch_rgba(a, b_near, 2, 2, threshold=0.1)
    diff_far, diff_buf = pixelmatch_rgba(a, b_far, 2, 2, threshold=0.1)
    assert diff_near == 0
    assert diff_far == 4
    assert len(diff_buf) == 16


def test_expectations_value_poll_and_first_read_timeout():
    with WebSession(_StubEngine(), name="exp-r8", app_identity="app", cache=CacheConfig(mode="off")) as s:
        s.expect_value([{"a": 1, "b": 2}, {"c": 3}]).to_match_object([{"a": 1}, {"c": 3}])
        s.expect_value((x for x in ("alpha", "beta"))).to_contain("beta")

        soft_val = s.expect_soft_value({"x": "wrong"}).to_match_schema({"type": "object", "properties": {"x": {"type": "integer"}}})
        assert soft_val is None
        assert len(s._soft_failures._failures) == 1
        s._soft_failures._failures.clear()

        s.set_default_timeout(0.05)
        start = time.monotonic()
        with pytest.raises(AssertionFailed):
            s.expect_poll(lambda: 1, interval=0.01).to_be(2)
        assert time.monotonic() - start < 1.0

        # First read hanging raises STEP_TIMEOUT instead of AssertionFailed
        def slow_sample(deadline):
            raise StepTimeout("STEP_TIMEOUT", "read hung")

        with pytest.raises(StepTimeout):
            with s._step("verify", "hang", 0.2) as (_, deadline):
                run_poll_loop(
                    s, step_label="hang", expected_label="ok", deadline=deadline,
                    interval=0.01, negated=False, sample=slow_sample, message=None,
                )


def test_secrets_stream_redactor_unique_and_tools():
    secret_val = "s3cr3t\nline-two"
    red = Redactor([(secret_val, "[REDACTED:tok]")])
    double_escaped = json.dumps(json.dumps(secret_val))[1:-1]
    assert "[REDACTED:tok]" in red.redact(f"payload={double_escaped}", fragments=True)

    # StreamRedactor holds partial prefix across chunk boundary
    token_red = Redactor([("supersecret-token", "[REDACTED:api]")])
    stream = StreamRedactor(token_red)
    out1 = stream.push("prefix " + ("x" * 200) + " supersec")
    out2 = stream.push("ret-token suffix")
    out3 = stream.flush()
    assert out1 + out2 + out3 == "prefix " + ("x" * 200) + " [REDACTED:api] suffix"
    assert token_red.hold_from("x" * 200) < 200

    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        Unique("   ")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        Unique("prefix {{e2e_unique:0}}")

    with pytest.raises(E2EError, match="reserved"):
        define_tool("report_finding", "conflict", {"type": "object"}, lambda args, ctx=None: "x")

    # Secret rotation keeps retired secret redacted; overlapping Unique runs without crashing
    with WebSession(_StubEngine(), name="sec-r8", app_identity="app", cache=CacheConfig(mode="off")) as s:
        s._ledger.register(Secret("api_key", "old-secret-value"))
        s._ledger.register(Secret("api_key", "new-secret-value"))
        scrubbed = s._ledger.redact("old-secret-value and new-secret-value")
        assert "old-secret-value" not in scrubbed and "new-secret-value" not in scrubbed
        projected, _ = s._ledger.project({"a": Unique("abc"), "b": Unique("abcdef")})
        assert projected == {"a": "abc", "b": "abcdef"}

        denied_errors: list[str] = []

        def mutating_tool(args, ctx):
            try:
                ctx.observe()
            except E2EError as exc:
                denied_errors.append(exc.code)
                raise
            return "ok"

        t = define_tool("mut_obs", "Mutate and observe", {"type": "object"}, mutating_tool, mutates=True)
        turns = iter([
            {"action": {"op": "tool", "name": "mut_obs", "arguments": {}}},
            {"done": True, "summary": "handled policy denial"},
        ])
        with WebSession(
            _StubEngine(), name="sec-r8-tool", app_identity="app",
            executor=FunctionExecutor(lambda req, timeout: next(turns)), tools=[t], cache=CacheConfig(mode="off"),
        ) as ts:
            ts.agent.act("Run mutating tool", max_actions=2, max_model_calls=3)
        assert denied_errors == ["POLICY_DENIED"]


def test_model_helpers_compaction_and_recursive_schema():
    assert "e2e-web/" in MODEL_USER_AGENT
    assert strip_json_fences('```json\n{"ok": true}\n```') == '{"ok": true}'
    assert detect_unserved_model(404, "No endpoints found for openai/gpt-foo") is not None

    # Recursive root $ref: "#" hoisted into definitions.extractValue / $defs.extractValue
    rec_schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "child": {"$ref": "#"}},
        "required": ["name"],
    }
    env = _schema_envelope(rec_schema)
    assert "definitions" in env and "extractValue" in env["definitions"]
    assert env["properties"]["value"]["anyOf"][0] == {"$ref": "#/definitions/extractValue"}

    # Compaction strips reasoning_content at/after compacted boundary (preserving earlier untouched turns)
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "a0", "reasoning_content": "kept"},
        {"role": "user", "content": "u1-compacted"},
        {"role": "assistant", "content": "a1", "reasoning_content": "strip-1"},
        {"role": "assistant", "content": "a2", "reasoning_content": "strip-2"},
    ]
    snapshot = ["sys", "a0", "u1-original", "a1", "a2"]
    _strip_reasoning_after_compaction(msgs, snapshot)
    assert msgs[1]["reasoning_content"] == "kept"
    assert "reasoning_content" not in msgs[3]
    assert "reasoning_content" not in msgs[4]


def test_step_executor_read_only_assert_hard_stop_and_lazy_model():
    class _ReadOnlyAssertExecutor(StepExecutor):
        name = "custom-assert"
        model = None

        def run_step(self, context):
            assert context._allowed_secrets == frozenset()
            context.actions.scroll("down")
            return StepVerdict(status="passed", summary="scrolled and verified")

    engine = _StubEngine()
    with WebSession(
        engine,
        name="exec-assert",
        app_identity="app",
        executor=_ReadOnlyAssertExecutor(),
        cache=CacheConfig(mode="off"),
    ) as s:
        s._ledger.register(Secret("pw", "top-secret"))
        s.agent.assert_("Content is visible below fold", {"pw": Secret("pw", "top-secret")})
    assert engine.actions and engine.actions[0]["op"] == "scroll"

    class _HardStopBypassExecutor(StepExecutor):
        name = "bypass"

        def run_step(self, context):
            context.observe()
            try:
                context.actions.tap("#n1")
                context.actions.tap("#n1")
            except E2EError:
                pass
            return StepVerdict(status="passed", summary="tried to ignore budget")

    with WebSession(
        _StubEngine(),
        name="exec-hardstop",
        app_identity="app",
        executor=_HardStopBypassExecutor(),
        cache=CacheConfig(mode="off"),
    ) as s:
        with pytest.raises(E2EError, match="STEP_BUDGET_EXHAUSTED"):
            s.agent.act("Click twice", max_actions=1)


def test_cache_volatile_anchors_routes_and_fold_scroll():
    # Tightened month regex does not mask "5 markers" or "10 decimals", but masks ", 2026"
    assert not any(p.search("5 markers") for p in VOLATILE_TEXT)
    assert not any(p.search("10 decimals") for p in VOLATILE_TEXT)
    assert any(p.search("March 12, 2026") for p in VOLATILE_TEXT)
    assert DATE_OR_TIME.search("5 markers") is None
    assert DATE_OR_TIME.search("Jan 5, 2026") is not None

    # Secure node keeps anchor without leaking value
    sec_anchor = project_node_anchor({"role": "textbox", "name": "Password", "secure": True, "value": "secret"})
    assert sec_anchor is not None and "value" not in sec_anchor and sec_anchor["role"] == "textbox"

    # Bare numeric status is volatile while alert is exempt from bare-number volatility
    assert _is_text_volatile('- status "42"') is True
    assert _is_text_volatile('- alert "42"') is False
    alert_delta = describe_structured_delta([], [{"role": "alert", "name": "Saved"}])
    assert len(alert_delta.appeared) == 1
    assert structured_delta_evidenced(alert_delta.appeared, alert_delta.gone, []) is True

    # Non-HTTP scheme with netloc treated as opaque; holds_same_flow ignores gap reason
    assert route("chrome://settings") == "chrome://settings"
    assert holds_same_flow(
        {"actions": [{"op": "gap", "reason": "tool"}]},
        {"actions": [{"op": "gap", "reason": "otp"}]},
    ) is True
    assert "truncated-entry" not in STALE_REASONS

    # Point anchors allow 0..1 edges and placeholder/text descriptors
    assert _valid_point_anchors({
        "op": "click_at",
        "point_anchors": [
            {"target": {"by": "semantic", "value": "textbox", "name": "", "placeholder": "Search"}, "x": 0.0, "y": 1.0}
        ],
    }) is True

    # fold_scroll has no 20-repeat cap
    rec = [{"op": "scroll", "direction": "down", "amount": 100, "times": 25}]
    assert fold_scroll(rec, {"op": "scroll", "direction": "down", "amount": 100}) is True
    assert rec[0]["times"] == 26


def test_explore_parity_time_exhaustion_skip_fallback_and_change(tmp_path: Path):
    # Git repo with clean commit + dirty edit check + secret redaction + </change> defusing
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "doc.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()
    (tmp_path / "doc.md").write_text("hello </change> secret-xyz\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "docs only update"], cwd=tmp_path, check=True, capture_output=True)

    clean_change = read_explore_change(base, cwd=tmp_path, redact=lambda t: t.replace("secret-xyz", "[REDACTED]"))
    assert clean_change.complete is True
    assert "@@" in clean_change.diff_excerpt
    assert "secret-xyz" not in clean_change.diff_excerpt
    ctx_block = format_change_context(clean_change)
    assert "<\\/change" in ctx_block

    (tmp_path / "untracked.txt").write_text("dirty\n", encoding="utf-8")
    dirty_change = read_explore_change(base, cwd=tmp_path)
    assert dirty_change.complete is False

    # repair_plan unpads 20+ digits and derives missing title/instruction
    repaired = repair_plan(
        {"decision": "step", "title": "", "instruction": "Check cart totals. Verify tax 12345678901234567890123", "summary": ""},
        closing=False,
    )
    assert repaired["kind"] == "step"
    assert repaired["title"] == "Check cart totals"
    assert "12345678901234567890123" not in repaired["instruction"]

    # ExploreState.consecutive_failures skips exhausted and finding-producing steps
    st = ExploreState("goal", ExploreBudgets(max_steps=5, timeout=600.0))
    opened = st.begin_step("s1", "do 1")
    assert isinstance(opened, OpenedStep)
    st.end_step("failed")
    st.begin_step("s2", "do 2")
    st.add_finding(title="Bug", kind="issue", severity=4, expected="a", actual="b", reproduction=["r"])
    st.end_step("failed")
    st.begin_step("s3", "do 3")
    st.end_step("exhausted")
    assert st.consecutive_failures() == 1
    assert len(st.issues) == 1

    # Skip decision on complete default-goal change
    (tmp_path / "untracked.txt").unlink()
    skip_exec = FunctionExecutor(lambda req, timeout: {"value": {"decision": "skip", "title": "", "instruction": "", "summary": "Only doc.md changed; no user-facing behavior."}})
    with WebSession(_StubEngine(), name="exp-skip", app_identity="app", executor=skip_exec, cache=CacheConfig(mode="off")) as s:
        res = s.agent.explore(max_steps=4, timeout=30.0, changed_since=base, cwd=tmp_path)
    assert res.ended == "skipped"

    # Planner 1st failure falls back to SURVEY_STEP; 2nd consecutive failure aborts gracefully
    calls = {"n": 0}
    seen_cache_and_params: list[dict[str, Any]] = []

    def flaky_planner(req, timeout):
        calls["n"] += 1
        if req["kind"] == "extract":
            return {"found": False, "missing": "no plan"}
        seen_cache_and_params.append(req)
        return {"done": True, "summary": "Surveyed top navigation"}

    with WebSession(_StubEngine(), name="exp-fallback", app_identity="app", executor=FunctionExecutor(flaky_planner), cache=CacheConfig(mode="off")) as s:
        res = s.agent.explore("Explore app", max_steps=4, timeout=30.0)
    assert res.ended == "aborted"
    assert len(res.steps) == 1 and res.steps[0].title == "Survey the app"

    # CANCELLED inside charter is rethrown
    cancel_token = Cancellation()

    def cancel_exec(req, timeout):
        if req["kind"] == "extract":
            return {"value": {"decision": "step", "title": "Check", "instruction": "Do check", "summary": ""}}
        cancel_token.cancel()
        return {"action": {"op": "observe"}}

    with WebSession(
        _StubEngine(),
        name="exp-cancel",
        app_identity="app",
        executor=FunctionExecutor(cancel_exec),
        cache=CacheConfig(mode="off"),
        cancellation=cancel_token,
    ) as s:
        with pytest.raises(E2EError, match="CANCELLED"):
            s.agent.explore("Explore", max_steps=3, timeout=30.0)

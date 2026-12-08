"""Unit tests for round-6 Web parity: keys, define_tool/ToolContext, explore, schemas, cookies, video, model errors."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from e2e_web import (
    AgentConfig,
    AssertionFailed,
    BrowserEngine,
    CacheConfig,
    ChatCompletionsExecutor,
    E2EError,
    ExploreBudgets,
    ExploreState,
    FINDING_TOOL_NAME,
    FunctionExecutor,
    KEY_MODIFIERS,
    KEY_NAMES,
    MODEL_USER_AGENT,
    ParsedKey,
    ProviderVideo,
    ToolContext,
    VideoSegment,
    WebSession,
    define_tool,
    is_defined_tool,
    is_forced_tool_choice_rejected,
    mark_unserved_model,
    parse_key,
    read_explore_change,
    require_key,
    tool_applies_to,
    unserved_model_explanation,
)
from e2e_web.browser_network import prepare_cookie_entry
from e2e_web.image import _encode
from e2e_web.video import VideoRecorder


class _StubEngine:
    name = "stub-web"

    def __init__(self) -> None:
        self.url = "https://app.example/dashboard"
        self.actions: list[dict] = []

    def observe(self, *, timeout: float) -> dict:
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

    def perform(self, action: dict, *, timeout: float):
        self.actions.append(action)
        return {"ok": True}

    def fill_secret(self, descriptor: dict, secret, *, timeout: float) -> None:
        return None


def test_key_grammar_parser_and_validator():
    assert "ControlOrMeta" in KEY_MODIFIERS
    assert "Enter" in KEY_NAMES and "F12" in KEY_NAMES
    assert parse_key("Enter") == ParsedKey(modifiers=(), kind="named", value="Enter")
    assert parse_key("a") == ParsedKey(modifiers=(), kind="char", value="a")
    assert parse_key(" ") == ParsedKey(modifiers=(), kind="char", value=" ")
    assert parse_key("+") == ParsedKey(modifiers=(), kind="char", value="+")
    assert parse_key("Control+a") == ParsedKey(modifiers=("Control",), kind="char", value="a")
    assert parse_key("Shift++") == ParsedKey(modifiers=("Shift",), kind="char", value="+")
    assert parse_key("ControlOrMeta+Shift+Tab") == ParsedKey(
        modifiers=("ControlOrMeta", "Shift"), kind="named", value="Tab"
    )
    for bad in ("", "UnknownKey", "Shift", "Shift+Shift+a", "ab", "\n", "\x00", "Control+"):
        assert parse_key(bad) is None
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            require_key(bad)
    assert require_key("Shift", allow_bare_modifier=True) == "Shift"


def test_define_tool_platform_filter_and_tool_context(tmp_path: Path):
    seen_contexts: list[ToolContext] = []

    def inspect_handler(args: dict, context: ToolContext) -> dict:
        seen_contexts.append(context)
        view = context.observe(tree=True, pixels=False)
        png = _encode(bytearray([10, 20, 30, 255] * 4), 2, 2, 4)
        saved = context.attach_screenshot(png, "custom-check")
        return {"url": view["url"], "saved": saved, "echo": args["tag"]}

    web_tool = define_tool(
        "inspect_state",
        "Inspect current screen and save a screenshot.",
        {"type": "object", "properties": {"tag": {"type": "string"}}, "required": ["tag"]},
        inspect_handler,
        mutates=False,
        platforms=["web"],
    )
    ios_only = define_tool(
        "ios_haptic",
        "Trigger iOS haptic.",
        {"type": "object", "properties": {}},
        lambda args: "ok",
        mutates=False,
        platforms=["ios"],
    )
    assert is_defined_tool(web_tool)
    assert tool_applies_to(web_tool, "web")
    assert not tool_applies_to(ios_only, "web")

    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        define_tool("", "desc", {}, lambda a: a)
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        define_tool("bad", "desc", {}, lambda a: a, platforms=[])

    turns = iter([
        {"action": {"op": "tool", "name": "inspect_state", "arguments": {"tag": "v1"}}},
        {"done": True, "summary": "inspected"},
    ])
    engine = _StubEngine()
    with WebSession(
        engine,
        name="tool-ctx",
        app_identity="app",
        executor=FunctionExecutor(lambda req, timeout: next(turns)),
        cache=CacheConfig(mode="off"),
        tools=(web_tool, ios_only),
        artifacts_dir=tmp_path,
    ) as session:
        assert "inspect_state" in session.tools
        assert "ios_haptic" not in session.tools
        res = session.agent.act("Inspect current state")
        assert res.summary == "inspected"
        assert len(seen_contexts) == 1
        saved_shots = list((tmp_path / "screenshots").glob("*.png"))
        assert len(saved_shots) == 1


def test_action_details_attached_to_on_action_events():
    events: list[dict] = []
    engine = _StubEngine()
    turns = iter([
        {"action": {"op": "click", "target": {"by": "role", "value": "button", "name": "Pay Now"}}},
        {"done": True, "summary": "clicked"},
    ])
    with WebSession(
        engine,
        name="action-details",
        app_identity="app",
        executor=FunctionExecutor(lambda req, timeout: next(turns)),
        cache=CacheConfig(mode="off"),
        agent=AgentConfig(on_action=events.append),
    ) as session:
        session.agent.act("Click pay")
    assert len(events) == 1
    assert events[0]["action"]["op"] == "click"

    # Verify visual point action details extraction helper directly
    from e2e_web.agent_dispatch import _action_event_details

    assert _action_event_details({"op": "click_at", "x": 42, "y": 99}) == {"point": {"x": 42, "y": 99}}
    assert _action_event_details({"op": "hover_at", "x": 10, "y": 20}) == {"point": {"x": 10, "y": 20}}
    assert _action_event_details({"op": "drag_at", "from": {"x": 1, "y": 2}, "to": {"x": 3, "y": 4}}) == {
        "from": {"x": 1, "y": 2},
        "to": {"x": 3, "y": 4},
    }


def test_value_and_poll_expectations_undefined_and_json_schema():
    engine = _StubEngine()
    with WebSession(engine, name="val-exp", app_identity="app", cache=CacheConfig(mode="off")) as session:
        session.expect_value(None).to_be_undefined()
        session.expect_value("ok").not_.to_be_undefined()

        schema = {
            "type": "object",
            "required": ["id", "total"],
            "properties": {"id": {"type": "integer"}, "total": {"type": "number"}},
            "additionalProperties": False,
        }
        parsed = session.expect_value({"id": 7, "total": 12.5}).to_match_schema(schema)
        assert parsed == {"id": 7, "total": 12.5}
        with pytest.raises(AssertionFailed):
            session.expect_value({"id": "bad"}).to_match_schema(schema)
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            session.expect_value({}).to_match_schema({"type": "not-a-valid-json-schema-type"})

        samples = iter([{"id": "nope"}, {"id": 9, "total": 3.0}])
        polled = session.expect_poll(lambda: next(samples), timeout=1.0, interval=0.01).to_match_schema(schema)
        assert polled == {"id": 9, "total": 3.0}
        session.expect_poll(lambda: None, timeout=0.2, interval=0.01).to_be_undefined()


def test_cookie_viewport_and_video_validation(tmp_path: Path):
    resolve = lambda url: url
    valid = prepare_cookie_entry(
        {"name": "sid", "value": "abc", "url": "https://app.example/a", "http_only": True, "secure": True, "same_site": "Lax", "expires": 1900000000},
        base_scheme="https",
        resolve_url=resolve,
    )
    assert valid["sameSite"] == "Lax" and valid["httpOnly"] is True

    with pytest.raises(E2EError, match="url with path"):
        prepare_cookie_entry({"name": "a", "value": "b", "url": "https://app.example", "path": "/x"}, base_scheme="https", resolve_url=resolve)
    with pytest.raises(E2EError, match="expires"):
        prepare_cookie_entry({"name": "a", "value": "b", "url": "https://app.example", "expires": math.nan}, base_scheme="https", resolve_url=resolve)
    with pytest.raises(E2EError, match="http_only"):
        prepare_cookie_entry({"name": "a", "value": "b", "url": "https://app.example", "http_only": "yes"}, base_scheme="https", resolve_url=resolve)
    with pytest.raises(E2EError, match="same_site"):
        prepare_cookie_entry({"name": "a", "value": "b", "url": "https://app.example", "same_site": "Bogus"}, base_scheme="https", resolve_url=resolve)

    fake_page = Mock(url="https://app.example", context=Mock(pages=[], browser=None))
    browser_engine = BrowserEngine(fake_page, base_url="https://app.example")
    with WebSession(browser_engine, name="vp-check", app_identity="app", cache=CacheConfig(mode="off")) as session:
        for bad_w, bad_h in ((199, 600), (800, 4097), (True, 600), (800.5, 600)):
            with pytest.raises(E2EError, match="200 to 4096"):
                session.set_viewport(bad_w, bad_h)  # type: ignore[arg-type]

    rec = VideoRecorder(tmp_path / "rec", retain_on_failure=False, name="Checkout Flow!")
    assert rec._stem == "Checkout-Flow"
    with pytest.raises(E2EError, match="recording name"):
        VideoRecorder(tmp_path / "rec", retain_on_failure=False, name="   ")

    pv = ProviderVideo(lambda _t: {"url": "https://hosted.example/video.mp4", "media_type": "video/mp4"})
    segs = pv.stop()
    assert segs == (VideoSegment(path=None, started_at=pv.started_at, url="https://hosted.example/video.mp4", media_type="video/mp4"),)


def test_model_errors_tool_choice_patterns_and_unserved_model():
    assert MODEL_USER_AGENT.startswith("e2e-web/")
    assert is_forced_tool_choice_rejected(400, 'tool_choice: type "tool" and "any" are not supported for this model.')
    assert is_forced_tool_choice_rejected(400, "Thinking mode does not support this tool_choice")
    assert is_forced_tool_choice_rejected(422, 'only "auto" is supported for tool_choice')
    assert not is_forced_tool_choice_rejected(500, "tool_choice is not supported")

    err = mark_unserved_model(E2EError("MODEL_PROVIDER_FAILED", "forbidden"), "account cannot access this model")
    assert unserved_model_explanation(err) == "account cannot access this model"

    sent_bodies: list[dict] = []
    sent_headers: list[dict] = []
    executor = ChatCompletionsExecutor(
        endpoint="https://mock.provider/v1/chat/completions",
        model="deepseek-v4",
        api_key="sk-test",
        native_tools=True,
    )

    def fake_post(body: bytes, headers: dict[str, str], timeout: float) -> bytes:
        sent_bodies.append(json.loads(body))
        sent_headers.append(dict(headers))
        if len(sent_bodies) == 1:
            raise E2EError(
                "MODEL_PROVIDER_FAILED",
                "400",
                details={"status": 400, "body": "Thinking mode does not support this tool_choice"},
            )
        return json.dumps({
            "choices": [{
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "complete_step", "arguments": '{"summary":"all good"}'},
                    }],
                },
            }],
        }).encode()

    executor._post = fake_post  # type: ignore[method-assign]
    decision = executor.complete({"kind": "act", "instruction": "Finish"}, timeout=5.0)
    assert decision == {"summary": "all good", "done": True}
    assert sent_bodies[0]["tool_choice"] == "required"
    assert sent_bodies[1]["tool_choice"] == "auto"
    assert sent_headers[0]["User-Agent"] == MODEL_USER_AGENT


def test_autonomous_explore_records_findings_and_handles_budgets(tmp_path: Path):
    progress: list[str] = []
    scripted = iter([
        # Planner turn 1 -> step
        {"value": {"kind": "step", "title": "Check checkout total", "instruction": "Inspect cart total and report defects"}},
        # Act turn 1 -> call report_finding tool
        {
            "action": {
                "op": "tool",
                "name": FINDING_TOOL_NAME,
                "arguments": {
                    "title": "Checkout total displays $0.00",
                    "kind": "issue",
                    "severity": 5,
                    "expected": "Cart total reflects item prices",
                    "actual": 'Screen shows "Total: $0.00"',
                    "reproduction": ["Open dashboard", "Read total"],
                },
            }
        },
        # Act turn 2 -> done
        {"done": True, "summary": "Reported zero-total bug"},
        # Planner turn 2 -> done
        {"value": {"kind": "done", "summary": "Explored checkout and found 1 critical issue."}},
    ])
    engine = _StubEngine()
    with WebSession(
        engine,
        name="explore-unit",
        app_identity="app",
        executor=FunctionExecutor(lambda req, timeout: next(scripted)),
        cache=CacheConfig(mode="off"),
        artifacts_dir=tmp_path,
    ) as session:
        result = session.agent.explore(
            "Verify checkout totals",
            max_steps=4,
            timeout=30.0,
            on_progress=lambda ev: progress.append(ev["phase"]),
        )
        assert FINDING_TOOL_NAME not in session.tools  # cleaned up after explore

    assert result.ended == "done"
    assert len(result.steps) == 1 and result.steps[0].status == "passed"
    assert len(result.findings) == 1
    assert result.findings[0].title == "Checkout total displays $0.00"
    assert result.findings[0].severity == 5
    assert result.findings[0].path == "https://app.example/dashboard"
    assert "started" in progress and "finding" in progress and "finished" in progress


def test_explore_consecutive_failures_and_git_change_summary(tmp_path: Path):
    # Create tiny git repo to test read_explore_change
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=tmp_path, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()
    (tmp_path / "app.py").write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "update checkout math"], cwd=tmp_path, check=True, capture_output=True)

    change = read_explore_change(base_sha, cwd=tmp_path)
    assert change.files == ("app.py",)
    assert any("update checkout math" in line for line in change.commits)

    # 3 consecutive failing charters trigger consecutive-failures termination + closing summary
    scripted = iter([
        {"value": {"kind": "step", "title": "Charter 1", "instruction": "Try 1"}},
        {"blocked": "app down", "error_code": "APP_UNREACHABLE"},
        {"value": {"kind": "step", "title": "Charter 2", "instruction": "Try 2"}},
        {"blocked": "still down", "error_code": "APP_UNREACHABLE"},
        {"value": {"kind": "step", "title": "Charter 3", "instruction": "Try 3"}},
        {"blocked": "down again", "error_code": "APP_UNREACHABLE"},
        {"value": {"kind": "done", "summary": "App unreachable across 3 charters."}},
    ])
    engine = _StubEngine()
    with WebSession(
        engine,
        name="explore-fail-limit",
        app_identity="app",
        executor=FunctionExecutor(lambda req, timeout: next(scripted)),
        cache=CacheConfig(mode="off"),
    ) as session:
        res = session.agent.explore(max_steps=6, timeout=30.0, changed_since=base_sha, cwd=tmp_path)
    assert res.ended == "consecutive-failures"
    assert len(res.steps) == 3
    assert res.change is not None and res.change.files == ("app.py",)
    assert "unreachable" in res.summary.lower()

    # Validate ExploreState clipping and invalid options
    state = ExploreState("g" * 3000, ExploreBudgets(max_steps=2, timeout=10.0))
    assert len(state.goal) <= 2000
    with WebSession(engine, name="explore-invalid", app_identity="app", cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="max_steps"):
            session.agent.explore(max_steps=0)
        with pytest.raises(E2EError, match="non-empty string"):
            session.agent.explore("   ")

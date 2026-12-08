"""Real Chromium integration tests for WebScreen gestures, WebLocator actions, visual diffs, and StepExecutor."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from e2e_web import (
    AssertionFailed,
    CacheConfig,
    E2EError,
    ExecutorModelCall,
    ReplayStale,
    Secret,
    StepVerdict,
    Web,
)

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.getenv("E2E_WEB_BROWSER_TESTS") != "1", reason="enable browser tests"),
]


@pytest.fixture
def session(tmp_path: Path):
    with Web(test_id_attribute="data-qa") as web:
        with web.session(
            name="web-gaps-browser",
            app_identity="app",
            artifacts_dir=tmp_path / "artifacts",
            cache=CacheConfig(mode="off"),
            upload_roots=(tmp_path,),
        ) as opened:
            yield opened, tmp_path


def test_screen_gestures_and_locator_scroll_until_visible(session):
    sess, _tmp = session
    sess.page.set_content("""
        <style>
          body { margin: 0; }
          #pad { position: fixed; top: 10px; left: 10px; width: 140px; height: 60px; background: #eee; }
          #box { margin-top: 90px; height: 180px; overflow-y: auto; border: 1px solid #999; }
          .spacer { height: 700px; }
        </style>
        <div id="pad">pad</div>
        <div id="log"></div>
        <div id="box">
          <div class="spacer">top</div>
          <button id="deep-btn">Deep Item</button>
        </div>
        <script>
          const log = document.getElementById('log');
          const pad = document.getElementById('pad');
          pad.addEventListener('click', () => log.textContent += 'C');
          pad.addEventListener('dblclick', () => log.textContent += 'D');
          pad.addEventListener('pointerdown', (e) => { if (e.shiftKey) log.textContent += 'S'; });
          let downAt = 0;
          pad.addEventListener('mousedown', () => { downAt = performance.now(); });
          pad.addEventListener('mouseup', () => {
            if (performance.now() - downAt >= 120) log.textContent += 'L';
          });
        </script>
    """)
    sess.screen.tap_at(40, 30)
    sess.screen.double_tap_at({"x": 40, "y": 30})
    sess.screen.locator("#pad").long_press(duration=0.18)
    sess.screen.locator("#pad").click(modifiers=["Shift"])
    text = sess.screen.locator("#log").text_content()
    assert "C" in text and "D" in text and "L" in text and "S" in text

    container = sess.screen.locator("#box")
    deep = container.get_by_role("button", "Deep Item")
    container.scroll_until_visible(deep, direction="down", momentum="fast", timeout=5.0)
    assert deep.is_visible()
    assert "Deep Item" in sess.screen.debug()


def test_locator_stand_in_checkbox_radio_upload_chooser_and_secret_fill(session):
    sess, tmp_path = session
    sample = tmp_path / "hello.txt"
    sample.write_text("hello upload", encoding="utf-8")

    sess.page.set_content("""
        <style>
          .custom-check { display: inline-flex; align-items: center; position: relative; cursor: pointer; }
          .custom-check input { position: absolute; opacity: 0; width: 0; height: 0; z-index: -1; }
          .custom-check span { display: inline-block; padding: 6px 12px; background: #def; }
        </style>
        <label class="custom-check">
          <input id="agree" type="checkbox">
          <span>Agree Terms</span>
        </label>
        <label><input id="plan-a" name="plan" type="radio" checked> Plan A</label>
        <input id="hidden-file" type="file" style="display:none">
        <button id="upload-btn" onclick="document.getElementById('hidden-file').click()">Upload Doc</button>
        <div id="file-out"></div>
        <label>Password <input id="pw" type="password"></label>
        <select id="color"><option value="r">Red</option><option value="g">Green</option></select>
        <script>
          document.getElementById('hidden-file').addEventListener('change', (e) => {
            document.getElementById('file-out').textContent = e.target.files[0]?.name || '';
          });
        </script>
    """)

    checkbox = sess.screen.locator("#agree")
    checkbox.check()
    assert checkbox.is_checked()
    checkbox.uncheck()
    assert not checkbox.is_checked()

    with pytest.raises(E2EError, match="ACTION_FAILED"):
        sess.screen.locator("#plan-a").uncheck()

    sess.screen.locator("#upload-btn").set_input_files(sample)
    sess.expect(sess.screen.locator("#file-out")).to_have_text("hello.txt")

    pw_secret = Secret("user_pw", "my-very-secret-9981", purpose="password")
    sess.screen.locator("#pw").fill(pw_secret)
    assert sess.page.locator("#pw").evaluate("el => el.value") == "my-very-secret-9981"
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        sess.screen.locator("#pw").press_sequentially(pw_secret)  # type: ignore[arg-type]

    sess.screen.locator("#color").select_option("Green")
    sess.expect(sess.screen.locator("#color")).to_have_value("g")
    sess.screen.locator("#color").wait_for(state="visible")


def test_visual_diff_and_poll_history_artifacts_in_chromium(session):
    sess, tmp_path = session
    sess.page.set_content("<div id='box' style='width:40px;height:40px;background:#112233'></div>")
    baseline = tmp_path / "box.png"
    diff_out = tmp_path / "diff-out.png"
    target = sess.screen.locator("#box")

    sess.expect(target).to_have_screenshot(baseline, update=True)
    assert baseline.exists()

    sess.page.evaluate("() => { document.getElementById('box').style.background = '#ff0000'; }")
    with pytest.raises(AssertionFailed):
        sess.expect(target).to_have_screenshot(baseline, timeout=0.35, diff_path=diff_out)

    assert diff_out.exists()
    assert diff_out.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    events = sess.steps[-1].events
    assert any(event["category"] == "visual_diff" for event in events)
    assert any(event["category"] == "poll" for event in events)


@pytest.mark.parametrize("use_point", [False, True])
def test_step_executor_drives_real_chromium_session(tmp_path: Path, use_point: bool):
    class BrowserStepExecutor:
        name = "chromium-step-brain"

        def run_step(self, ctx):
            obs = ctx.observe(tree=True)
            btn = next(node for node in obs["nodes"] if node["name"] == "Increment")
            style = ctx.read_style(btn["id"], ["display"])
            assert style["display"]
            ctx.budgets.record_model_call(ExecutorModelCall(input_tokens=50, output_tokens=10, model_id="demo"))
            if use_point:
                hit = ctx.actions.hit_test(20, 16)
                assert hit["control"] == btn["id"]
                assert ctx.budgets.actions_used() == 0
                assert ctx.actions.tap_at(20, 16)["target"] == btn["id"]
            else:
                ctx.actions.tap(btn["id"])
                assert "Updated" in ctx.observe()["text"]
            return StepVerdict("passed", "incremented counter")

    with Web() as web:
        with web.session(
            name="step-exec-chromium",
            app_identity="app",
            executor=BrowserStepExecutor(),
            cache=CacheConfig(mode="off"),
            artifacts_dir=tmp_path,
        ) as sess:
            sess.page.set_content(
                """<button onclick="setTimeout(() => {
                    this.textContent = 'Updated';
                    document.querySelector('#n').textContent = '1';
                }, 180)">Increment</button><span id="n">0</span>"""
            )
            res = sess.agent.act("increment")
            assert res.actions == 1
            assert res.model_calls == 1
            assert sess.total_usage["total_tokens"] == 60
            sess.expect(sess.screen.locator("#n")).to_have_text("1")


def test_step_executor_records_replays_and_checks_version(tmp_path: Path):
    class Executor:
        name = "cache-aware"
        version = "1"
        calls = 0

        def run_step(self, ctx):
            self.calls += 1
            nodes = ctx.observe(tree=True)["nodes"]
            button = next(node for node in nodes if node["name"] == "Save")
            ctx.actions.tap(button["id"])
            return StepVerdict("passed", "saved")

    executor = Executor()
    options = {"name": "custom replay", "app_identity": "local", "executor": executor}
    cache = CacheConfig(directory=tmp_path, mode="read-write")
    html = """
        <button onclick="document.querySelector('output').textContent = 'Saved'">Save</button>
        <output>Ready</output>
    """
    with Web() as web:
        for mode in ("miss", "replay"):
            with web.session(**options, cache=cache) as sess:
                sess.page.set_content(html)
                result = sess.agent.act("Save the form")
                assert result.cache["mode"] == mode
                sess.expect(sess.screen.locator("output")).to_have_text("Saved")
        assert executor.calls == 1

        executor.version = "2"
        with web.session(**options, cache=CacheConfig(directory=tmp_path, strict=True)) as sess:
            sess.page.set_content(html)
            with pytest.raises(ReplayStale, match="executor_version"):
                sess.agent.act("Save the form")
        assert executor.calls == 1


def test_step_executor_receives_replayed_prefix_before_live_otp(tmp_path: Path):
    class Executor:
        name = "otp-step"
        entries = []

        def run_step(self, ctx):
            self.entries.append(ctx.replayed_prefix)
            if ctx.replayed_prefix is None:
                button = ctx.observe(tree=True)["nodes"][0]
                ctx.actions.tap(button["id"])
            nodes = ctx.observe(tree=True)["nodes"]
            code = next(node for node in nodes if node.get("purpose") == "one-time-code")
            ctx.actions.type(code["id"], f"24680{len(self.entries)}")
            return StepVerdict("passed", "entered code")

    executor = Executor()
    cache = CacheConfig(directory=tmp_path, mode="read-write")
    strict_cache = CacheConfig(directory=tmp_path, strict=True)
    with Web() as web:
        for index, options in enumerate((cache, cache, strict_cache), start=1):
            with web.session(name="otp", app_identity="local", executor=executor, cache=options) as sess:
                sess.page.set_content("""
                    <button onclick="this.remove(); document.querySelector('input').hidden = false">Show code</button>
                    <input aria-label="Code" autocomplete="one-time-code" hidden>
                """)
                result = sess.agent.act("Enter a runtime code")
                assert result.actions == 2
                assert sess.page.locator("input").input_value() == f"24680{index}"
                sess.expect(sess.screen.locator("input")).to_be_visible()
    assert executor.entries[0] is None
    for prefix in executor.entries[1:]:
        assert prefix is not None
        assert prefix.replayed_actions == ("click",)
        assert prefix.stop_reason == "gap"
    assert all("24680" not in entry.read_text() for entry in tmp_path.glob("*.json"))


def test_step_executor_does_not_repeat_a_dispatch_after_connection_loss(monkeypatch):
    class Executor:
        name = "single-dispatch"

        def run_step(self, ctx):
            button = next(node for node in ctx.observe(tree=True)["nodes"] if node["name"] == "Apply")
            ctx.actions.tap(button["id"])
            return StepVerdict("passed", "applied")

    with Web() as web:
        with web.session(
            name="uncertain action", app_identity="local", executor=Executor(),
            cache=CacheConfig(mode="off"),
        ) as sess:
            sess.page.set_content("""
                <button onclick="this.dataset.calls = Number(this.dataset.calls || 0) + 1">Apply</button>
            """)
            native_perform = sess.engine.perform
            connected = True

            def disconnect_after_dispatch(action, *, timeout):
                nonlocal connected
                native_perform(action, timeout=timeout)
                connected = False
                raise E2EError("BROWSER_CONNECTION_FAILED", "connection lost after dispatch")

            def reconnect(_deadline):
                nonlocal connected
                connected = True

            monkeypatch.setattr(sess.engine, "perform", disconnect_after_dispatch)
            monkeypatch.setattr(sess, "_cdp_connected", lambda: connected)
            monkeypatch.setattr(sess, "_reconnect", reconnect)
            with pytest.raises(E2EError, match="ACTION_MAY_HAVE_COMMITTED"):
                sess.agent.act("Apply once")
            assert sess.page.locator("button").get_attribute("data-calls") == "1"

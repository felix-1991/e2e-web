"""Chromium regressions for tracked queries, observations and safe assertions."""

import os
import re
import time

import pytest

from e2e_web import AssertionFailed, CacheConfig, E2EError, Secret, StepTimeout, StepVerdict, Web
from test_browser import _cdp_chromium

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.getenv("E2E_WEB_BROWSER_TESTS") != "1", reason="enable browser tests"),
]


@pytest.fixture
def session(tmp_path):
    with Web(test_id_attribute="data-qa") as web:
        with web.session(name="screen", app_identity="app", artifacts_dir=tmp_path, cache=CacheConfig(mode="off")) as opened:
            yield opened


def test_screen_composes_queries_across_frames_and_closed_shadow(session):
    session.page.set_content("""
        <ul><li>First <button>Remove</button></li><li>Second <button>Remove</button></li></ul>
        <iframe title="form" srcdoc='<label>Email<span aria-hidden="true">*</span><input></label>'></iframe>
        <div id="host"></div>
        <script>
          const root = document.querySelector('#host').attachShadow({mode:'closed'});
        root.innerHTML = '<button data-qa="shadow-close">\U000f0000 Open</button>';
          root.querySelector('button').onclick = event => event.target.textContent = 'Closed';
        </script>
    """)
    screen = session.screen
    rows = screen.get_by_role("listitem")
    remove = screen.get_by_role("button", "Remove")
    assert rows.filter(has=remove).count() == 2
    assert rows.filter(has_text="Second").get_by_text("Remove").is_visible()
    assert rows.last.text_content() == "Second Remove"
    assert rows.all_text_contents() == ["First Remove", "Second Remove"]
    assert screen.get_by_text("unknown").or_(remove).count() == 2

    snapshot = session.observe()
    observed_button = next(node for node in snapshot["nodes"] if node["name"] == "Remove")
    ref = {"by": "ref", "value": observed_button["id"], "observation": snapshot["id"]}
    email = screen.frame_locator('iframe[title="form"]').get_by_label("Email")
    email.fill("ada@example.test")
    trace = next(event["screen"] for event in session.steps[-1].events if event["category"] == "trace_screen")
    assert "ada@example.test" in trace["frames"][0]["tree"]
    assert session.read_style(ref, ["display"])["display"]
    session.expect(email).to_have_value("ada@example.test")
    display = screen.frame_locator("iframe").get_by_display_value(re.compile("^ADA", re.I))
    assert display.input_value() == "ada@example.test"

    shadow_button = screen.get_by_test_id(re.compile(r"^shadow-"))
    session.expect(screen.get_by_role("button", "Open")).to_be_visible()
    shadow_button.click()
    session.expect(shadow_button).to_have_text("Closed")
    assert "ada@example.test" in screen.tree()
    assert any(step.api == "locator.click" and step.status == "passed" for step in session.steps)
    assert any(event["category"] == "trace_screen" for step in session.steps for event in step.events)


def test_iframe_filters_and_union_share_a_document(session):
    session.page.set_content("""
        <iframe id="list" srcdoc='
            <ul><li>First <button>Remove</button></li><li>Second</li></ul>
        '></iframe>
    """)
    frame = session.screen.frame_locator("#list")
    rows = frame.get_by_role("listitem")
    button = session.screen.frame_locator("#list").get_by_role("button", "Remove")
    session.expect(button).to_be_visible(timeout=1)
    assert rows.filter(has=button).all_text_contents() == ["First Remove"]
    assert rows.filter(has_not=button).all_text_contents() == ["Second"]
    assert rows.or_(button).count() == 3
    with pytest.raises(E2EError, match="same document"):
        rows.or_(session.screen.locator("body"))


def test_iframe_visibility_is_shared_by_queries_reads_and_waits(session):
    session.page.set_content("<iframe id='outer'></iframe>")
    outer = session.page.frame_locator("#outer").locator("body")
    outer.evaluate("""body => {
        const frame = document.createElement('iframe');
        frame.srcdoc = '<button id="save">Save</button>';
        body.append(frame);
    }""")
    frame = session.screen.frame_locator("#outer").frame_locator("iframe")
    raw = frame.locator("#save")
    role = frame.get_by_role("button", "Save")
    visible_text = frame.get_by_text("Save", visible=True)
    raw.wait_for(timeout=1)
    session.page.locator("#outer").evaluate("iframe => iframe.hidden = true")

    assert raw.count() == 1
    assert raw.is_hidden()
    assert role.count() == 0
    assert visible_text.count() == 0
    session.expect(raw).to_be_hidden(timeout=1)
    session.expect(raw).to_be_attached(timeout=1)
    raw.wait_for(state="hidden", timeout=1)

    session.page.evaluate("setTimeout(() => document.querySelector('#outer').hidden = false, 200)")
    role.wait_for(timeout=2)
    assert raw.is_visible()
    assert visible_text.count() == 1

    session.page.locator("#outer").evaluate("""iframe => {
        iframe.hidden = true;
        setTimeout(() => iframe.hidden = false, 200);
    }""")
    native = session.page.frame_locator("#outer").frame_locator("iframe").locator("#save")
    native.evaluate("el => el.onclick = () => el.textContent = 'Saved'")
    role.click(timeout=2)
    session.expect(raw).to_have_text("Saved")


def test_locator_waits_for_an_iframe_to_mount(session):
    frame = session.screen.frame_locator("#late")
    button = frame.get_by_role("button", "Launch")
    assert button.count() == 0
    session.page.evaluate("""() => {
        setTimeout(() => {
            const frame = document.createElement('iframe');
            frame.id = 'late';
            frame.srcdoc = '<button onclick="this.textContent = &quot;Done&quot;">Launch</button>';
            document.body.append(frame);
        }, 100);
    }""")
    button.click(timeout=2)
    session.expect(frame.locator("button")).to_have_text("Done")


def test_state_assertion_options_and_noncheckable_negation(session):
    session.page.set_content("<button>Open</button><input aria-label='Code'>")
    button = session.screen.get_by_role("button")
    with pytest.raises(E2EError, match="does not take visible"):
        session.expect(button).to_be_enabled(visible=False)
    with pytest.raises(AssertionFailed, match="not checkable"):
        session.expect(button, timeout=0.15).not_.to_be_checked()
    with pytest.raises(AssertionFailed, match="no input value"):
        session.expect(button, timeout=0.15).not_.to_have_value("irrelevant")

    field = session.screen.get_by_label("Code")
    field.focus()
    session.expect(field).to_be_focused()
    field.blur()
    session.expect(field).not_to_be_focused(timeout=0.2)


def test_tracked_locator_budget_and_dispatch_in_popup_trigger(session):
    session.page.set_content("""
        <a href="about:blank" target="_blank">Open</a>
        <button>Duplicate</button><button>Duplicate</button>
    """)
    with pytest.raises(E2EError, match="LOCATOR_AMBIGUOUS"):
        session.screen.get_by_role("button", "Duplicate").click(timeout=0.5)
    with pytest.raises(StepTimeout):
        session.screen.get_by_role("button", "Missing").click(timeout=0.1)
    assert session.steps[-1].status == "failed"

    assert session.wait_for_popup(session.screen.get_by_role("link", "Open").click, timeout=2) > 1


def test_popup_wait_bounds_the_tracked_trigger(session):
    missing = session.screen.get_by_text("Missing")
    started = time.monotonic()
    with pytest.raises(StepTimeout):
        session.wait_for_popup(lambda: missing.click(timeout=2), timeout=0.15)
    assert time.monotonic() - started < 1
    assert session.screen.locator("body").is_visible(timeout=1)


def test_lazy_locator_is_rebuilt_after_cdp_reconnect(tmp_path):
    with _cdp_chromium(tmp_path / "cdp") as endpoint, Web(cdp_url=endpoint, reconnect_endpoint=endpoint) as web:
        with web.session(name="cdp screen", app_identity="app", cache=CacheConfig(mode="off")) as session:
            session.page.set_content("<button onclick='this.textContent = &quot;Saved&quot;'>Save</button>")
            button = session.screen.get_by_role("button")
            assert button.text_content() == "Save"
            web._browser.close()
            button.click()
            session.expect(button).to_have_text("Saved")
            assert session._connection_revision == 1


def test_secure_field_reads_and_matchers_are_denied(session):
    session.page.set_content("""
        <label>Passcode<input type="password"></label>
        <details open><summary>Details</summary></details>
        <select><option selected>First</option></select>
    """)
    session.fill_secret({"by": "css", "value": "input"}, Secret("pass", "private-value-74059"))
    session.page.locator("input").evaluate("el => el.type = 'text'")
    field = session.screen.get_by_label("Passcode")
    assert field.is_visible()
    assert session.screen.get_by_display_value("private-value-74059").count() == 0
    for read in (field.input_value, field.text_content, field.all_text_contents, lambda: field.get_attribute("type")):
        with pytest.raises(E2EError, match="POLICY_DENIED"):
            read()
    with pytest.raises(E2EError, match="POLICY_DENIED"):
        session.expect(field).not_.to_have_value("")
    with pytest.raises(E2EError, match="POLICY_DENIED"):
        session.expect_soft(field).to_have_attribute("type")
    with pytest.raises(E2EError, match="POLICY_DENIED"):
        session.expect(field).to_have_class("")
    assert session.assert_no_soft_errors() is None
    session.expect(session.screen.locator("summary")).to_be_expanded()
    session.expect(session.screen.locator("option")).to_be_selected()
    with pytest.raises(AssertionFailed, match="no node"):
        session.expect(session.screen.get_by_text("absent"), timeout=0.15).not_.to_have_text("text")


def test_locator_screenshot_baseline_keeps_secure_mask(session, tmp_path):
    session.page.set_content('<div id="form"><input type="password" value="old"></div>')
    baseline = tmp_path / "form.png"
    session.expect(session.screen.locator("#form")).to_have_screenshot(baseline, update=True)
    session.page.locator("input").fill("considerably-newer-value")
    session.page.locator("input").blur()
    session.expect(session.page.locator("#form")).to_have_screenshot(baseline, timeout=1)
    session.expect(session.screen).to_have_title("")


def test_semantic_state_reads_poll_for_a_delayed_locator(session):
    session.page.set_content("<main></main>")
    session.page.evaluate("""() => setTimeout(() => {
        document.querySelector('main').innerHTML = '<input type="checkbox" checked>';
    }, 100)""")
    assert session.screen.get_by_role("checkbox").is_checked(timeout=1)
    with pytest.raises(StepTimeout):
        session.screen.get_by_role("button").is_enabled(timeout=0.1)


def test_direct_input_is_bounded_without_retrying_dispatch(session, monkeypatch):
    import asyncio

    presses = []

    async def press(key, delay):
        assert delay is None
        presses.append(key)
        await asyncio.Event().wait()

    monkeypatch.setattr(session.page.keyboard._impl_obj, "press", press)
    started = time.monotonic()
    with pytest.raises(E2EError, match="ACTION_MAY_HAVE_COMMITTED"):
        session.keyboard.press("Enter", timeout=0.1)
    assert time.monotonic() - started < 1
    assert presses == ["Enter"]
    assert session.screen.locator("body").is_visible(timeout=1)


@pytest.mark.parametrize("status", ["passed", "failed"])
def test_executor_assert_screenshot_covers_both_verdicts(tmp_path, status):
    from pathlib import Path

    class Judge:
        name = "test-judge"
        version = "1"

        def run_step(self, context):
            return StepVerdict(status, summary="expected verdict")

    with (
        Web() as host,
        host.session(name="assert capture", app_identity="app", judge=Judge(), artifacts_dir=tmp_path) as session,
    ):
        session.page.set_content("<input type='password' value='private'>")
        if status == "failed":
            with pytest.raises(AssertionFailed, match="expected verdict"):
                session.agent.assert_("Check the form", screenshot=True, vision=False)
        else:
            session.agent.assert_("Check the form", screenshot=True, vision=False)
        screenshot = Path(session.steps[-1].screenshot)
        assert screenshot.parent == tmp_path
        assert screenshot.read_bytes().startswith(b"\x89PNG")

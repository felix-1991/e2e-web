"""Real Chromium integration tests for final Web parity features."""

from __future__ import annotations

import os
import re

import pytest

from e2e_web import AssertionFailed, CacheConfig, Web

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(
        os.environ.get("E2E_WEB_BROWSER_TESTS") != "1",
        reason="Set E2E_WEB_BROWSER_TESTS=1 to run Chromium integration tests",
    ),
]


def test_tracked_screenshot_scrolls_and_clips_to_the_visible_viewport(tmp_path):
    from e2e_web._utils import png_size

    with Web(headless=True) as web, web.session(
        name="viewport-screenshot", app_identity="parity", viewport=(400, 240),
        cache=CacheConfig(mode="off"),
    ) as session:
        session.page.set_content("""
            <div style="height:900px"></div>
            <div id="panel" style="width:100px;height:500px;background:green"></div>
        """)
        baseline = tmp_path / "panel.png"
        panel = session.screen.locator("#panel")
        session.expect(panel).to_have_screenshot(baseline, update=True, timeout=2)
        assert session.evaluate("() => window.scrollY") > 0
        assert png_size(baseline.read_bytes()[:24]) == (100, 240)
        session.page.locator("#panel").evaluate("el => el.style.display = 'none'")
        with pytest.raises(AssertionFailed, match="no visible screenshot target"):
            session.expect(panel).not_.to_have_screenshot(baseline, timeout=0.2)


def test_role_accessible_name_focus_and_shadow_focus_expectations():
    html = """<!doctype html>
    <main>
      <img id="hero" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="Company Logo" />
      <button id="save">  Save   Draft  </button>
      <label for="secret-pw">Passphrase</label>
      <input id="secret-pw" type="password" value="hunter2" />
      <div id="shadow-host"></div>
      <script>
        const host = document.getElementById('shadow-host');
        const root = host.attachShadow({ mode: 'closed' });
        const input = document.createElement('input');
        input.setAttribute('aria-label', 'Shadow Field');
        root.appendChild(input);
      </script>
    </main>"""
    with Web(headless=True) as web:
        with web.session(
            name="semantic-matchers",
            app_identity="parity-final",
            cache=CacheConfig(mode="off"),
        ) as session:
            session.page.set_content(html)
            hero = session.screen.locator("#hero")
            session.expect(hero).to_have_role("image")
            session.expect(hero).to_have_role("img")
            session.expect(hero, negation_grace=0.05).not_.to_have_role("button")

            save = session.screen.locator("#save")
            session.expect(save).to_have_role("button")
            session.expect(save).to_have_accessible_name("Save Draft")
            session.expect(save).to_have_accessible_name("save draft", ignore_case=True)
            session.expect(save).to_have_accessible_name(re.compile(r"draft$", re.I))

            # Accessible name is allowed on password fields (never withheld like value/text)
            pw = session.screen.locator("#secret-pw")
            session.expect(pw).to_have_accessible_name("Passphrase")

            # Shadow-piercing focus expectation
            shadow_input = session.screen.get_by_label("Shadow Field")
            shadow_input.focus()
            session.expect(shadow_input).to_be_focused()
            shadow_input.blur()
            session.expect(shadow_input, negation_grace=0.05).not_.to_be_focused()

            with pytest.raises(AssertionFailed, match="hero check: expect.to_have_role"):
                session.expect(hero, message="hero check").to_have_role("button", timeout=0.15)


def test_screenshot_mask_locators_and_set_input_files_clear(tmp_path):
    html = """<!doctype html>
    <style>
      body { margin: 0; font: 16px sans-serif; background: #fff; }
      #card { width: 260px; padding: 12px; background: #f2f4f8; }
      #clock { display: inline-block; width: 120px; height: 24px; background: #222; color: #fff; }
    </style>
    <div id="card">
      <div>Static Header</div>
      <div id="clock">12:00:01</div>
      <input id="uploader" type="file" />
    </div>"""
    sample_file = tmp_path / "note.txt"
    sample_file.write_text("hello", encoding="utf-8")
    baseline = tmp_path / "card.png"

    with Web(headless=True) as web:
        with web.session(
            name="mask-and-upload",
            app_identity="parity-final",
            upload_roots=(tmp_path,),
            viewport=(640, 480),
            cache=CacheConfig(mode="off"),
        ) as session:
            session.page.set_content(html)
            assert session.evaluate("({w: window.innerWidth, h: window.innerHeight})") == {"w": 640, "h": 480}

            card = session.screen.locator("#card")
            clock = session.screen.locator("#clock")
            session.expect(card).to_have_screenshot(baseline, mask=[clock], mask_color="#00ff00", update=True, interval=0.02)

            # Mutate the dynamic clock region dramatically; with mask=[clock], comparison still passes
            session.evaluate(
                "() => { const el = document.getElementById('clock'); el.textContent = '99:99:99'; el.style.background = '#e11d48'; }"
            )
            session.expect(card).to_have_screenshot(baseline, mask=[clock], mask_color="#00ff00", interval=0.02)

            # Without masking the clock, the screenshot differs
            with pytest.raises(AssertionFailed):
                session.expect(card).to_have_screenshot(baseline, timeout=0.15, interval=0.02)

            # set_input_files attaches and set_input_files([]) clears cleanly
            uploader = session.screen.locator("#uploader")
            uploader.set_input_files(sample_file)
            assert session.evaluate("document.getElementById('uploader').files.length") == 1
            uploader.set_input_files([])
            assert session.evaluate("document.getElementById('uploader').files.length") == 0

            # wait_for records a poll diagnostic event
            card.wait_for(state="visible", timeout=2.0)
            poll_events = [ev for ev in session.steps[-1].events if ev.get("category") == "poll"]
            assert poll_events and poll_events[-1]["status"] == "passed"

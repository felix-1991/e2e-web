"""Real Chromium browser tests for Round 7 web parity additions."""

from __future__ import annotations

import os
from pathlib import Path
import re

import pytest

from e2e_web import AssertionFailed, E2EError, Web

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(
        os.environ.get("E2E_WEB_BROWSER_TESTS") != "1",
        reason="set E2E_WEB_BROWSER_TESTS=1 to run real browser parity tests",
    ),
]


def test_evaluate_resists_tampered_page_builtins():
    with Web() as web, web.session(name="tampered-eval", app_identity="app") as s:
        s.page.set_content("""
            <script>
              window.JSON = null;
              window.__val = { answer: 42, ok: true };
            </script>
        """)
        assert s.evaluate("() => window.__val") == {"answer": 42, "ok": True}
        assert s.evaluate("(n) => ({ doubled: n * 2 })", 21) == {"doubled": 42}


def test_borrowed_page_custom_test_id_regex_query():
    with Web() as web, web.session(name="host-page", app_identity="app") as host_s:
        borrowed = host_s.page.context.new_page()
        borrowed.set_content("""
            <button data-qa="order-101-buy">Buy One</button>
            <button data-qa="order-202-cancel">Cancel</button>
        """)
        try:
            with Web.attach(borrowed, name="borrowed-qa", app_identity="app", test_id_attribute="data-qa") as s:
                btn = s.screen.get_by_test_id(re.compile(r"^order-\d+-buy$"))
                assert btn.count() == 1
                assert btn.text_content() == "Buy One"
                s.expect(btn).to_be_visible()
        finally:
            borrowed.close()


def test_semantic_locator_state_reads_aria_and_non_checkable():
    with Web() as web, web.session(name="semantic-reads", app_identity="app") as s:
        s.page.set_content("""
            <button id="aria-dis" aria-disabled="true">Disabled Aria</button>
            <button id="ok-btn">Enabled</button>
            <div id="custom-cb" role="checkbox" aria-checked="true">Agree</div>
            <div id="not-cb">Plain text</div>
        """)
        assert s.screen.locator("#aria-dis").is_disabled() is True
        assert s.screen.locator("#aria-dis").is_enabled() is False
        assert s.screen.locator("#ok-btn").is_enabled() is True
        assert s.screen.locator("#custom-cb").is_checked() is True
        with pytest.raises(E2EError, match="not checkable") as exc_info:
            s.screen.locator("#not-cb").is_checked()
        assert exc_info.value.code == "ACTION_FAILED"


def test_init_script_path_mapping_and_permissions_mapping(tmp_path: Path):
    boot_js = tmp_path / "boot.js"
    boot_js.write_text("window.__bootedByMap = 'session';", encoding="utf-8")
    extra_js = tmp_path / "extra.js"
    extra_js.write_text("window.__extraByMap = 'added';", encoding="utf-8")

    with Web() as web, web.session(
        name="map-init-perms",
        app_identity="app",
        init_scripts={"path": boot_js},
        permissions={"clipboard-read": "grant"},
    ) as s:
        s.page.set_content("<p>first</p>")
        assert s.evaluate("() => window.__bootedByMap") == "session"

        s.add_init_script({"path": str(extra_js)})
        assert s.steps[-1].instruction == "add init script (extra.js)"
        s.new_tab()
        assert s.evaluate("() => window.__extraByMap") == "added"


def test_screenshot_scoped_screen_rejected_and_create_missing_unreviewed_guard(tmp_path: Path):
    baseline = tmp_path / "panel.png"
    with Web() as web, web.session(name="shot-guard", app_identity="app") as s:
        s.page.set_content("""
            <div id="panel" style="width:120px;height:60px;background:#2266aa;color:white">Panel</div>
            <iframe id="child" srcdoc="<p>Inner</p>"></iframe>
        """)
        frame_screen = s.screen.frame_locator("#child")
        with pytest.raises(E2EError, match="whole screen or one locator"):
            s.expect(frame_screen).to_have_screenshot(baseline)

        # create_missing writes the baseline, then fails asking the caller to review it
        with pytest.raises(AssertionFailed, match="for review and re-run"):
            s.expect(s.screen.locator("#panel")).to_have_screenshot(baseline, create_missing=True)
        assert baseline.is_file()

        # Re-asserting against the unreviewed baseline in the same session fails (both positive and negated)
        with pytest.raises(AssertionFailed, match="not reviewed yet"):
            s.expect(s.screen.locator("#panel")).to_have_screenshot(baseline)
        with pytest.raises(AssertionFailed, match="not reviewed yet"):
            s.expect(s.screen.locator("#panel")).not_.to_have_screenshot(baseline)

    # A fresh session after review passes cleanly against the saved baseline
    with Web() as web, web.session(name="shot-reviewed", app_identity="app") as s2:
        s2.page.set_content("""
            <div id="panel" style="width:120px;height:60px;background:#2266aa;color:white">Panel</div>
        """)
        s2.expect(s2.screen.locator("#panel")).to_have_screenshot(baseline)


def test_observed_accessible_names_preserve_whitespace_only_contributions():
    with Web() as web, web.session(name="accessible-name-fallback", app_identity="test") as session:
        session.page.set_content("""
            <button data-testid="inline"><span title="Inline tooltip"><svg width="10" height="10"></svg></span></button>
            <button data-testid="block"><span title="Block tooltip" style="display:flex"><svg width="10" height="10"></svg></span></button>
            <button data-testid="reference" aria-labelledby="label">Own text</button>
            <span id="label" title="Reference title"> </span>
        """)
        observed = {node.get("test_id"): node["name"] for node in session.observe()["nodes"]}
        assert observed["inline"] == "Inline tooltip"
        assert observed["block"] == ""
        assert observed["reference"] == ""

"""Browser lifecycle regressions for retained tabs and interrupted reads."""

import os

import pytest

from e2e_web import E2EError, Web
from test_browser import _cdp_chromium

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.getenv("E2E_WEB_BROWSER_TESTS") != "1", reason="set E2E_WEB_BROWSER_TESTS=1"),
]


def test_retained_tab_handle_follows_the_same_cdp_target_after_recovery(tmp_path):
    with _cdp_chromium(tmp_path / "tabs") as endpoint, Web(cdp_url=endpoint, reconnect_endpoint=endpoint) as web:
        with web.session(name="recovered-tab", app_identity="test") as session:
            initial = session.tab()
            session.page.set_content("<title>Original</title>")
            second = session.tab(session.new_tab())
            session.page.set_content("<title>Second</title>")
            web._browser.close()
            assert second.title(timeout=6) == "Second"
            assert session.tab() is second
            assert initial.title() == "Original"
            initial.activate()
            assert initial.is_active and not second.is_closed
            second.close()
            assert second.is_closed


def test_tab_handles_cannot_act_on_a_recycled_number_after_reset():
    with Web() as web, web.session(name="recycled-tab", app_identity="test") as session:
        previous = session.tab()
        session.reset()
        assert session.tab().number == previous.number
        assert previous.is_closed and not previous.is_active
        with pytest.raises(E2EError, match="tab is already closed"):
            previous.activate()
        with pytest.raises(E2EError, match="tab is already closed"):
            previous.close()
        assert session.tab().is_active


def test_tab_close_follows_the_opener_chain_after_intermediate_tab_closes():
    with Web() as web, web.session(name="tab-opener-chain", app_identity="test") as session:
        ancestor = session.tab()
        unrelated = session.tab(session.new_tab())
        ancestor.activate()
        middle = session.tab(session.wait_for_popup(lambda: session.evaluate("void open('about:blank')")))
        leaf = session.tab(session.wait_for_popup(lambda: session.evaluate("void open('about:blank')")))
        unrelated.activate()
        leaf.activate()
        middle.close()
        session.page.close()
        assert leaf.is_closed
        assert ancestor.is_active


def test_read_retries_on_the_surviving_tab_when_the_active_tab_closes(monkeypatch):
    from e2e_web import session_browser

    with Web() as web, web.session(name="tab-read", app_identity="test") as session:
        session.page.set_content("<title>Survivor</title>")
        session.new_tab()
        closing = session.page
        read_title = session_browser.read_page_title

        def close_during_read(page, timeout):
            if page is closing:
                page.close()
            return read_title(page, timeout)

        monkeypatch.setattr(session_browser, "read_page_title", close_during_read)
        assert session.title() == "Survivor"

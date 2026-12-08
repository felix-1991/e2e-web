"""Real Chromium browser regression tests for Round-8 full upstream Web parity fixes."""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import threading
import time

import pytest

from e2e_web import AssertionFailed, CacheConfig, E2EError, StepTimeout, Web

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(
        os.environ.get("E2E_WEB_BROWSER_TESTS") != "1",
        reason="Set E2E_WEB_BROWSER_TESTS=1 to run Chromium integration tests",
    ),
]


@contextmanager
def _serve_html(pages: dict[str, str]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow":
                time.sleep(1.5)
                body = b"slow-ok"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = pages.get(self.path, "<h1>Not Found</h1>").encode()
            self.send_response(200 if self.path in pages else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def test_semantic_visibility_accname_shadow_and_roles():
    html = """<!doctype html>
    <html>
    <head><title>  Hello   World  </title></head>
    <body>
      <div id="vis-wrap" style="display: contents; visibility: hidden;">
        <button id="vis-child" style="visibility: visible;">Visible Through Contents</button>
      </div>
      <div id="cv-box" style="content-visibility: hidden; width: 80px; height: 20px;">
        <span id="cv-inner">Skipped Inner</span>
      </div>
      <div id="inert-wrap" inert><button id="inert-btn">Inert Button</button></div>
      <button id="svg-btn">
        <svg role="presentation" width="16" height="16"><title>Search Items</title></svg>
      </button>
      <span id="pua-lbl">\uE001</span>
      <button id="pua-btn" aria-labelledby="pua-lbl" title="Settings Menu"></button>
      <img id="dec-img" alt="" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" />
      <details id="det" open><summary>More info</summary><p>Detail body</p></details>
      <div role="listbox">
        <div id="opt-a" role="option" aria-checked="true">Option A</div>
        <div id="opt-b" role="option" aria-selected="true">Option B</div>
      </div>
      <div id="ce" contenteditable="true">\uFEFF</div>
      <a id="qlink" href="https://example.com/items?token=secret#sec">Items</a>
      <a id="mlink" href="mailto:user@example.com?subject=secret">Mail</a>
      <div id="cls-box" class="alpha   beta">Styled</div>
      <div id="host"></div>
      <script>
        const host = document.getElementById('host');
        const sr = host.attachShadow({ mode: 'open' });
        sr.innerHTML = '<input id="inner-in" value="shadow-val" />';
      </script>
    </body>
    </html>"""
    with _serve_html({"/": html}) as base_url, Web(headless=True) as web:
        with web.session(name="sem-r8", app_identity="r8", base_url=base_url, cache=CacheConfig(mode="off")) as s:
            s.goto("/")
            # display: contents + visibility: hidden ancestor with visibility: visible child
            s.expect(s.screen.locator("#vis-child")).to_be_visible()
            # content-visibility: hidden own box visible, inner child hidden
            s.expect(s.screen.locator("#cv-box")).to_be_visible()
            s.expect(s.screen.locator("#cv-inner")).not_.to_be_visible()
            # renderedVisible still reports inert element as visually rendered
            s.expect(s.screen.locator("#inert-btn")).to_be_visible()
            # <details open> reports expanded state
            s.expect(s.screen.locator("#det")).to_be_expanded()
            # option role checkable via aria-checked and selectable via aria-selected
            s.expect(s.screen.locator("#opt-a")).to_be_checked()
            s.expect(s.screen.locator("#opt-b")).to_be_selected()
            # contenteditable strips leading \uFEFF
            assert s.screen.locator("#ce").input_value() == ""
            # Whitespace normalization on title and class
            s.expect(s).to_have_title("Hello World")
            s.expect(s.screen.locator("#cls-box")).to_have_class("alpha beta")
            # to_be_focused rejects shadow host when inner input is focused
            s.evaluate("document.getElementById('host').shadowRoot.getElementById('inner-in').focus()")
            s.expect(s.screen.locator("#host")).not_.to_be_focused(timeout=0.3)
            # accname.js + semantic.js observation checks
            obs = s.observe()
            button_names = {n["name"] for n in obs["nodes"] if n["role"] == "button"}
            # <svg role="presentation"><title> names enclosing button
            assert "Search Items" in button_names
            # PUA-only aria-labelledby falls back to title
            assert "Settings Menu" in button_names
            # Decorative <img alt=""> is omitted as presentation
            assert not any(n["role"] == "img" for n in obs["nodes"])
            # href redaction in observation nodes
            links = {n["name"]: n.get("attributes", {}).get("href") for n in obs["nodes"] if n["role"] == "link"}
            assert links.get("Items") == "https://example.com/items?…#…"
            assert links.get("Mail") == "mailto:user@example.com?…"


def test_locator_guards_uploads_aria_radio_and_route_timeout(tmp_path: Path):
    html = """<!doctype html>
    <main>
      <input id="up" type="file" />
      <button id="no-chooser" type="button">No Upload</button>
      <div id="aria-radio" role="radio" aria-checked="true" tabindex="0">Choice A</div>
      <a id="go-next" href="/next">Go Next</a>
      <button id="fetch-slow" onclick="fetch('/slow').then(() => document.body.dataset.done = '1')">Fetch Slow</button>
    </main>"""
    next_html = "<!doctype html><h1>Next Page</h1>"
    sample_file = tmp_path / "outside.txt"
    sample_file.write_text("hello", encoding="utf-8")

    with _serve_html({"/": html, "/next": next_html}) as base_url, Web(headless=True) as web:
        with web.session(name="loc-r8", app_identity="r8", base_url=base_url, cache=CacheConfig(mode="off")) as s:
            s.goto("/")
            # Invalid locator guards
            with pytest.raises(E2EError, match="INVALID_LOCATOR"):
                s.screen.locator("*css=div")
            with pytest.raises(E2EError, match="INVALID_LOCATOR"):
                s.screen.locator("button").filter()
            with pytest.raises(E2EError, match="INVALID_LOCATOR"):
                s.screen.locator("button").nth(-1)
            # Deterministic set_input_files works outside upload_roots
            s.screen.locator("#up").set_input_files(sample_file)
            assert s.evaluate("document.getElementById('up').files.length") == 1
            # Missing file chooser raises ACTION_FAILED
            with pytest.raises(E2EError, match="ACTION_FAILED"):
                s.screen.locator("#no-chooser").set_input_files(sample_file, timeout=0.5)
            # Unchecking ARIA radio gives ACTION_FAILED with radio hint
            with pytest.raises(E2EError, match="radio"):
                s.screen.locator("#aria-radio").uncheck(timeout=0.5)
            # wait_for_url does not hide app-triggered navigations from app_log
            s.screen.locator("#go-next").click()
            s.wait_for_url(re.compile(r"/next$"))
            # route.fetch honors session timeout budget and raises StepTimeout
            s.goto("/")
            caught: list[Exception] = []

            def intercept(route_obj):
                try:
                    route_obj.fetch(timeout=0.15)
                except Exception as exc:
                    caught.append(exc)
                    route_obj.abort()

            s.route("**/slow", intercept)
            s.screen.locator("#fetch-slow").click()
            deadline = time.monotonic() + 3.0
            while not caught and time.monotonic() < deadline:
                s.evaluate("1")
                time.sleep(0.05)
            assert caught and isinstance(caught[0], StepTimeout)

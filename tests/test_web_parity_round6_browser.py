"""Real Chromium browser tests for round-6 Web parity features."""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import threading
import time

import pytest

from e2e_web import (
    AssertionFailed,
    CacheConfig,
    E2EError,
    FINDING_TOOL_NAME,
    FunctionExecutor,
    Web,
)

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


def test_tracked_locator_visibility_attached_enabled_checked_and_count():
    html = """<!doctype html>
    <main>
      <div id="ghost" style="display: contents; visibility: hidden;"><span>Ghost text</span></div>
      <button id="toggle-btn" onclick="
        const el = document.getElementById('status');
        el.hidden = !el.hidden;
      ">Toggle</button>
      <div id="status" hidden>Ready</div>
      <input id="agree" type="checkbox" aria-label="Agree to terms" />
      <button id="disabled-btn" disabled>Locked</button>
      <ul id="items">
        <li data-testid="row">One</li>
        <li data-testid="row">Two</li>
      </ul>
      <button id="add-row" onclick="
        setTimeout(() => {
          const li = document.createElement('li');
          li.setAttribute('data-testid', 'row');
          li.textContent = 'Three';
          document.getElementById('items').appendChild(li);
        }, 80);
      ">Add row</button>
      <button id="remove-temp" onclick="
        setTimeout(() => document.getElementById('temp')?.remove(), 60);
      ">Remove</button>
      <div id="temp">Temporary</div>
      <div id="dbl-out">0</div>
      <button id="dbl-btn" ondblclick="document.getElementById('dbl-out').textContent = '2'">Double</button>
      <input id="key-in" aria-label="Key input" onkeydown="if (event.key === 'Enter') this.dataset.hit = 'yes'" />
    </main>"""
    with Web(headless=True) as web:
        with web.session(
            name="tracked-matchers",
            app_identity="parity-r6",
            cache=CacheConfig(mode="off"),
        ) as session:
            session.page.set_content(html)

            # display:contents + visibility:hidden is hidden by semantic visibility
            ghost = session.screen.locator("#ghost")
            session.expect(ghost).to_be_hidden(timeout=1.0)
            session.expect(ghost).to_be_visible(visible=False, timeout=1.0)

            # Async visibility toggle + SampleHistory poll event
            status = session.screen.locator("#status")
            session.expect(status).to_be_hidden(timeout=1.0)
            session.screen.get_by_role("button", "Toggle").click()
            session.expect(status).to_be_visible(timeout=2.0)
            assert any(ev["category"] == "poll" for ev in session.steps[-1].events)

            # Negation grace on not_.to_be_visible()
            started = time.monotonic()
            session.expect(ghost, negation_grace=0.25).not_.to_be_visible(timeout=1.5)
            assert time.monotonic() - started >= 0.2

            # Enabled / disabled
            disabled_btn = session.screen.locator("#disabled-btn")
            session.expect(disabled_btn).to_be_disabled(timeout=1.0)
            session.expect(disabled_btn).to_be_enabled(enabled=False, timeout=1.0)
            session.expect(session.screen.locator("#toggle-btn")).to_be_enabled(timeout=1.0)

            # Checked / unchecked + non-checkable failure
            agree = session.screen.get_by_label("Agree to terms")
            session.expect(agree).to_be_checked(checked=False, timeout=1.0)
            agree.check()
            session.expect(agree).to_be_checked(timeout=1.0)
            with pytest.raises(AssertionFailed):
                session.expect(session.screen.locator("#toggle-btn")).to_be_checked(timeout=0.3)

            # Attached / detached
            temp = session.screen.locator("#temp")
            session.expect(temp).to_be_attached(timeout=1.0)
            session.screen.get_by_role("button", "Remove").click()
            session.expect(temp).to_be_attached(attached=False, timeout=2.0)

            # to_have_count with dynamic list update
            rows = session.screen.get_by_test_id("row")
            session.expect(rows).to_have_count(2, timeout=1.0)
            session.screen.get_by_role("button", "Add row").click()
            session.expect(rows).to_have_count(3, timeout=2.0)
            assert any(ev["category"] == "poll" for ev in session.steps[-1].events)

            # LOCATOR_AMBIGUOUS with custom message prefix
            with pytest.raises(E2EError, match="row check: locator matched multiple elements"):
                session.expect(rows, message="row check").to_be_visible(timeout=0.5)

            # WebLocator.dblclick alias & key grammar validation on press()
            session.screen.locator("#dbl-btn").dblclick()
            session.expect(session.screen.locator("#dbl-out")).to_have_text("2", timeout=1.0)

            key_in = session.screen.get_by_label("Key input")
            key_in.press("Enter")
            session.expect(key_in).to_have_attribute("data-hit", "yes", timeout=1.0)
            with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
                key_in.press("NotAValidKeyName")


def test_clear_state_viewport_and_live_browser_explore(tmp_path: Path):
    html = """<!doctype html>
    <main>
      <h1>Checkout</h1>
      <p data-testid="total">Total: $0.00</p>
      <button onclick="localStorage.setItem('cart', 'filled')">Fill cart</button>
    </main>"""

    scripted = iter([
        {"value": {"kind": "step", "title": "Inspect checkout", "instruction": "Check total on page"}},
        {
            "action": {
                "op": "tool",
                "name": FINDING_TOOL_NAME,
                "arguments": {
                    "title": "Zero total on checkout",
                    "kind": "issue",
                    "severity": 4,
                    "expected": "Non-zero checkout total",
                    "actual": "Total: $0.00",
                    "reproduction": ["Open /checkout.html"],
                },
            }
        },
        {"done": True, "summary": "Reported checkout bug"},
        {"value": {"kind": "done", "summary": "Found 1 bug on checkout."}},
    ])

    with _serve_html({"/checkout.html": html}) as base_url, Web(headless=True) as web:
        with web.session(
            name="explore-browser",
            app_identity="parity-r6",
            base_url=base_url,
            executor=FunctionExecutor(lambda req, timeout: next(scripted)),
            cache=CacheConfig(mode="off"),
            artifacts_dir=tmp_path,
        ) as session:
            session.goto("/checkout.html")
            session.set_viewport(900, 650)
            assert session.evaluate("({w: window.innerWidth, h: window.innerHeight})") == {"w": 900, "h": 650}

            session.screen.get_by_role("button", "Fill cart").click()
            assert session.evaluate("localStorage.getItem('cart')") == "filled"
            session.clear_state()
            session.goto("/checkout.html")
            assert session.evaluate("localStorage.getItem('cart')") is None

            result = session.agent.explore("Check checkout page for defects", max_steps=3, timeout=30.0)
            assert result.ended == "done"
            assert len(result.findings) == 1
            finding = result.findings[0]
            assert finding.title == "Zero total on checkout"
            assert finding.screenshot is not None and Path(finding.screenshot).is_file()
            assert Path(finding.screenshot).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

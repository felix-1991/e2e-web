"""Real Chromium & CDP integration tests for Web parity fixes."""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import pytest

from e2e_web import (
    AssertionFailed,
    BrowserLease,
    CacheConfig,
    E2EError,
    FunctionExecutor,
    StepTimeout,
    Web,
)
from test_browser import _cdp_chromium

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.getenv("E2E_WEB_BROWSER_TESTS") != "1", reason="enable browser tests"),
]


@contextmanager
def _http_server(routes: dict[str, tuple[int, str, str]], *, host: str = "127.0.0.1"):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, content_type, body = routes.get(self.path, (404, "text/plain", "not found"))
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((host, 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_cdp_reconnect_never_reexecutes_evaluate_side_effect(tmp_path, monkeypatch):
    with _cdp_chromium(tmp_path / "eval-once") as endpoint:
        with Web(cdp_url=endpoint, reconnect_endpoint=endpoint) as web:
            with web.session(name="eval-once", app_identity="app", cache=CacheConfig(mode="off")) as s:
                s.page.set_content("<div id='c'>0</div><script>window.count = 0;</script>")
                original_eval = s.engine.evaluate
                dropped = {"done": False}

                def drop_after_side_effect(expr, arg=None, *, timeout=5):
                    # Execute the real JS side effect once, then drop the CDP connection.
                    result = original_eval(expr, arg, timeout=timeout)
                    if not dropped["done"]:
                        dropped["done"] = True
                        web._browser.close()
                        raise E2EError("EVALUATE_FAILED", "transport closed after script ran")
                    return result

                monkeypatch.setattr(s.engine, "evaluate", drop_after_side_effect)
                with pytest.raises(E2EError) as caught:
                    s.evaluate("() => { window.count += 1; return window.count; }", timeout=5)
                assert caught.value.code == "ACTION_MAY_HAVE_COMMITTED"

                # Restore real evaluate and verify the side effect happened ONLY ONCE.
                monkeypatch.setattr(s.engine, "evaluate", original_eval)
                assert s.evaluate("() => window.count", timeout=5) == 1


def test_wait_for_url_exact_matching_and_cache_confirmation(tmp_path):
    routes = {
        "/": (200, "text/html", "<a href='/p?x=1'>Go target</a><a href='/pXx=1'>Go decoy</a>"),
        "/p?x=1": (200, "text/html", "<h1>Target Page</h1>"),
        "/pXx=1": (200, "text/html", "<h1>Decoy Page</h1>"),
    }
    cache_dir = tmp_path / "cache"
    with _http_server(routes) as base, Web() as web:
        # P1-2: /p?x=1 must NOT match /pXx=1
        with web.session(name="url-decoy", app_identity="app", base_url=base, cache=CacheConfig(mode="off")) as s:
            s.goto("/pXx=1")
            with pytest.raises(StepTimeout):
                s.wait_for_url("/p?x=1", timeout=0.25)
            assert s.wait_for_url("/pXx=1", timeout=0.5) == f"{base}/pXx=1"

        # P1-3: wait_for_url() confirms a preceding recorded act
        def decide(req, *, timeout):
            if req["history"]:
                return {"done": True, "summary": "navigated to target"}
            link = next(n for n in req["observation"]["nodes"] if n["name"] == "Go target")
            return {"action": {"op": "click", "target": {"by": "ref", "value": link["id"], "observation": req["observation"]["id"]}}}

        with web.session(
            name="url-confirm",
            app_identity="app",
            base_url=base,
            executor=FunctionExecutor(decide),
            cache=CacheConfig(mode="read-write", directory=cache_dir),
        ) as s1:
            s1.goto("/")
            s1.agent.act("Open target link")
            assert s1.wait_for_url("/p?x=1", timeout=2) == f"{base}/p?x=1"
        assert s1.steps[1].cache.get("write") == "saved"

        # Confirm the saved trace replays cleanly with zero model calls
        with web.session(
            name="url-confirm",
            app_identity="app",
            base_url=base,
            executor=FunctionExecutor(lambda req, *, timeout: pytest.fail("should replay")),
            cache=CacheConfig(mode="read-only", directory=cache_dir, strict=True),
        ) as s2:
            s2.goto("/")
            res = s2.agent.act("Open target link")
            assert res.model_calls == 0
            assert res.cache["mode"] == "replay"


def test_iframe_site_isolation_uses_configured_base_url():
    with (
        _http_server({"/": (200, "text/html", "<h1>App Home</h1>")}, host="127.0.0.1") as app_base,
        _http_server(
            {
                "/": (200, "text/html", "<h1>Foreign Page</h1><iframe src='/widget'></iframe>"),
                "/widget": (200, "text/html", "<button>Foreign Frame Button</button>"),
            },
            host="localhost",
        ) as foreign_base,
        Web() as web,
    ):
        with web.session(name="site-iso", app_identity="app", base_url=app_base, cache=CacheConfig(mode="off")) as s:
            s.goto(foreign_base + "/")
            obs = s.observe()
            names = [node.get("name") for node in obs["nodes"]]
            assert "Foreign Frame Button" not in names


def test_session_scoped_persistent_browser_lease_and_snapshot_clone(tmp_path):
    with (
        _cdp_chromium(tmp_path / "lease-a") as endpoint_a,
        _cdp_chromium(tmp_path / "lease-b") as endpoint_b,
    ):
        leases = iter([
            BrowserLease(endpoint=endpoint_a, reconnect_endpoint=endpoint_a, persistent=True, id="a"),
            BrowserLease(endpoint=endpoint_b, reconnect_endpoint=endpoint_b, persistent=True, id="b"),
        ])

        @contextmanager
        def provider():
            yield next(leases)

        # Each session gets its own persistent default context & reconnects via its own BrowserLease
        with Web(provider=provider, provider_scope="session") as web:
            with web.session(name="lease-a", app_identity="app", cache=CacheConfig(mode="off")) as sa:
                sa.page.set_content("<button>Lease A</button>")
                assert sa.evaluate("() => document.querySelector('button').textContent") == "Lease A"
                sa.page.context.browser.close()
                sa.reconnect(timeout=6)
                assert sa.evaluate("() => document.querySelector('button').textContent") == "Lease A"
            with web.session(name="lease-b", app_identity="app", cache=CacheConfig(mode="off")) as sb:
                sb.page.set_content("<button>Lease B</button>")
                assert sb.evaluate("() => document.querySelector('button').textContent") == "Lease B"

    # Versioned storage_state envelope clones cleanly into a fresh independent session
    with _http_server({"/": (200, "text/html", "<h1>Auth</h1>")}) as base, Web() as web:
        with web.session(name="seed", app_identity="app", base_url=base, cache=CacheConfig(mode="off")) as s1:
            s1.goto("/")
            s1.evaluate("() => localStorage.setItem('role', 'admin')")
            envelope = s1.capture_state(envelope=True)
            assert envelope["format"] == "e2e-web-storage-state"
        with web.session(name="cloned", app_identity="app", base_url=base, storage_state=envelope, cache=CacheConfig(mode="off")) as s2:
            s2.goto("/")
            assert s2.evaluate("() => localStorage.getItem('role')") == "admin"


def test_cdp_recovery_rejects_page_without_shadow_tracking(tmp_path):
    import time

    with _cdp_chromium(tmp_path / "shadow-check") as endpoint:
        with Web(cdp_url=endpoint, reconnect_endpoint=endpoint) as web:
            with web.session(name="shadow-check", app_identity="app", cache=CacheConfig(mode="off")) as s:
                hook_is_installed = "() => Boolean(globalThis[Symbol.for('e2e.web.semantic.v1')])"
                assert s.page.evaluate(hook_is_installed)
                # Reload about:blank after disconnect to get a new document without the init script.
                s.page.evaluate("() => setTimeout(() => location.reload(), 120)")
                web._browser.close()
                time.sleep(0.45)
                with pytest.raises(E2EError, match="closed shadow root tracking is unavailable"):
                    s.reconnect(timeout=6)


def test_browser_tab_handles_soft_assertions_and_screenshot_baselines(tmp_path):
    with _http_server({"/": (200, "text/html", "<title>Home</title><h1 id='h'>Hello</h1>")}) as base, Web() as web:
        # Tab handles + visual baseline
        with web.session(name="tabs-and-visual", app_identity="app", base_url=base, cache=CacheConfig(mode="off")) as s:
            s.goto("/")
            tab1 = s.tab()
            assert tab1.number == 1 and tab1.is_active and not tab1.is_closed
            assert tab1.url() == f"{base}/"
            assert tab1.title() == "Home"

            tab2_num = s.new_tab()
            tab2 = s.tab(tab2_num)
            assert tab2.is_active and not tab1.is_active
            assert len(s.tab_handles()) == 2
            tab1.activate()
            assert tab1.is_active
            tab2.close()
            assert tab2.is_closed

            baseline = tmp_path / "home.png"
            s.expect(s.page).to_have_screenshot(baseline, update=True)
            assert baseline.is_file()
            s.expect(s.page).to_have_screenshot(baseline, timeout=1.0)
            s.evaluate("() => { document.body.style.background = 'rgb(255, 0, 0)'; }")
            with pytest.raises(AssertionFailed):
                s.expect(s.page).to_have_screenshot(baseline, timeout=0.2, interval=0.05)

        # Soft expectations collect failures and raise combined AssertionFailed on close
        with pytest.raises(AssertionFailed) as caught:
            with web.session(name="soft-expect", app_identity="app", base_url=base, cache=CacheConfig(mode="off")) as s:
                s.goto("/")
                s.expect_soft(s.page.locator("#h"), timeout=0.15).to_have_text("Wrong 1")
                s.expect_soft(s.page.locator("#h"), timeout=0.15).to_have_text("Wrong 2")
                # Hard assertion still passes and code continues running after soft failures
                s.expect(s.page.locator("#h"), timeout=1.0).to_have_text("Hello")
        assert "2 soft assertions failed" in str(caught.value)


def test_real_http_trickling_model_response_aborts_at_total_budget():
    import time
    from e2e_web import ChatCompletionsExecutor

    class TrickleHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            payload = b'{"choices":[{"message":{"content":"{\\"done\\":true}"}}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                for idx in range(len(payload)):
                    self.wfile.write(payload[idx : idx + 1])
                    self.wfile.flush()
                    time.sleep(0.055)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), TrickleHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/chat/completions"
        executor = ChatCompletionsExecutor(endpoint=endpoint, model="trickle-test", api_key="test", timeout=5)
        started = time.monotonic()
        with pytest.raises(StepTimeout):
            executor.complete({"kind": "act", "observation": {"url": "about:blank", "nodes": []}}, timeout=0.2)
        elapsed = time.monotonic() - started
        assert elapsed < 0.5, f"trickling HTTP response exceeded total budget: {elapsed:.3f}s"
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_session_url_title_locator_keyboard_mouse_read_style_and_env_trace(tmp_path):
    import json

    routes = {
        "/": (
            200,
            "text/html",
            """
            <title>Parity Studio</title>
            <style>#swatch { color: rgb(10, 20, 30); --accent: #ff0000; }</style>
            <div id="swatch" class="  card   active  primary ">Swatch</div>
            <input id="editor" type="text" />
            <div id="log"></div>
            <iframe id="child" src="/frame"></iframe>
            <script>
              window.events = [];
              const log = (e) => window.events.push(e);
              document.addEventListener("keydown", (e) => log("kd:" + e.key));
              document.addEventListener("keyup", (e) => log("ku:" + e.key));
              document.addEventListener("mousedown", (e) => log("md:" + e.button));
              document.addEventListener("mouseup", (e) => log("mu:" + e.button));
              document.addEventListener("wheel", (e) => log("wh:" + Math.sign(e.deltaY)));
            </script>
            """,
        ),
        "/frame": (200, "text/html", "<button id='inner-btn'>Inside Frame</button>"),
    }
    artifacts = tmp_path / "artifacts"
    with _http_server(routes) as base, Web() as web:
        with web.session(
            name="controls-env",
            app_identity="app",
            base_url=base,
            artifacts_dir=artifacts,
            cache=CacheConfig(mode="off"),
        ) as s:
            s.goto("/")
            assert s.url() == f"{base}/"
            assert s.title() == "Parity Studio"
            assert s.locator("#swatch").text_content() == "Swatch"
            assert s.frame_locator("#child").locator("#inner-btn").text_content() == "Inside Frame"

            # Keyboard and mouse low-level deterministic controls
            s.locator("#editor").click()
            s.keyboard.type("ab")
            s.keyboard.down("Shift")
            s.keyboard.press("KeyC")
            s.keyboard.up("Shift")
            assert s.locator("#editor").input_value() == "abC"

            s.mouse.move(10, 10)
            s.mouse.down()
            s.mouse.up()
            s.mouse.wheel(0, 120)
            s.expect_poll(lambda: "wh:1" in s.evaluate("() => window.events"), timeout=1.0).to_be_truthy()
            events = s.evaluate("() => window.events")
            assert "kd:Shift" in events and "ku:Shift" in events
            assert "md:0" in events and "mu:0" in events and "wh:1" in events

            # Computed style strict allowlist vs permissive custom properties
            swatch = {"by": "css", "value": "#swatch"}
            styles = s.read_style(swatch, ["color", "display"], strict=True)
            assert styles["color"] == "rgb(10, 20, 30)"
            assert styles["display"] == "block"
            custom = s.read_style(swatch, ["--accent"], strict=False)
            assert custom["--accent"].strip() == "#ff0000"
            with pytest.raises(E2EError, match="supported properties"):
                s.read_style(swatch, ["--accent"], strict=True)
            s.reload()

        # One-time environment event recorded in steps.json
        steps_files = list(artifacts.rglob("steps.json"))
        assert len(steps_files) == 1
        data = json.loads(steps_files[0].read_text())
        env_events = [
            event
            for step in data
            for event in step.get("events", [])
            if event.get("category") == "environment"
        ]
        assert len(env_events) == 1
        assert env_events[0]["browser"].startswith("chromium")
        assert env_events[0]["user_agent"]


def test_browser_level_expectations_url_title_class_and_not_screenshot(tmp_path):
    routes = {
        "/items/Alpha": (
            200,
            "text/html",
            "<title>Alpha Catalog</title><div id='box' class='  card  featured  '>Alpha</div>",
        ),
    }
    with _http_server(routes) as base, Web() as web:
        with web.session(name="expect-parity", app_identity="app", base_url=base, cache=CacheConfig(mode="off")) as s:
            s.goto("/items/Alpha")

            # URL and title expectations with base_url, ignore_case, regex, and .not_
            s.expect().to_have_url("/items/Alpha", timeout=1.0)
            s.expect(s).to_have_url("/items/alpha", ignore_case=True, timeout=1.0)
            s.expect().not_.to_have_url("/items/Beta", timeout=1.0)
            s.expect().to_have_title("Alpha Catalog", timeout=1.0)
            s.expect(s).not_.to_have_title("Beta Catalog", timeout=1.0)

            # Class expectations on locator directly and via expect(session).to_have_class(locator, ...)
            box = s.locator("#box")
            s.expect(box).to_have_class("card featured", timeout=1.0)
            s.expect(box).not_.to_have_class("card archived", timeout=1.0)
            s.expect().to_have_class(box, "card featured", timeout=1.0)
            s.expect().not_.to_have_class(box, "card archived", timeout=1.0)
            with pytest.raises(AssertionFailed):
                s.expect(box).to_have_class("card", timeout=0.2)

            # Negative screenshot expectation
            baseline = tmp_path / "alpha.png"
            s.expect(s.page).to_have_screenshot(baseline, update=True)
            with pytest.raises(AssertionFailed):
                s.expect(s.page).not_.to_have_screenshot(baseline, timeout=0.2, interval=0.05)
            s.evaluate("() => { document.body.style.background = 'rgb(0, 128, 255)'; }")
            s.expect(s.page).not_.to_have_screenshot(baseline, timeout=1.0, interval=0.05)


def test_wait_for_popup_timeout_diagnostics():
    import threading

    release_slow = threading.Event()

    class PopupHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                body = (
                    b"<button id='slow' onclick=\"window.open('/slow-popup', '_blank')\">Slow</button>"
                    b"<button id='noop'>Noop</button>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/slow-popup":
                release_slow.wait(timeout=3.0)
                body = b"<h1>Loaded Late</h1>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), PopupHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with Web() as web:
            with web.session(name="popup-diag", app_identity="app", base_url=base, cache=CacheConfig(mode="off")) as s:
                s.goto("/")
                with pytest.raises(StepTimeout, match="no tab opened within .*ms; the trigger resolved after"):
                    s.engine.wait_for_popup(lambda: s.locator("#noop").click(), timeout=0.35)
                with pytest.raises(StepTimeout, match=r"did not load .*/slow-popup within .*ms"):
                    s.engine.wait_for_popup(lambda: s.locator("#slow").click(), timeout=0.45)
    finally:
        release_slow.set()
        server.shutdown()
        thread.join(timeout=2)

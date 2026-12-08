"""Regression checks for the host/agent boundaries ported from e2e."""

import json

import pytest

from e2e_web import CacheConfig, E2EError, FunctionExecutor, Secret, Tool, WebSession
from e2e_web.browser import navigation_url
from e2e_web.cache import app_relative, origin
from e2e_web.protected_app import ProtectedApp
from e2e_web.url_policy import url_matches
from test_contract import Engine, target


@pytest.mark.parametrize("value", ["file:///etc/passwd", "data:text/html,x", "javascript:alert(1)",
                                   "view-source:file:///x", "blob:https://example.test/id", "https://",
                                   "https://example.test:bad", "https://example.test/\npath", "about:blank#x",
                                   "https://@example.test/", "//@example.test/"])
def test_navigation_refuses_unsafe_or_malformed_urls(value):
    with pytest.raises(E2EError, match="POLICY_DENIED"):
        navigation_url(value, "https://example.test")


@pytest.mark.parametrize(("value", "expected"), [("/form", "https://example.test/form"),
                                                  ("https://other.test", "https://other.test"),
                                                  ("about:blank", "about:blank")])
def test_navigation_allows_relative_http_and_blank(value, expected):
    assert navigation_url(value, "https://example.test") == expected


@pytest.mark.parametrize(("reference", "expected"), [
    ("a//b?", "https://example.test/base/a//b?"),
    ("#", "https://example.test/base/start?old=1#"),
    ("?", "https://example.test/base/start?"),
    (r"..\report^", "https://example.test/report%5E"),
    ("https://faß.de/a", "https://xn--fa-hia.de/a"),
    ("http://0x7f.1:80/a", "http://127.0.0.1/a"),
    ("http://[0:0:0:0:0:0:0:1]:80/a", "http://[::1]/a"),
])
def test_navigation_and_assertions_resolve_the_same_browser_url(reference, expected):
    base = "https://example.test/base/start?old=1"
    assert navigation_url(reference, base) == expected
    assert url_matches(expected, reference, base_url=base)


def test_recording_preserves_empty_url_query_and_fragment():
    url = "https://example.test/app?#"
    relative = app_relative(url, origin(url))
    assert relative == "/app?#"
    assert navigation_url(relative, "https://example.test/") == url


def test_protected_app_matches_the_browser_serialized_origin():
    protected = ProtectedApp.build(base_url="https://faß.de/app", headers={"X-Preview": "test"})
    assert protected.configured_headers_for("https://xn--fa-hia.de/app") == {"x-preview": "test"}
    assert protected.configured_headers_for("https://fass.de/app") is None


def test_refused_actions_are_repaired_without_side_effects():
    seen, calls = [], []
    replies = iter([
        {"action": {"op": "evaluate", "source": "untrusted"}},
        {"action": {"op": "tool", "name": "seed", "arguments": {"item": 1}}},
        {"action": {"op": "tool", "name": "seed", "arguments": {"item": "ok"}}},
        {"done": True},
    ])

    def complete(request, *, timeout):
        seen.append(json.loads(json.dumps(request)))
        return next(replies)

    tool = Tool("seed", "Seed", {"type": "object", "properties": {"item": {"type": "string"}}},
                lambda args: calls.append(args), mutates=True)
    with WebSession(Engine(), name="repair", app_identity="app", executor=FunctionExecutor(complete),
                    tools=(tool,), cache=CacheConfig(mode="off")) as session:
        result = session.agent.act("Seed once")
        assert result.actions == 1 and result.model_calls == 4
    assert calls == [{"item": "ok"}]
    assert [event["dispatched"] for event in seen[2]["history"]] == [False, False]


def test_three_refusals_stop_and_conflicting_envelopes_never_dispatch():
    engine = Engine()
    executor = FunctionExecutor(lambda request, **kw: {"done": True, "action": {"op": "click", "target": target()}})
    with WebSession(engine, name="invalid", app_identity="app", executor=executor,
                    cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="MODEL_OUTPUT_INVALID"):
            session.agent.act("Ambiguous response")
        assert session.steps[-1].model_calls == 3
        assert not engine.actions


def test_prior_handoff_is_redacted_and_judgment_is_independent():
    seen = []
    secret = Secret("token", "private-handoff-token")

    def complete(request, *, timeout):
        seen.append(request)
        if request["kind"] == "extract":
            return {"value": "observed"}
        return {"done": True, "summary": "created " + secret.value} if request["kind"] == "act" else {"passed": True}

    with WebSession(Engine(), name="context", app_identity="app", executor=FunctionExecutor(complete),
                    secrets=(secret,), cache=CacheConfig(mode="off")) as session:
        session.agent.act("First")
        session.agent.act("Continue")
        session.agent.assert_("Check independently")
        assert session.agent.extract("Read", schema={"type": "string"}) == "observed"
    assert seen[1]["prior_steps"][0]["explanation"] == "created <secret:token>"
    assert "prior_steps" not in seen[2] and "history" not in seen[2]
    assert "prior_steps" not in seen[3] and "history" not in seen[3]
    assert secret.value not in json.dumps(seen)


def test_secret_engine_without_authorization_fails_closed():
    engine = Engine()
    engine.fill_secret = None
    executor = FunctionExecutor(lambda request, **kw: {"action": {"op": "fill_secret", "target": target(), "secret": "token"}})
    with WebSession(engine, name="secret", app_identity="app", executor=executor,
                    cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="authorized secret"):
            session.agent.act("Fill", {"token": Secret("token", "private-token-2468")})
        assert not engine.actions


def test_negated_assertion_keeps_its_verdict_when_timer_wakes_after_deadline(monkeypatch):
    from e2e_web import poll_samples

    now = 10.0

    def oversleep(_session, seconds):
        nonlocal now
        now += seconds + 0.3

    monkeypatch.setattr(poll_samples.time, "monotonic", lambda: now)
    monkeypatch.setattr(poll_samples, "sleep_poll", oversleep)

    def run(session, matched):
        poll_samples.poll_assertion(
            session, api="to_have_title", expected_label="target", timeout=0.2,
            interval=0.05, negated=True, soft=False, sample=lambda _: (matched, "title"),
            record_or_raise=lambda _session, error, _soft: pytest.fail(str(error)),
            negation_grace=poll_samples.NEGATION_GRACE,
        )

    with WebSession(Engine(), name="late-timer", app_identity="test") as session:
        run(session, False)
        assert session.steps[-1].status == "passed"

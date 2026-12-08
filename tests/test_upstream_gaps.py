"""Cache matching, request budgeting and screen updates brought over from upstream."""

import json

import pytest

from e2e_web import (AgentConfig, CacheConfig, E2EError, FunctionExecutor, Secret, StepRecord, Unique,
                     WebSession)
from e2e_web._utils import bound_output, canonical, templates_collide, truncate_utf8
from e2e_web.cache import (delta, delta_evidenced, end_baseline, matches_end, opens_with_navigate,
                           route, same_route, valid_entry)
from e2e_web.screen_update import ScreenPresenter
from test_contract import Engine, brain, target


def view(tree, url="https://app.example/form", **extra):
    return dict(url=url, tree=tree, frames=(), **extra)


def recording(before, after, **extra):
    appeared, gone = delta(before, after)
    return dict(appeared=appeared, gone=gone, end=route(after["url"]), **extra)


def test_route_reads_minted_values_as_placeholders():
    assert route("https://app.example/orders/8f3c2a1b") == "/orders/:id"
    assert route("https://app.example/orders/1234") == "/orders/:id"
    assert route("https://app.example/invoices/INV-2041") == "/invoices/:id"
    assert route("https://app.example/docs/getting-started") == "/docs/getting-started"
    assert route("https://app.example/companies-v2/list") == "/companies-v2/list"
    assert same_route("https://app.example/orders/8f3c2a1b", "https://other.example/orders/99112233")
    assert not same_route("https://app.example/orders/8f3c2a1b", "https://app.example/invoices/8f3c2a1b")


def test_route_keeps_hash_routing_and_normalizes_query_terms():
    assert route("https://app.example/#/reports/42") == "/reports/:id"
    assert route("https://app.example/list?page=2&sort=name") == "/list?page=:id&sort=name"
    assert route("https://app.example/list?b=1&a=2") == route("https://app.example/list?a=2&b=1")


def test_a_recording_that_navigates_first_is_not_bound_to_its_start_page():
    assert opens_with_navigate([{"op": "navigate", "url": "https://x/"}, {"op": "click"}])
    assert not opens_with_navigate([{"op": "click"}, {"op": "navigate", "url": "https://x/"}])
    assert not opens_with_navigate([{"op": "resize_viewport", "width": 900, "height": 700}])


def test_a_clock_is_dropped_when_a_stable_anchor_moved():
    before = view('- text "10:41:02"\n- status ""')
    after = view('- text "10:41:03"\n- status "Saved"')
    appeared, gone = delta(before, after)
    assert appeared == ['- status "Saved"'] and gone == ['- status ""']


def test_a_clock_is_kept_when_it_is_the_only_change():
    before, after = view('- text "10:41:02"'), view('- text "10:41:03"')
    appeared, gone = delta(before, after)
    assert appeared == ['- text "10:41:03"'] and gone == ['- text "10:41:02"']


@pytest.mark.parametrize("text", ["2026-11-27", "3 items", "42", "12 seconds", "2026-11-27T10:41:02Z"])
def test_dates_counts_and_bare_numbers_are_volatile_beside_a_stable_anchor(text):
    before = view(f'- text "{text}"\n- status ""')
    after = view(f'- text "{text.replace("3 items", "4 items").replace("42", "43")}"\n- status "Saved"')
    appeared, gone = delta(before, after)
    assert appeared == ['- status "Saved"'] and gone == ['- status ""']


def test_a_count_is_the_result_when_it_is_the_only_thing_the_step_made_appear():
    before, after = view("- status \"\""), view('- status "0 records imported"')
    appeared, gone = delta(before, after)
    assert appeared == ['- status "0 records imported"']


def test_announcements_come_before_leaves_and_containers():
    rows = "\n".join(f'- listitem "Row {index}"' for index in range(8))
    before = view(f'- list ""\n{rows}')
    after = view(f'- list ""\n{rows}\n- paragraph "" text="Filler one two three"\n- alert "Deploy failed"')
    appeared, _ = delta(before, after)
    assert appeared[0] == '- alert "Deploy failed"'


def test_end_baseline_reads_the_arrival_screen_not_the_final_one():
    before = view("- status \"\"", "https://app.example/start")
    arrival = view('- list ""', "https://app.example/list")
    final = view('- list ""\n- listitem "New order"', "https://app.example/list")
    assert end_baseline([arrival, final], "/list", before) is arrival
    assert end_baseline([], "/list", before) is before


def test_a_row_a_previous_run_left_behind_does_not_prove_a_new_one():
    arrival = view('- list ""\n- listitem "Existing order"')
    final = view('- list ""\n- listitem "Existing order"')
    entry = dict(appeared=['- listitem "New order"'], gone=[], end="/form")
    assert not matches_end(entry, arrival, final)
    fresh = view('- list ""\n- listitem "New order"')
    assert matches_end(entry, view('- list ""'), fresh)


def test_delta_evidenced_requires_the_screen_to_have_moved():
    still = view("- status \"\"")
    assert not delta_evidenced(still, still)
    assert delta_evidenced(still, view('- status "Saved"'))
    assert delta_evidenced(view("", "https://app.example/a"), view("", "https://app.example/b"))


def test_a_recording_that_rewrote_an_input_never_replays():
    entry = dict(schema="e2e-web-python-trace-1", key="a" * 64, provenance=dict(test="t"),
                 start="/form", end="/form", appeared=[], gone=['- status ""'],
                 actions=[dict(op="click", target=target())], summary="s",
                 start_origin="b" * 64, end_origin="b" * 64, action_origins=["b" * 64])
    assert valid_entry(entry, "a" * 64)
    assert valid_entry(dict(entry, truncated=False), "a" * 64)
    assert not valid_entry(dict(entry, truncated=True), "a" * 64)
    assert valid_entry(dict(entry, end_wait_ms=12000), "a" * 64)
    assert not valid_entry(dict(entry, end_wait_ms=-1), "a" * 64)


def test_unique_values_that_read_into_a_literal_are_rejected():
    assert not templates_collide({"name": "Acme"}, {})
    assert not templates_collide({"name": "Acme"}, {"slot": "Acme"})
    assert templates_collide({"name": "Acme", "note": "Acme HQ"}, {"slot": "Acme"})
    assert templates_collide({}, {"a": "Acme", "b": "Acme"})
    assert templates_collide({}, {"a": "Acme", "b": "Acme-North"})


def test_tool_output_is_bounded_before_it_repeats_in_every_turn():
    text = "\n".join(f"line {index}" for index in range(1000))
    clipped = bound_output(text, max_lines=400, max_bytes=16384)
    assert len(clipped.splitlines()) == 401 and "tool output truncated" in clipped
    assert bound_output("short", max_lines=400, max_bytes=16384) == "short"
    structured = bound_output({"items": list(range(5000))}, max_lines=400, max_bytes=4096)
    assert structured["truncated"] is True and "tool output truncated" in structured["text"]


def test_truncation_never_splits_a_multibyte_character():
    assert truncate_utf8("字段字段", 7) == "字段"
    assert truncate_utf8("abc", 3) == "abc"


def test_prior_steps_redact_before_cutting_so_no_secret_fragment_survives():
    seen = []

    def complete(request, *, timeout):
        seen.append(request)
        return {"done": True}

    secret = Secret("token", "s3cr3t-value-that-crosses-the-cut")
    with WebSession(Engine(), name="prior", app_identity="app", executor=FunctionExecutor(complete),
                    secrets=(secret,), cache=CacheConfig(mode="off")) as session:
        session.steps.append(StepRecord(0, "act", "x" * 250 + secret.value, status="passed"))
        session.steps[-1].explanation = "y" * 690 + secret.value
        session.agent.act("Continue")
    prior = seen[0]["prior_steps"][0]
    # Cutting first would leave a readable prefix of the value behind.
    assert secret.value[:12] not in json.dumps(prior)
    assert "<secret:token>" not in prior["instruction"]  # the marker itself is cut, never the value


def test_prior_steps_keep_a_whole_secret_marker_when_it_fits():
    seen = []

    def complete(request, *, timeout):
        seen.append(request)
        return {"done": True}

    secret = Secret("token", "s3cr3t")
    with WebSession(Engine(), name="prior2", app_identity="app", executor=FunctionExecutor(complete),
                    secrets=(secret,), cache=CacheConfig(mode="off")) as session:
        session.steps.append(StepRecord(0, "act", f"fill {secret.value}", status="passed"))
        session.agent.act("Continue")
    assert seen[0]["prior_steps"][0]["instruction"] == "fill <secret:token>"


def test_prior_steps_declare_what_they_left_out():
    seen = []

    def complete(request, *, timeout):
        seen.append(request)
        return {"done": True}

    with WebSession(Engine(), name="omitted", app_identity="app", executor=FunctionExecutor(complete),
                    cache=CacheConfig(mode="off")) as session:
        for index in range(40):
            session.steps.append(StepRecord(index, "act", f"step {index} " + "x" * 200, status="passed"))
        session.agent.act("Continue")
    assert seen[0]["prior_steps"][0]["notice"].endswith("earlier step(s) omitted]")


def test_a_malformed_provider_response_is_repaired_once_instead_of_ending_the_step():
    attempts = []

    def complete(request, *, timeout):
        attempts.append(request)
        if len(attempts) == 1:
            error = E2EError("MODEL_OUTPUT_INVALID", "provider did not return a JSON decision object")
            error.raw_text = "here is my plan, in prose"
            raise error
        assert "previous response" in request["repair"] and "in prose" in request["repair"]
        return {"done": True}

    with WebSession(Engine(), name="repair", app_identity="app", executor=FunctionExecutor(complete),
                    cache=CacheConfig(mode="off")) as session:
        assert session.agent.act("Apply input").model_calls >= 2
    assert len(attempts) == 2 and session.steps[-1].status == "passed"


def test_screen_presenter_sends_the_whole_screen_once_then_only_the_change():
    def screen(identifier, values):
        return dict(id=identifier, url="https://app.example/form", title="Form",
                    viewport=dict(width=800, height=600),
                    nodes=[dict(id=key, role="button", name=value) for key, value in values.items()])

    rows = dict(a="Save", b="Cancel", c="Delete", d="Help", e="Back", f="Next")
    presenter = ScreenPresenter()
    first = presenter.present(screen("s1", rows))
    assert not presenter.diffed and len(first["nodes"]) == 6
    assert presenter.alias("a") == "n1" and presenter.alias("b") == "n2"

    added = dict(rows, g="More")
    second = presenter.present(screen("s2", added))
    assert presenter.diffed and "nodes" not in second
    assert second["changes"]["since"] == "s1"
    assert [node["id"] for node in second["changes"]["added"]] == ["g"]
    assert second["changes"]["removed"] == [] and second["changes"]["unchanged"] == 6

    renamed = dict(added, b="Cancelled")
    third = presenter.present(screen("s3", renamed))
    assert third["changes"]["changed"] == [{"id": "b", "was": {"name": "Cancel"}, "now": {"name": "Cancelled"}}]

    removed = dict(renamed)
    removed.pop("c")
    fourth = presenter.present(screen("s4", removed))
    assert fourth["changes"]["removed"] == ["c"]

    # An unchanged screen carries no node data at all.
    fifth = presenter.present(screen("s5", removed))
    assert fifth["changes"]["added"] == [] and fifth["changes"]["changed"] == []
    assert fifth["changes"]["unchanged"] == len(removed)


def test_screen_presenter_falls_back_to_a_whole_screen_when_most_of_it_changed():
    def screen(identifier, label):
        return dict(id=identifier, url="https://app.example/form", nodes=[
            dict(id=f"n{index}", role="text", name=f"{label} {index}") for index in range(4)])

    presenter = ScreenPresenter()
    presenter.present(screen("s1", "row"))
    replaced = presenter.present(screen("s2", "replacement"))
    assert not presenter.diffed and len(replaced["nodes"]) == 4
    assert presenter.alias("n0") == "n1"


def test_screen_presenter_diffs_truncated_listings_without_inferred_removals():
    presenter = ScreenPresenter()
    nodes = [dict(id=f"n{i}", role="button", name=f"Button {i} with a long label") for i in range(8)]
    presenter.present(dict(id="s1", url="/form", nodes=nodes))
    partial = [dict(nodes[0], name="Saved")] + nodes[1:-1]
    truncated = presenter.present(dict(id="s2", url="/form", truncated=True, nodes=partial))
    assert presenter.diffed and truncated["truncated"]
    assert truncated["changes"]["changed"][0]["now"] == {"name": "Saved"}
    assert truncated["changes"]["removed"] == []
    again = presenter.present(dict(id="s3", url="/form", nodes=nodes))
    assert "nodes" in again


def test_screen_presenter_resets_between_steps():
    presenter = ScreenPresenter()
    presenter.present(dict(id="s1", url="/form", nodes=[dict(id="a", role="button", name="Save")]))
    presenter.reset()
    full = presenter.present(dict(id="s2", url="/form", nodes=[dict(id="a", role="button", name="Save")]))
    assert "nodes" in full and presenter.alias("a") == "n1"


class BigEngine(Engine):
    """A screen dense enough to exceed a small model budget."""

    def observe(self, *, timeout):
        rows = "\n".join(f'- text "row {index} ' + "x" * 40 + '"' for index in range(120))
        return {"url": "https://app.example/form", "tree": rows,
                "nodes": [dict(id=f"n{index}", role="text", name=f"value {index} " + "y" * 40)
                          for index in range(120)]}


def test_the_harness_trims_an_observation_for_any_executor():
    seen = []

    def complete(request, *, timeout):
        seen.append(request)
        return {"done": True}

    with WebSession(BigEngine(), name="budget", app_identity="app",
                    executor=FunctionExecutor(complete), agent=AgentConfig(max_input_tokens=2048),
                    cache=CacheConfig(mode="off")) as session:
        session.agent.act("Read the rows")
    observation = seen[0]["observation"]
    assert observation["truncated"] is True
    from e2e_web._utils import canonical
    assert len(canonical(observation).encode()) <= 2048
    assert observation["url"] == "https://app.example/form"
    assert len(seen[0]["observation"]["nodes"]) < 120


def test_a_transport_failure_is_retried_before_the_step_fails(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from e2e_web import DeepSeekExecutor, models

    attempts = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"choices": [{"message": {"content": '{"done":true}'}}]}).encode()

    def send(request, *, timeout):
        attempts.append(timeout)
        if len(attempts) < 3:
            raise HTTPError(request.full_url, 503, "unavailable", {}, BytesIO(b"try later"))
        return Response()

    monkeypatch.setattr(models, "urlopen", send)
    monkeypatch.setattr(models.time, "sleep", lambda seconds: None)
    executor = DeepSeekExecutor(model="local", api_key="test")
    assert executor.complete({"kind": "act"}, timeout=5) == {"done": True}
    assert len(attempts) == 3


def test_a_context_overflow_is_classified_and_the_request_shrinks(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from e2e_web import DeepSeekExecutor, models

    bodies = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"choices": [{"message": {"content": '{"done":true}'}}]}).encode()

    def send(request, *, timeout):
        bodies.append(request.data)
        if len(bodies) == 1:
            raise HTTPError(request.full_url, 400, "bad request", {},
                            BytesIO(b'{"error":{"message":"This model\'s maximum context length is 8192 tokens"}}'))
        return Response()

    monkeypatch.setattr(models, "urlopen", send)
    seen = []

    def complete(request, *, timeout):
        seen.append(request)
        return {"done": True}

    assert models.is_context_overflow("prompt is too long")
    assert not models.is_context_overflow("rate limit reached, too many tokens")
    with WebSession(BigEngine(), name="overflow", app_identity="app",
                    executor=DeepSeekExecutor(model="local", api_key="test"),
                    agent=AgentConfig(max_input_tokens=8192), cache=CacheConfig(mode="off")) as session:
        session.agent.act("Read the rows", params={"note": "x" * 2000})
    assert len(bodies) >= 2


def test_retry_attempt_skips_replay_and_records_again(tmp_path):
    with WebSession(Engine(), name="test", app_identity="app", executor=FunctionExecutor(brain),
                    cache=CacheConfig(directory=tmp_path / "cache", mode="read-write")) as session:
        session.agent.act("Apply input", {"value": "first"})
        session.agent.assert_("Input was applied")
    seen = []

    def executor(request, *, timeout):
        seen.append(request)
        return {"done": True}

    with WebSession(Engine(), name="test", app_identity="app", executor=FunctionExecutor(executor),
                    cache=CacheConfig(directory=tmp_path / "cache", mode="read-write", attempt=1)) as session:
        result = session.agent.act("Apply input", {"value": "first"})
    assert result.model_calls == 1 and len(seen) == 1
    assert result.cache.get("reason") == "retry"


def test_usage_reports_peak_and_cost(monkeypatch):
    from io import BytesIO
    from e2e_web import DeepSeekExecutor, models

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"choices": [{"message": {"content": '{"done":true}'}}],
                               "usage": {"prompt_tokens": 1000, "completion_tokens": 200,
                                         "prompt_tokens_details": {"cached_tokens": 400}}}).encode()

    monkeypatch.setattr(models, "urlopen", lambda request, *, timeout: Response())
    usage = {}
    executor = DeepSeekExecutor(model="local", api_key="test", price_per_mtok=(1.0, 2.0))
    from e2e_web.models import _model_step
    token = _model_step.set((usage, False, None))
    try:
        executor.complete({"kind": "act"}, timeout=5)
    finally:
        _model_step.reset(token)
    assert usage == {"prompt_tokens": 1000, "completion_tokens": 200, "cached_prompt_tokens": 400,
                     "peak_prompt_tokens": 1000, "estimated_cost_usd": 0.0014}


def test_trim_observation_marks_what_it_cut():
    from e2e_web._utils import trim_observation
    view = dict(id="v", url="/x", tree='- text "' + "t" * 200 + '"', frames=[],
                nodes=[dict(id=f"n{index}", role="text", name="v" * 50) for index in range(50)])
    trimmed = trim_observation(view, 1200)
    assert trimmed["truncated"] is True
    assert 0 < len(trimmed["nodes"]) < 50
    from e2e_web._utils import canonical
    assert len(canonical(trimmed).encode()) <= 1200
    assert trim_observation(view, 100000) is view


def test_a_screenshot_is_charged_as_an_image_not_as_transport_bytes():
    import base64

    from e2e_web.session import _fit_request

    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
        "890000000d49444154789c6360000002000154a24f5f0000000049454e44ae426082"
    )
    screenshot = base64.b64encode(png).decode() + "A" * 120_000
    observation = dict(id="v", url="https://app.example/form", title="Form", tree="",
                       frames=[], nodes=[dict(id=f"n{index}", role="text", name="row " + "x" * 40)
                                         for index in range(60)])
    request = dict(kind="act", instruction="Read", params={}, observation=observation,
                   screenshot=screenshot)
    fitted = _fit_request(request, 8192)
    # The image is one patch, not 120 KB of base64 prompt: the node table still fits.
    assert len(fitted["observation"]["nodes"]) > 30
    assert fitted["observation"]["truncated"] is True


def test_template_spellings_rebuild_the_form_the_app_used():
    from e2e_web._utils import template

    slots = {"company": "Acme Corp"}
    assert template("Acme Corp", slots) == "{{e2e_unique:company}}"
    assert template("acme-corp", slots) == "{{e2e_unique:company|slug}}"
    assert template("Acme+Corp", slots) == "{{e2e_unique:company|form}}"
    assert template("Acme%20Corp", slots) == "{{e2e_unique:company|uri}}"
    assert template("{{e2e_unique:company|slug}}", slots, expand=True) == "acme-corp"
    assert template("{{e2e_unique:company|uri}}", slots, expand=True) == "Acme%20Corp"
    assert template("{{e2e_unique:company}}", slots, expand=True) == "Acme Corp"

    multiline = {"company": "Acme\nCorp"}
    assert template("Acme Corp", multiline) == "{{e2e_unique:company|flat}}"
    assert template("{{e2e_unique:company|flat}}", multiline, expand=True) == "Acme Corp"


def test_a_unique_value_spelled_as_a_slug_still_collides_with_a_literal():
    from e2e_web._utils import templates_collide

    assert templates_collide({"url": "/companies/acme-corp"}, {"company": "Acme Corp"})
    assert not templates_collide({"url": "/companies/globex-inc"}, {"company": "Acme Corp"})
    assert templates_collide({}, {"a": "Acme Corp", "b": "Acme-Corp"})


class SlugEngine(Engine):
    """Creates a record whose detail route carries the name as a slug."""

    def __init__(self):
        super().__init__()
        self.url = "https://app.example/companies/new"

    def observe(self, *, timeout):
        return {"url": self.url, "tree": f'- textbox "Input": {self.value}\n- status: {self.result}'}

    def perform(self, action, *, timeout):
        self.actions.append(action)
        if action["op"] == "fill":
            self.value = action["value"]
        elif action["op"] == "click":
            slug = "-".join("".join(ch if ch.isalnum() else " " for ch in self.value.lower()).split())
            self.url = f"https://app.example/companies/{slug}"
            self.result = "Applied " + self.value


def test_unique_value_in_a_slugged_route_replays_with_the_next_run_value(tmp_path):
    def create():
        return WebSession(SlugEngine(), name="slug", app_identity="app", executor=FunctionExecutor(brain),
                          cache=CacheConfig(directory=tmp_path / "cache", mode="read-write"))

    with create() as first:
        first.agent.act("Apply unique", {"value": Unique("Acme Corp")})
        first.agent.assert_("Input was applied")
        assert first.engine.url.endswith("/companies/acme-corp")
    with create() as second:
        result = second.agent.act("Apply unique", {"value": Unique("Globex Inc")})
        assert result.cache["mode"] == "replay" and result.model_calls == 0
        assert second.engine.url.endswith("/companies/globex-inc")


def test_model_wire_puts_the_stable_request_before_the_changing_screen():
    from e2e_web.models import _wire_content

    view = dict(id="v", url="https://app.example/form", nodes=[dict(id="n1", role="button", name="Save")])
    first = _wire_content(dict(kind="act", instruction="Save", params={"a": 1}, context="ctx", tools=[],
                               prior_steps=[], history=[], observation=view))
    second = _wire_content(dict(kind="act", instruction="Save", params={"a": 1}, context="ctx", tools=[],
                                prior_steps=[], history=[{"action": {"op": "click"}}], observation=view))
    assert json.loads(first)["observation"] == view
    assert first.index('"instruction"') < first.index('"tools"') < first.index('"history"') < first.index('"observation"')
    # A second turn shares everything before its appended history entry.
    assert second.startswith(first[:first.index('"history"')])


def test_the_http_adapter_sends_the_same_stable_prefix(monkeypatch):
    from io import BytesIO

    from e2e_web import DeepSeekExecutor, models

    bodies = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"choices": [{"message": {"content": '{"done":true}'}}]}).encode()

    def send(request, *, timeout):
        bodies.append(request.data)
        return Response()

    monkeypatch.setattr(models, "urlopen", send)
    executor = DeepSeekExecutor(model="local", api_key="test")
    view = dict(id="v", url="https://app.example/form", nodes=[])
    executor.complete(dict(kind="act", instruction="Save", params={}, context="ctx", tools=[],
                           prior_steps=[], history=[], observation=view), timeout=5)
    content = json.loads(bodies[0])["messages"][1]["content"]
    assert content.index('"instruction"') < content.index('"history"') < content.index('"observation"')


class ShownCodeEngine(Engine):
    """A screen that shows a one-off code, next to the field it goes into."""

    def observe(self, *, timeout):
        return {"url": self.url,
                "tree": f'- text "CODE-123"\n- textbox "Input": {self.value}\n- status: {self.result}',
                "nodes": [dict(id="code", role="status", name="", text="CODE-123", value=""),
                          dict(id="input", role="textbox", name="Input", value=self.value, editable=True),
                          dict(id="apply", role="button", name="Apply", value=""),
                          dict(id="status", role="status", name="", text=self.result, value="")]}


def test_a_value_read_off_the_screen_is_not_recorded(tmp_path):
    def decide(request, *, timeout):
        if request["history"]:
            return {"done": True, "summary": "entered"}
        return {"action": dict(op="fill", target=target(), value="CODE-123")}

    cache = CacheConfig(directory=tmp_path / "shown", mode="read-write")
    with WebSession(ShownCodeEngine(), name="shown", app_identity="app",
                    executor=FunctionExecutor(decide), cache=cache) as session:
        session.agent.act("Enter the code shown on the screen")
        session.verify(lambda: session.engine.actions)
        assert session.steps[-2].cache.get("derived") in {"whole-node", "minted-token"}
    assert not list((tmp_path / "shown").glob("*.json"))

    # The caller spelling the value out makes it the step's literal input, which
    # replays verbatim.
    literal = CacheConfig(directory=tmp_path / "literal", mode="read-write")
    with WebSession(ShownCodeEngine(), name="literal", app_identity="app",
                    executor=FunctionExecutor(decide), cache=literal) as session:
        session.agent.act_once("Enter CODE-123 into the field")
        session.verify(lambda: session.engine.actions)
        assert "derived" not in session.steps[-2].cache
    assert len(list((tmp_path / "literal").glob("*.json"))) == 1


def test_an_act_with_only_an_input_echo_does_not_store_an_unreplayable_flow(tmp_path):
    def decide(request, *, timeout):
        return ({"done": True} if request['history'] else
                {"action": dict(op="fill", target=target(), value="Ada")})

    cache = CacheConfig(directory=tmp_path, mode="read-write")
    with WebSession(Engine(), name="echo-only", app_identity="app",
                    executor=FunctionExecutor(decide), cache=cache) as session:
        session.agent.act("Enter Ada")
        session.verify(lambda: session.engine.value == "Ada")
    assert not list(tmp_path.glob("*.json"))


def test_unchanged_listing_after_activation_is_reported_before_another_decision():
    class PendingSave(Engine):
        def perform(self, action, *, timeout):
            self.actions.append(action)

    def decide(request, *, timeout):
        if not request['history']:
            return {"action": dict(op="click", target=target("button", "Apply"))}
        assert 'check its outcome' in request['action_effect']
        return {"blocked": "Save confirmation is pending"}

    with WebSession(PendingSave(), name="pending-save", app_identity="app",
                    executor=FunctionExecutor(decide), cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="Save confirmation is pending"):
            session.agent.act("Save the form")
        assert len(session.engine.actions) == 1


def test_an_alert_anchor_matches_by_shape_not_by_its_clock():
    before = view('- status ""')
    recorded = view('- status ""\n- alert "Saved at 10:41:02"')
    entry = recording(before, recorded)
    assert entry["appeared"] == ['- alert "Saved at 10:41:02"']
    assert matches_end(entry, before, view('- status ""\n- alert "Saved at 10:41:09"'))
    assert not matches_end(entry, before, view('- status ""\n- alert "Could not save at 10:41:09"'))


def test_a_too_large_request_gives_up_history_before_the_screen():
    from e2e_web._utils import canonical
    from e2e_web.session import _fit_request

    history = [dict(action={"op": "click"}, result="r" * 2000) for _ in range(20)]
    request = dict(kind="act", instruction="Do", params={}, context="", tools=[],
                   prior_steps=[dict(notice="old")], history=history,
                   observation=dict(id="v", url="https://app.example/form", tree="",
                                    frames=[], nodes=[dict(id=f"n{index}", role="text", name="row") for index in range(40)]))
    fitted = _fit_request(request, 8192)
    assert len(fitted["history"]) < 20
    assert len(canonical(fitted).encode()) <= 8192


def test_a_project_tool_failure_is_feedback_not_a_crash():
    from e2e_web import Tool

    seen = []

    def decide(request, *, timeout):
        seen.append(request)
        if not request["history"]:
            return {"action": {"op": "tool", "name": "boom", "arguments": {}}}
        return {"done": True, "summary": "after tool failure"}

    def boom(arguments):
        raise ValueError("bad argument")

    tool = Tool("boom", "always fails", {"type": "object", "properties": {}, "additionalProperties": False}, boom)
    with WebSession(Engine(), name="tool", app_identity="app", executor=FunctionExecutor(decide),
                    tools=(tool,), cache=CacheConfig(mode="off")) as session:
        result = session.agent.act("Use the tool")
    assert result.summary == "after tool failure"
    error = seen[1]["history"][0]["error"]
    assert error["code"] == "ACTION_FAILED" and "bad argument" in error["message"]


def test_a_dispatched_timeout_is_classified_as_uncertain_commit():
    from e2e_web.browser import BrowserEngine

    class DispatchedTimeout(Exception):
        _log = ["  - performing click action"]

        def __str__(self):
            return "Locator.click: Timeout 20000ms exceeded."

    uncertain = BrowserEngine.translate(DispatchedTimeout(), deadline_passed=True)
    assert uncertain.code == "ACTION_MAY_HAVE_COMMITTED"

    class NotDispatchedTimeout(Exception):
        _log = ["  - waiting for locator(\"#save\")"]

        def __str__(self):
            return "Locator.click: Timeout 20000ms exceeded."

    assert BrowserEngine.translate(NotDispatchedTimeout()).code == "ACTION_FAILED"


@pytest.mark.parametrize('failure', [
    'Execution context was destroyed, most likely because of a navigation',
    'Target page, context or browser has been closed',
])
def test_a_dispatched_action_is_uncertain_if_its_context_disappears(failure):
    from e2e_web.browser import BrowserEngine

    error = RuntimeError(failure)
    assert BrowserEngine.translate(error).code == 'NODE_STALE'
    error.log = ['  - performing click action']
    assert BrowserEngine.translate(error).code == 'ACTION_MAY_HAVE_COMMITTED'


def test_an_exploring_judgment_sends_the_read_only_prompt(monkeypatch):
    from io import BytesIO

    from e2e_web import DeepSeekExecutor, models

    systems = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"choices": [{"message": {"content": '{"passed":false,"reason":"unseen"}'}}]}).encode()

    def send(request, *, timeout):
        systems.append(json.loads(request.data)["messages"][0]["content"])
        return Response()

    monkeypatch.setattr(models, "urlopen", send)
    executor = DeepSeekExecutor(model="local", api_key="test")
    executor.complete(dict(kind="assert", instruction="Check", params={}, observation=dict(nodes=[]),
                           explore=True, history=[]), timeout=5)
    assert "read-only" in systems[0] and "scroll_find" in systems[0]
    assert len(systems[0]) < len(models.RULES) // 2


def test_a_policy_refusal_is_feedback_the_model_can_correct():
    from e2e_web.errors import E2EError

    class DenyOnceEngine(Engine):
        def __init__(self):
            super().__init__()
            self.denied = False

        def perform(self, action, *, timeout):
            if action["op"] == "click" and not self.denied:
                self.denied = True
                raise E2EError("POLICY_DENIED", "upload path is not under an explicit root")
            return super().perform(action, timeout=timeout)

    seen = []

    def decide(request, *, timeout):
        seen.append(request)
        if not request["history"]:
            return {"action": dict(op="click", target=target("button", "Apply"))}
        return {"done": True, "summary": "corrected"}

    with WebSession(DenyOnceEngine(), name="deny", app_identity="app",
                    executor=FunctionExecutor(decide), cache=CacheConfig(mode="off")) as session:
        result = session.agent.act("Apply input")
    assert result.summary == "corrected"
    assert seen[1]["history"][0]["error"]["code"] == "POLICY_DENIED"


def test_a_typed_value_echoing_in_its_own_field_is_not_evidence():
    from e2e_web.cache import delta_evidenced, input_targets

    before = view('- textbox "Input"')
    typed = view('- textbox "Input": Ada')
    appeared, gone = delta(typed, before), delta(before, typed)
    entry = dict(appeared=appeared[0], gone=gone[0])
    targets = input_targets([dict(op="fill", target=target(), value="Ada")])
    assert targets == {("textbox", "Input")}
    assert not delta_evidenced(before, typed, targets)
    # A reaction elsewhere still proves the step did something.
    reacted = view('- textbox "Input": Ada\n- status "Saved"')
    assert delta_evidenced(before, reacted, targets)
    # Without target information the old text-difference behaviour is kept.
    assert delta_evidenced(before, typed)


def test_a_provider_retry_after_extends_the_backoff(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    from e2e_web import DeepSeekExecutor, models

    delays = []
    attempts = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"choices": [{"message": {"content": '{"done":true}'}}]}).encode()

    def send(request, *, timeout):
        attempts.append(timeout)
        if len(attempts) == 1:
            raise HTTPError(request.full_url, 429, "slow down", {"Retry-After": "2"}, BytesIO(b""))
        return Response()

    monkeypatch.setattr(models, "urlopen", send)
    monkeypatch.setattr(models.time, "sleep", delays.append)
    assert DeepSeekExecutor(model="local", api_key="test").complete({"kind": "act"}, timeout=6) == {"done": True}
    assert delays and delays[0] >= 2


class OpeningCodeEngine(Engine):
    """A screen that reveals a one-off code after the caller opens a panel."""

    def __init__(self):
        super().__init__()
        self.opened = False

    def observe(self, *, timeout):
        if not self.opened:
            nodes = [dict(id="open", role="button", name="Open", value="")]
            tree = '- button "Open"'
        else:
            nodes = [dict(id="code", role="status", name="", text="CODE-123", value=""),
                     dict(id="input", role="textbox", name="Input", value=self.value, editable=True)]
            tree = f'- text "CODE-123"\n- textbox "Input": {self.value}'
        return {"url": self.url, "tree": tree, "nodes": nodes}

    def perform(self, action, *, timeout):
        self.actions.append(action)
        if action["op"] == "click":
            self.opened = True
        elif action["op"] == "fill":
            self.value = action["value"]


def test_a_recorded_prefix_replays_before_a_run_time_value_gap(tmp_path):
    def record_with(request, *, timeout):
        done = sum(1 for entry in request["history"] if "action" in entry)
        actions = [dict(op="click", target=dict(by="role", value="button", name="Open")),
                   dict(op="fill", target=dict(by="role", value="textbox", name="Input"), value="CODE-123")]
        return {"action": actions[done]} if done < len(actions) else {"done": True, "summary": "entered"}

    cache = CacheConfig(directory=tmp_path / "cache", mode="read-write")
    with WebSession(OpeningCodeEngine(), name="gap", app_identity="app",
                    executor=FunctionExecutor(record_with), cache=cache) as session:
        session.agent.act("Open the panel and enter the code shown")
        session.verify(lambda: session.engine.opened)
        assert session.steps[-2].cache["derived"] == "whole-node"
    entry = json.loads(next((tmp_path / "cache").glob("*.json")).read_text())
    assert [action["op"] for action in entry["actions"]] == ["click", "gap"]
    assert entry["actions"][-1]["reason"] == "whole-node"

    with WebSession(OpeningCodeEngine(), name="gap", app_identity="app",
                    executor=FunctionExecutor(record_with),
                    cache=CacheConfig(directory=tmp_path / "cache", strict=True)) as session:
        result = session.agent.act("Open the panel and enter the code shown")
        assert result.cache["reason"] == "gap"
        assert [action["op"] for action in session.engine.actions] == ["click", "fill"]

    class RedirectedEngine(OpeningCodeEngine):
        def perform(self, action, *, timeout):
            super().perform(action, timeout=timeout)
            self.url = "https://another.example/form"

    with WebSession(RedirectedEngine(), name="gap", app_identity="app",
                    executor=FunctionExecutor(lambda *_args, **_kwargs: {"done": True}),
                    cache=CacheConfig(directory=tmp_path / "cache", mode="read-only")) as session:
        result = session.agent.act("Open the panel and enter the code shown")
        assert result.cache["reason"] == "route-changed"
        assert len(session.engine.actions) == 1 and result.model_calls == 1

    def continue_with(request, *, timeout):
        done = sum(1 for item in request["history"]
                   if "action" in item and item.get("source") != "replay")
        if done == 0:
            return {"action": dict(op="fill", target=dict(by="role", value="textbox", name="Input"),
                                   value="CODE-999")}
        return {"done": True, "summary": "entered this run's code"}

    with WebSession(OpeningCodeEngine(), name="gap", app_identity="app",
                    executor=FunctionExecutor(continue_with), cache=cache) as session:
        result = session.agent.act("Open the panel and enter the code shown")
        assert result.cache["mode"] == "handoff" and result.cache["reason"] == "gap"
        assert session.engine.opened and session.engine.value == "CODE-999"
        session.verify(lambda: session.engine.value == "CODE-999")
    # The prefix-plus-gap recording is kept; the model supplies the changing value.
    assert json.loads(next((tmp_path / "cache").glob("*.json")).read_text())["actions"][-1]["op"] == "gap"


def test_a_large_screenshot_is_sized_for_the_model():
    import struct
    import zlib

    from e2e_web._utils import png_size
    from e2e_web.image import downscale_png

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(
            ">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    width, height = 100, 50
    rows = b"".join(b"\x00" + bytes([index % 256, 0, 0]) * width
                    for index in range(height))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    small = downscale_png(png, 40)
    assert png_size(small[:24]) == (40, 20)
    assert downscale_png(png, 200) is png
    assert downscale_png(b"not a png", 40) == b"not a png"


def test_end_baseline_uses_the_last_arrival_on_the_end_route():
    from e2e_web.cache import end_baseline

    before = view("- status \"\"", "https://app.example/start")
    first = view('- list ""', "https://app.example/list")
    elsewhere = view('- dialog "Details"', "https://app.example/item/1")
    again = view('- list ""\n- listitem "New order"', "https://app.example/list")
    assert end_baseline([first, elsewhere, again], "/list", before) is again
    assert end_baseline([first, elsewhere], "/list", before) is before


def test_a_stateful_model_step_sends_one_conversation_and_screen_updates(monkeypatch):
    from io import BytesIO

    from e2e_web import DeepSeekExecutor, models
    from e2e_web.models import _model_step

    bodies = []
    replies = [{"action": {"op": "click", "target": {"by": "ref", "value": "n1",
                                                      "observation": "s1"}}},
               {"done": True, "summary": "clicked"}]

    def send(request, *, timeout):
        bodies.append(json.loads(request.data))
        content = json.dumps(replies[len(bodies) - 1])
        return BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    monkeypatch.setattr(models, "urlopen", send)
    presenter = ScreenPresenter()
    stable_nodes = [dict(id=f"row{i}", role="row", name=f"Order {i}") for i in range(5)]
    first = dict(id="s1", url="https://app.example/form", title="Form",
                 nodes=[dict(id="a", role="button", name="Save", value=""), *stable_nodes])
    second = dict(id="s2", url="https://app.example/form", title="Form",
                  nodes=[dict(id="a", role="button", name="Save", value=""), *stable_nodes,
                         dict(id="b", role="status", name="Saved", value="")])
    executor = DeepSeekExecutor(model="local", api_key="test")
    token = _model_step.set(({}, True, presenter))
    try:
        executor.complete(dict(kind="act", instruction="Save", params={}, history=[],
                               stateful=True, observation=first), timeout=5)
        executor.complete(dict(kind="act", instruction="Save", params={},
                               history=[dict(action={"op": "click"}, result=None)],
                               stateful=True, observation=second), timeout=5)
    finally:
        _model_step.reset(token)
    assert len(bodies[0]["messages"]) == 2
    assert len(bodies[1]["messages"]) == 4
    assert bodies[1]["messages"][2]["role"] == "assistant"
    first_screen = json.loads(bodies[0]["messages"][1]["content"])["observation"]
    update = json.loads(bodies[1]["messages"][3]["content"])
    assert first_screen["nodes"] and "changes" not in first_screen
    assert "nodes" not in update["observation"] and "changes" in update["observation"]
    assert update["observation"]["changes"]["added"][0]["id"] == "n7"
    assert update["history"][0]["action"]["op"] == "click"
    assert "one conversation" in bodies[1]["messages"][0]["content"]
    assert len(presenter.messages) == 4


def test_ticking_alert_is_neither_an_action_nor_an_unexpected_alert():
    before = view('- alert "Expires in 30 seconds"')
    after = view('- alert "Expires in 28 seconds"')
    assert delta(before, after) == ([], [])
    assert not delta_evidenced(before, after)
    result = view(after["tree"] + '\n- status "Saved"')
    entry = recording(before, result)
    assert entry["appeared"] == ['- status "Saved"']
    assert matches_end(entry, before, result)
    assert not matches_end(entry, before, view(result["tree"] + '\n' + after["tree"]))


def test_stateful_wire_rollover_keeps_aliases_and_sends_pending_history(monkeypatch):
    from io import BytesIO
    from e2e_web import DeepSeekExecutor, models

    presenter, messages = ScreenPresenter(), []
    def provider(request, *, timeout):
        messages.append(json.loads(request.data)["messages"])
        return BytesIO(json.dumps({"choices": [{"message": {"content": '{"done":true}'}}]}).encode())

    monkeypatch.setattr(models, "urlopen", provider)
    model = DeepSeekExecutor(model="test", api_key="test", max_input_tokens=12500)
    token = models._model_step.set(({}, True, presenter))
    try:
        history = []
        stable_nodes = [dict(id=f"row{i}", role="row", name=f"Order {i}") for i in range(5)]
        for i in range(12):
            nodes = [dict(id="x", role="textbox", name="X", focused=(i == 0)),
                     dict(id="y", role="button", name="Y"), *stable_nodes]
            model.complete(dict(kind="act", stateful=True, instruction="Read", history=list(history),
                                observation=dict(id=f"s{i}", nodes=nodes, downloads=[{"n": i}])), timeout=2)
            history.append(dict(result=str(i) + "a" * 550))
    finally:
        models._model_step.reset(token)
    update = json.loads(messages[1][-1]["content"])
    assert update["observation"]["changes"]["changed"][0]["unset"] == ["focused"]
    assert update["observation"]["downloads"] == [{"n": 1}]
    assert len(json.loads(messages[2][-1]["content"])["history"]) == 1
    fresh = [json.loads(turn[-1]["content"]) for turn in messages[1:] if len(turn) == 2]
    assert fresh and all(turn["observation"]["nodes"][0]["id"] == "n1" for turn in fresh)
    assert all(sum(len(m["content"].encode()) for m in turn) <= 12500 for turn in messages)


def test_stateful_compaction_keeps_action_receipts_and_the_latest_baseline(monkeypatch):
    from io import BytesIO
    from e2e_web import DeepSeekExecutor, models

    presenter, requests = ScreenPresenter(), []

    def provider(request, *, timeout):
        requests.append(json.loads(request.data)["messages"])
        return BytesIO(b'{"choices":[{"message":{"content":"{\\"done\\":true}"}}]}')

    def nodes(prefix, changed=False):
        return [dict(id=f"{prefix}-{i}", role="button", name=f"{prefix}-{i}-" + "x" * 330,
                     selected=changed and i == 0) for i in range(20)]

    monkeypatch.setattr(models, "urlopen", provider)
    model = DeepSeekExecutor(model="test", api_key="test", max_input_tokens=18000)
    token = models._model_step.set(({}, True, presenter))
    try:
        model.complete(dict(kind="act", instruction="Keep going", stateful=True, history=[],
                            observation=dict(id="old", nodes=nodes("old"), dialogs=[{"message": "ready"}])), timeout=2)
        history = [{"result": "first action receipt"}]
        model.complete(dict(kind="act", instruction="Keep going", stateful=True, history=history,
                            observation=dict(id="old-update", nodes=nodes("old", True))), timeout=2)
        model.complete(dict(kind="act", instruction="Keep going", stateful=True, history=history,
                            observation=dict(id="checkpoint", nodes=nodes("new"))), timeout=2)
        model.complete(dict(kind="act", instruction="Keep going", stateful=True, history=history,
                            observation=dict(id="new-update", nodes=nodes("new", True))), timeout=2)
    finally:
        models._model_step.reset(token)

    assert '"nodes"' in requests[1][1]["content"]
    user = [json.loads(m["content"]) for m in requests[-1] if m["role"] == "user"]
    assert user[0]["instruction"] == "Keep going"
    assert user[0]["observation"] == {"id": "old", "superseded": True, "dialogs": [{"message": "ready"}]}
    assert user[1]["history"] == history
    assert user[1]["observation"]["superseded"]
    assert user[2]["observation"]["nodes"][0]["id"] == "n21"
    assert user[3]["observation"]["changes"]["since"] == "checkpoint"
    assert user[3]["observation"]["changes"]["changed"][0]["id"] == "n21"
    assert sum(len(m["content"].encode()) for m in requests[-1]) <= 18000


def test_stateful_input_budget_rebases_an_active_delta_chain_without_losing_receipts(monkeypatch):
    from io import BytesIO
    from e2e_web import DeepSeekExecutor, models

    requests, presenter = [], ScreenPresenter()

    def provider(request, *, timeout):
        requests.append(json.loads(request.data)["messages"])
        return BytesIO(b'{"choices":[{"message":{"content":"{\\"done\\":true}"}}]}')

    monkeypatch.setattr(models, "urlopen", provider)
    model = DeepSeekExecutor(model="test", api_key="test", max_input_tokens=12000)
    token = models._model_step.set(({}, True, presenter))
    try:
        history = []
        for i in range(10):
            nodes = [dict(id=f"n{j}", role="button", name=f"Button {j} " + "a" * 120,
                          value=f"{i}" + "x" * 200 if j == 0 else "") for j in range(20)]
            nodes[0]["controls"] = ["n2"]
            model.complete(dict(kind="act", instruction="Edit", history=list(history), stateful=True,
                                observation=dict(id=f"s{i}", nodes=nodes,
                                                 dialogs=[{"message": "initial dialog"}] if i == 0 else [])),
                           timeout=2)
            history.append(dict(result=f"receipt {i}"))
    finally:
        models._model_step.reset(token)
    for messages in requests:
        assert sum(len(m["content"].encode()) for m in messages) <= 12000
    turns = [[json.loads(message["content"]) for message in messages if message["role"] == "user"]
             for messages in requests]
    checkpoint = next(turn for turn in turns if turn[0]["observation"].get("superseded")
                      and "nodes" in turn[-1]["observation"])
    assert checkpoint[0]["observation"]["dialogs"] == [{"message": "initial dialog"}]
    assert [event["result"] for turn in checkpoint for event in turn["history"]] == [
        f"receipt {i}" for i in range(len(checkpoint) - 1)]
    latest = checkpoint[-1]["observation"]
    assert latest["nodes"][0]["controls"] == [latest["nodes"][2]["id"]]


def test_frame_admission_requires_an_app_site_for_external_documents():
    from e2e_web.browser import frame_on_site
    assert frame_on_site("about:srcdoc", "about:blank")
    assert frame_on_site("https://files.shop.co.za", "https://www.shop.co.za")
    assert not frame_on_site("https://other.co.za", "https://shop.co.za")
    assert not frame_on_site("data:text/html,example", "about:blank")
    assert not frame_on_site("https://external.example", "about:blank")


@pytest.mark.parametrize("explore", [False, True])
def test_agent_can_request_a_fresh_screen_without_dispatch(explore):
    seen = []
    def decide(request, *, timeout):
        seen.append(request)
        if not request["history"]:
            return {"action": {"op": "observe"}}
        assert request["history"] == [{"action": {"op": "observe"}}]
        return {"passed": True} if explore else {"done": True}

    with WebSession(Engine(), name="observe", app_identity="app", executor=FunctionExecutor(decide),
                    cache=CacheConfig(mode="off")) as session:
        if explore:
            session.agent.assert_("Check pending result", explore=True)
        else:
            session.agent.act("Check pending result")
        assert session.steps[-1].actions == 0 and session.steps[-1].model_calls == len(seen) == 2


def test_route_keeps_encoded_path_delimiters():
    for encoded, other in [("/docs/a%2Fb", "/docs/a/b"), ("/docs/x%23y", "/docs/x")]:
        assert same_route(route(encoded), encoded)
        assert not same_route(encoded, other)


def test_relative_navigation_preserves_double_slash_path():
    from e2e_web.browser import navigation_url
    from e2e_web.cache import app_relative, origin

    url = "https://app.example//section/detail"
    assert navigation_url(app_relative(url, origin(url)), "https://app.example/") == url


def test_original_agent_config_positional_arguments():
    config = AgentConfig(10, 12, 3, 4, "ctx", "agent", None, None, True)
    assert (config.max_actions, config.max_model_calls, config.context, config.name, config.vision) == (
        3, 4, "ctx", "agent", True)


def test_oversize_fixed_params_fail_before_model_call():
    with WebSession(Engine(), name="budget", app_identity="app", agent=AgentConfig(max_input_tokens=1024),
                    executor=FunctionExecutor(brain), cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="STEP_BUDGET_EXHAUSTED"):
            session.agent.act("Apply input", {"value": "x" * 2000})
        assert session.steps[-1].model_calls == 0


def test_template_collision_with_equal_literal():
    assert templates_collide({"unique": "Acme", "fixed": "Acme"}, {"slot": "Acme"})


def test_overflow_retry_reduces_tree_only_observations():
    from e2e_web.session import _shrink_request

    request = {"observation": {"url": "about:blank", "tree": "line\n" * 3000}}
    smaller = _shrink_request(request)["observation"]
    assert smaller["truncated"]
    assert 0 < len(smaller["tree"]) < len(request["observation"]["tree"])


@pytest.mark.parametrize("order", [("b", "a", "c"), ("a", "d", "b", "c")])
def test_screen_update_preserves_current_dom_order(order):
    presenter = ScreenPresenter()
    nodes = {i: dict(id=i, role="button", name=f"A longer control name for {i}") for i in "abcd"}
    presenter.present(dict(id="first", nodes=[nodes[i] for i in "abc"]))
    expected = dict(id="next", nodes=[nodes[i] for i in order])
    current = presenter.present(expected)
    assert current['changes']['order'] == list(order)
    assert current['changes']['added'] == ([nodes['d']] if 'd' in order else [])
    assert len(canonical(current).encode()) < len(canonical(expected).encode())


def test_small_observation_uses_the_shorter_full_screen():
    presenter = ScreenPresenter()
    view = dict(id="first", nodes=[dict(id="a", role="button")])
    presenter.present(view)
    next_view = dict(view, id="next")
    assert presenter.present(next_view) == next_view
    assert not presenter.diffed


def test_clicked_button_state_is_evidence():
    from e2e_web.cache import input_targets

    before = view('- button "Details" [expanded=false]')
    after = view('- button "Details" [expanded=true]')
    actions = [dict(op="click", target=target("button", "Details"))]
    assert delta_evidenced(before, after, input_targets(actions), recorded=recording(before, after))


def test_tab_summary_keeps_active_tab_and_latest_popup():
    from types import SimpleNamespace
    from e2e_web.tabs import Tabs

    class Page:
        url = "about:blank"

        def opener(self):
            return None

        def is_closed(self):
            return False

    pages = [Page() for _ in range(20)]
    pages[0].context = SimpleNamespace(pages=pages)
    tabs = Tabs(pages[0], own_initial=True)
    assert [item["tab"] for item in tabs.summary()["tabs"]] == list(range(1, 21))
    pages.extend([Page(), Page()])
    summary = tabs.summary()
    listed = [item["tab"] for item in summary["tabs"]]
    assert summary["tab_count"] == 22 and len(listed) == 20
    assert 1 in listed and 22 in listed


def test_tool_output_budget_preserves_fitting_text_and_bounds_serialized_objects():
    from e2e_web._utils import canonical

    fitting = "字" * 330
    assert bound_output(fitting, max_lines=400, max_bytes=1024) == fitting
    clipped = bound_output({"details": '"\\' * 3000}, max_lines=400, max_bytes=1024)
    assert clipped["truncated"] and "tool output truncated" in clipped["text"]
    assert len(canonical(clipped).encode()) <= 1024


def test_end_baseline_keeps_distinct_records_on_the_same_route():
    before = view('- text "Start"', "https://app.example/start")
    first = view('- text "Order A"', "https://app.example/orders/123")
    second = view('- text "Order B"', "https://app.example/orders/456")
    assert end_baseline([first, second], second["url"], before) is second


@pytest.mark.parametrize("typed", ["Apr 14", "14 Apr", "December 1st", "5:30 PM"])
def test_derived_date_detects_month_names_and_ampm_times(typed, tmp_path):
    class DateEngine(Engine):
        def perform(self, action, *, timeout):
            super().perform(action, timeout=timeout)
            self.value = action["value"]

        def observe(self, *, timeout):
            return view(f'- textbox "When": {self.value}\n- status "{self.value or "Empty"}"')

    def decide(request, *, timeout):
        if request["history"]:
            return {"done": True}
        return {"action": dict(op="fill", target=target("textbox", "When"), value=typed)}

    cache = CacheConfig(directory=tmp_path, mode="read-write")
    with WebSession(DateEngine(), name="derived-month-date", app_identity="app",
                    executor=FunctionExecutor(decide), cache=cache) as session:
        result = session.agent.act("Fill today's date")
        session.verify(lambda: session.engine.value == typed)
        assert result.cache.get("derived") == "date"
    assert not list(tmp_path.glob("*.json"))


def test_cuid_and_alphanumeric_minted_test_id_shapes():
    from e2e_web.browser import _test_id_shape

    assert _test_id_shape("rf__node-cm4x8k2p91") == _test_id_shape("rf__node-zx9y7w6v54")
    assert _test_id_shape("row-k8m2n9p4-edit") == _test_id_shape("row-a1b2c3d4-edit")
    assert _test_id_shape("row-1-2") is None
    assert _test_id_shape("row-foo-bar") is None


def test_focus_only_keys_skip_commit_warning_while_enter_keeps_it():
    class StaticEngine(Engine):
        def perform(self, action, *, timeout):
            self.actions.append(action)

    for key, expect_warning in (("Tab", False), ("ArrowDown", False), ("Shift+ArrowRight", False), ("Enter", True)):
        seen = []

        def decide(request, *, timeout):
            seen.append(request)
            if not request["history"]:
                return {"action": dict(op="press", value=key)}
            return {"done": True}

        with WebSession(StaticEngine(), name=f"key-{key}", app_identity="app",
                        executor=FunctionExecutor(decide), cache=CacheConfig(mode="off")) as session:
            session.agent.act(f"Press {key}")
        assert ("action_effect" in seen[1]) is expect_warning


def test_translate_preserves_specific_actionability_blocker_from_call_log():
    from e2e_web.browser import BrowserEngine

    exc = TimeoutError(
        "Locator.click: Timeout 5000ms exceeded.\n"
        "Call log:\n"
        "  - waiting for get_by_role('button', name='Save')\n"
        "  -   <div class=\"cookie-banner\">Accept cookies</div> from <div id=\"consent\"> subtree intercepts pointer events\n"
        "  - retrying click action\n"
    )
    translated = BrowserEngine.translate(exc)
    assert translated.code == "ACTION_FAILED"
    assert "cookie-banner" in str(translated) and "intercepts pointer events" in str(translated)


def test_stateful_multimodal_conversation_batches_screenshot_elision_and_keeps_truncated_turns(monkeypatch):
    import base64
    from io import BytesIO
    import struct
    import zlib
    from e2e_web import DeepSeekExecutor, models

    def tiny_png(width=28, height=28):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        raw = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
        return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")).decode()

    requests, presenter = [], ScreenPresenter()
    shot = tiny_png()

    def provider(request, *, timeout):
        requests.append(json.loads(request.data)["messages"])
        return BytesIO(b'{"choices":[{"message":{"content":"{\\"done\\":true}"}}]}')

    monkeypatch.setattr(models, "urlopen", provider)
    model = DeepSeekExecutor(model="vision-model", api_key="test", supports_vision=True, max_input_tokens=32000)
    token = models._model_step.set(({}, True, presenter))
    try:
        history = []
        base_nodes = [dict(id=f"row{i}", role="row", name=f"Row {i}") for i in range(6)]
        for i in range(5):
            nodes = [dict(id="b1", role="button", name="Save", selected=(i % 2 == 1)), *base_nodes]
            model.complete(dict(kind="act", stateful=True, instruction="Save visually", history=list(history),
                                screenshot=shot, visual=dict(id=f"v{i}", width=28, height=28, scale=1),
                                observation=dict(id=f"s{i}", nodes=nodes, truncated=(i == 2))), timeout=2)
            history.append(dict(result=f"step {i}"))
    finally:
        models._model_step.reset(token)

    # Conversation stayed intact across vision turns and even across the truncated turn (i == 2).
    assert len(requests[3]) == 8
    assert len(requests[4]) == 10
    # Turn 4 (4 images total, 2 stale < batch 3): no image elided yet (prefix cache preserved).
    images_turn4 = sum(1 for m in requests[3] if isinstance(m.get("content"), list)
                       for p in m["content"] if p.get("type") == "image_url")
    assert images_turn4 == 4
    # Turn 5 (5 images total, 3 stale >= batch 3): oldest 3 screenshots elided in one batch, newest 2 kept!
    images_turn5 = sum(1 for m in requests[4] if isinstance(m.get("content"), list)
                       for p in m["content"] if p.get("type") == "image_url")
    elided_turn5 = sum(1 for m in requests[4] if isinstance(m.get("content"), list)
                       for p in m["content"] if p.get("type") == "text" and "earlier screenshot elided" in p.get("text", ""))
    assert images_turn5 == 2 and elided_turn5 == 3


def test_protected_app_scopes_origins_redacts_basic_auth_and_validates():
    import base64
    from e2e_web.protected_app import ProtectedApp

    pw = Secret("pw", "s3cr3t-pass!")
    cfg = ProtectedApp.build(
        base_url="https://app.example:443/dashboard",
        headers={"X-API-Key": Secret("api", "tok-999")},
        basic_auth=("alice", pw),
        credential_origins=("https://api.example:8443",),
    )
    assert cfg is not None
    assert cfg.matches_url("https://app.example/anything")
    assert cfg.matches_url("https://api.example:8443/v1/items")
    assert not cfg.matches_url("https://cdn.thirdparty.example/app.js")
    assert not cfg.matches_url("http://app.example/")
    b64 = base64.b64encode(b"alice:s3cr3t-pass!").decode()
    assert {entry["origin"] for entry in cfg.http_credentials()} == {"https://app.example", "https://api.example:8443"}
    assert all(entry["password"] == pw.value for entry in cfg.http_credentials())
    assert pw.value in cfg.redactions and b64 in cfg.redactions and "tok-999" in cfg.redactions

    header_and_auth = ProtectedApp.build(base_url="https://app.example", headers={"Authorization": "Bearer x"},
                                         basic_auth=("alice", "pw"))
    assert dict(header_and_auth.headers)["Authorization"] == "Bearer x"
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        ProtectedApp.build(base_url="https://app.example/dashboard?a=1", headers={"X-Test": "1"})
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        ProtectedApp.build(headers={"X-Test": "1"})  # No allowed origins.
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        ProtectedApp.build(base_url="https://app.example", headers={"Bad\r\nHeader": "1"})


def test_recoverable_action_error_redacts_secret_before_512_char_truncation():
    secret = Secret("tok", "SUPER-SECRET-TOKEN-ACROSS-BOUNDARY")
    seen = []

    class LeakyEngine(Engine):
        def perform(self, action, *, timeout):
            raise E2EError("ACTION_FAILED", "x" * 505 + secret.value)

    def decide(request, *, timeout):
        seen.append(request)
        if not request["history"]:
            return {"action": dict(op="click", target=target())}
        return {"done": True}

    with WebSession(LeakyEngine(), name="redact-cut", app_identity="app",
                    executor=FunctionExecutor(decide), secrets=(secret,),
                    cache=CacheConfig(mode="off")) as session:
        session.agent.act("Click button")
    msg = seen[1]["history"][0]["error"]["message"]
    assert secret.value[:8] not in msg


def test_derived_reason_recognizes_numeric_params_and_multiline_whole_node(tmp_path):
    class MultiLineEngine(Engine):
        def __init__(self):
            super().__init__()
            self.screen_text = "Order\n  Confirmation"
            self.typed = []

        def perform(self, action, *, timeout):
            super().perform(action, timeout=timeout)
            self.typed.append(action.get("value", ""))

        def observe(self, *, timeout):
            return view(f'- textbox "Amount": {self.typed[-1] if self.typed else ""}\n- status "{self.typed[-1] if self.typed else "Ready"}"',
                        nodes=[dict(id="n1", role="text", name=self.screen_text),
                               dict(id="n2", role="textbox", name="Amount", editable=True)])

    def decide_num(request, *, timeout):
        if request["history"]:
            return {"done": True}
        return {"action": dict(op="fill", target=target("textbox", "Amount"), value="4250")}

    cache = CacheConfig(directory=tmp_path / "num", mode="read-write")
    with WebSession(MultiLineEngine(), name="num-param", app_identity="app",
                    executor=FunctionExecutor(decide_num), cache=cache) as session:
        result = session.agent.act("Enter amount", {"amount": 4250})
        session.verify(lambda: True)
        assert "derived" not in result.cache

    def decide_ml(request, *, timeout):
        if request["history"]:
            return {"done": True}
        return {"action": dict(op="fill", target=target("textbox", "Amount"), value="Order Confirmation")}

    cache_ml = CacheConfig(directory=tmp_path / "ml", mode="read-write")
    with WebSession(MultiLineEngine(), name="ml-node", app_identity="app",
                    executor=FunctionExecutor(decide_ml), cache=cache_ml) as session:
        result = session.agent.act("Copy banner")
        session.verify(lambda: True)
        assert result.cache.get("derived") == "whole-node"


def test_template_strict_expand_marker_guard_and_skip_keys():
    from e2e_web._utils import has_template_marker, template

    with pytest.raises(ValueError, match="unresolved"):
        template("hello {{e2e_unique:missing}}", {}, expand=True, strict=True)
    assert has_template_marker({"a": ["literal {{e2e_unique:slot}}"]})
    assert not has_template_marker({"a": ["plain text"]})
    action = {"op": "fill", "by": "fill", "value": "fill"}
    templated = template(action, {"s1": "fill"}, skip_keys=("op", "by", "secret"))
    assert templated["op"] == "fill" and templated["by"] == "fill"
    assert templated["value"] == "{{e2e_unique:s1}}"


def test_route_decodes_query_terms_and_keeps_opaque_urls_and_status_ranking():
    assert route("https://app.example/items?ts=2026-10-01T10%3A00%3A00Z&q=hello+world") == "/items?q=:id&ts=:id"
    assert route("about:blank") == "about:blank"

    before = view('- textbox "When": 2026-11-26\n- listitem "A"')
    after = view('- textbox "When": 2026-11-27\n- listitem "A"\n- status "Saved"')
    appeared, _ = delta(before, after)
    assert appeared == ['- status "Saved"']

    rows = "\n".join(f'- listitem "Item {i}"' for i in range(9))
    before_s = view(rows)
    after_s = view(rows + '\n- button "Extra"\n- status "Done"')
    appeared_s, _ = delta(before_s, after_s)
    assert appeared_s[0] == '- status "Done"'


def test_cache_settlement_survived_failure_transient_outage_and_holds_same_flow(tmp_path):
    from e2e_web.cache import holds_same_flow

    store_dir = tmp_path / "cache"
    with WebSession(Engine(), name="survived", app_identity="app", executor=FunctionExecutor(brain),
                    cache=CacheConfig(directory=store_dir, mode="read-write")) as session:
        session.agent.act("Apply input", {"value": "hello"})
        with pytest.raises(E2EError):
            session.verify(lambda: False)
        # A later passing check must NOT retroactively confirm pre-failure recordings.
        session.verify(lambda: True)
    assert not list(store_dir.glob("*.json"))

    # Transient provider failure must not evict an existing unconfirmed entry.
    store_dir2 = tmp_path / "cache2"
    with WebSession(Engine(), name="transient", app_identity="app", executor=FunctionExecutor(brain),
                    cache=CacheConfig(directory=store_dir2, mode="read-write")) as session:
        session.agent.act("Apply input", {"value": "hello"})
        session.verify(lambda: True)
    files = list(store_dir2.glob("*.json"))
    assert len(files) == 1

    def fail_provider(request, *, timeout):
        raise E2EError("MODEL_PROVIDER_FAILED", "503 gateway")

    with WebSession(Engine(), name="transient", app_identity="app", executor=FunctionExecutor(fail_provider),
                    cache=CacheConfig(directory=store_dir2, mode="read-write")) as session:
        session.agent.act("Apply input", {"value": "hello"})
        with pytest.raises(E2EError, match="MODEL_PROVIDER_FAILED"):
            session.agent.assert_("Check outcome")
    assert files[0].exists()
    assert holds_same_flow({"actions": [1], "summary": "a", "end_wait_ms": 100},
                           {"actions": [1], "summary": "b", "end_wait_ms": 999})


def test_screen_presenter_forces_full_screen_on_tab_switch():
    presenter = ScreenPresenter()
    nodes = [dict(id=f"n{i}", role="button", name=f"Btn {i}") for i in range(6)]
    presenter.present(dict(id="s1", url="https://app.example/a", active_tab=1, nodes=nodes))
    switched = presenter.present(dict(id="s2", url="https://app.example/b", active_tab=2, nodes=nodes))
    assert not presenter.diffed and "nodes" in switched


def test_model_tool_choice_fallback_content_filter_cached_pricing_and_reasoning(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from e2e_web import DeepSeekExecutor, models

    seen_choices = []

    def send(request, *, timeout):
        doc = json.loads(request.data)
        seen_choices.append(doc.get("tool_choice"))
        if doc.get("tool_choice") == "required":
            raise HTTPError(request.full_url, 400, "bad request", {}, BytesIO(b"tool_choice required unsupported"))
        return BytesIO(json.dumps({
            "choices": [{"message": {"tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "complete_step", "arguments": '{"summary":"ok"}'}}
            ]}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "prompt_cache_hit_tokens": 600},
        }).encode())

    monkeypatch.setattr(models, "urlopen", send)
    models._AUTO_TOOL_CHOICE.clear()
    executor = DeepSeekExecutor(model="fallback-model", api_key="test", native_tools=True,
                                price_per_mtok=(1.0, 2.0, 0.25))
    usage = {}
    token = models._model_step.set((usage, False, None))
    try:
        assert executor.complete({"kind": "act"}, timeout=5) == {"summary": "ok", "done": True}
        assert executor.complete({"kind": "act"}, timeout=5) == {"summary": "ok", "done": True}
    finally:
        models._model_step.reset(token)
    # First call retried required -> auto; second call remembered auto immediately.
    assert seen_choices == ["required", "auto", "auto"]
    # 400 uncached * 1.0 + 600 cached * 0.25 + 200 completion * 2.0 = 950 / 1e6 = 0.00095 per call -> 0.0019 total
    assert usage["estimated_cost_usd"] == 0.0019

    # content_filter finish_reason maps to MODEL_REFUSED
    monkeypatch.setattr(models, "urlopen", lambda req, *, timeout: BytesIO(
        json.dumps({"choices": [{"finish_reason": "content_filter", "message": {"content": ""}}]}).encode()))
    with pytest.raises(E2EError, match="MODEL_REFUSED"):
        DeepSeekExecutor(model="filter-model", api_key="test").complete({"kind": "act"}, timeout=5)


def test_agent_verdicts_explore_overflow_wait_for_reason_and_extract_missing():
    from e2e_web import AssertionFailed

    # act failed & custom blockable error code
    with WebSession(Engine(), name="verdicts", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: {"failed": "button is broken"}),
                    cache=CacheConfig(mode="off")) as s:
        with pytest.raises(AssertionFailed, match="button is broken"):
            s.agent.act("Click save")

    with WebSession(Engine(), name="auth-block", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: {"blocked": "need login", "error_code": "AUTH_REQUIRED"}),
                    cache=CacheConfig(mode="off")) as s:
        with pytest.raises(E2EError, match="AUTH_REQUIRED"):
            s.agent.act("Open settings")

    # assert_ inconclusive verdict with vision hint
    with WebSession(Engine(), name="inconclusive", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: {"verdict": "inconclusive", "reason": "chart not in tree"}),
                    cache=CacheConfig(mode="off")) as s:
        with pytest.raises(AssertionFailed, match="ASSERTION_INCONCLUSIVE.*vision=True"):
            s.agent.assert_("Verify bar chart is green")

    # explore=True CONTEXT_OVERFLOW fails immediately with ASSERTION_INCONCLUSIVE
    def overflow_exec(req, *, timeout):
        raise E2EError("CONTEXT_OVERFLOW", "too long")

    with WebSession(Engine(), name="explore-ovf", app_identity="app",
                    executor=FunctionExecutor(overflow_exec), cache=CacheConfig(mode="off")) as s:
        with pytest.raises(AssertionFailed, match="ASSERTION_INCONCLUSIVE"):
            s.agent.assert_("Find footer", explore=True)

    # wait_for includes last judgment reason on budget exhaustion
    with WebSession(Engine(), name="wait-reason", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: {"passed": False, "reason": "still pending approval"}),
                    cache=CacheConfig(mode="off")) as s:
        with pytest.raises(E2EError, match="last judgment: still pending approval"):
            s.agent.wait_for("Order approved", max_model_calls=1, interval=0.01)

    # extract found=false -> ASSERTION_INCONCLUSIVE, and repair quotes exact issue + required fields
    with WebSession(Engine(), name="extract-missing", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: {"found": False, "missing": "invoice total"}),
                    cache=CacheConfig(mode="off")) as s:
        with pytest.raises(AssertionFailed, match="ASSERTION_INCONCLUSIVE.*invoice total"):
            s.agent.extract("Read total")

    repairs = []

    def repair_extract(req, *, timeout):
        if req.get("repair"):
            repairs.append(req["repair"])
            return {"value": {"total": 42}}
        return {"value": {"wrong": 1}}

    with WebSession(Engine(), name="extract-repair", app_identity="app",
                    executor=FunctionExecutor(repair_extract), cache=CacheConfig(mode="off")) as s:
        got = s.agent.extract("Read total", schema={"type": "object", "required": ["total"],
                                                    "properties": {"total": {"type": "integer"}}})
        assert got == {"total": 42}
    assert repairs and "total" in repairs[0] and "wrong" in repairs[0]


def test_tabs_walks_multi_hop_opener_chain_and_defers_blank_download_tabs():
    from types import SimpleNamespace
    from e2e_web.tabs import Tabs

    class FakePage:
        def __init__(self, url="https://app.example/", opener=None):
            self.url = url
            self._opener = opener
            self.closed = False
            self.context = None

        def opener(self):
            return self._opener

        def is_closed(self):
            return self.closed

    ctx = SimpleNamespace(pages=[])
    p1 = FakePage("https://app.example/1")
    p1.context = ctx
    ctx.pages.append(p1)
    tabs = Tabs(p1, own_initial=True)

    # Blank download-only tab (url == "") is deferred until a document commits.
    dl = FakePage("", opener=p1)
    dl.context = ctx
    ctx.pages.append(dl)
    tabs.refresh()
    assert list(tabs.entries) == [1]

    # Multi-hop opener chain: 1 -> 2 -> 3. Closing 2 then 3 returns focus to 1.
    p2 = FakePage("https://app.example/2", opener=p1)
    p3 = FakePage("https://app.example/3", opener=p2)
    p2.context = p3.context = ctx
    ctx.pages.extend([p2, p3])
    tabs.refresh()
    tabs.active = 3
    p2.closed = True
    tabs.refresh()
    assert tabs.active == 3
    p3.closed = True
    tabs.refresh()
    assert tabs.active == 1


def test_protected_app_allows_rfc9110_tab_rejects_wildcard_port0_and_trailing_delimiters():
    from e2e_web.protected_app import ProtectedApp

    cfg = ProtectedApp.build(
        base_url="https://app.example",
        headers={"X-Custom": "part1\tpart2"},
        credential_origins=("https://api.example/",),
    )
    assert cfg is not None and dict(cfg.headers)["X-Custom"] == "part1\tpart2"

    for bad_origin in (
        "https://*.example.com",
        "https://example.com:0",
        "https://example.com?",
        "https://example.com#",
    ):
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            ProtectedApp.build(headers={"X-Test": "1"}, credential_origins=(bad_origin,))

    # Install routes via URL predicate rather than intercepting every request with "**/*".
    routed = []

    class FakeContext:
        def route(self, matcher, handler):
            routed.append((matcher, handler))

        def unroute(self, matcher, handler):
            routed.remove((matcher, handler))

    uninstall = cfg.install(FakeContext())
    assert len(routed) == 1 and callable(routed[0][0])
    assert routed[0][0]("https://api.example/v1")
    assert not routed[0][0]("https://thirdparty.example/v1")
    uninstall()
    assert routed == []


def test_validate_media_permissions_and_app_log_navigation():
    from types import SimpleNamespace
    from e2e_web.app_log import AppLog
    from e2e_web.browser import validate_media, validate_permissions

    assert validate_media(color_scheme="dark", reduced_motion="reduce") == {
        "color_scheme": "dark", "reduced_motion": "reduce",
    }
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_media(color_scheme="sepia")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_media(reduced_motion="fast")

    assert validate_permissions(["geolocation", "geolocation"], "chromium") == ("geolocation",)
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_permissions("geolocation", "chromium")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_permissions(["camera"], "firefox")

    log = AppLog()
    log.record_navigation("about:blank")
    log.record_navigation("about:srcdoc")
    log.record_navigation("data:text/html,<h1>x</h1>")
    log.record_navigation("https://app.example/checkout?token=secret")
    log.record_navigation("https://app.example/help", background=True)
    log.record_navigation("https://app.example/embed", frame_name="pay")
    class FakePageError:
        stack = "Error: boom\n    at submit (https://app.example/app.js:12:4)"

        def __str__(self):
            return "Error: boom"

    log._page_error(FakePageError())
    # Root /favicon.ico 404 is ignored, but /sub/favicon.ico 404 is kept.
    log._response(SimpleNamespace(status=404, url="https://app.example/favicon.ico",
                                  request=SimpleNamespace(method="GET")))
    log._response(SimpleNamespace(status=404, url="https://app.example/sub/favicon.ico",
                                  request=SimpleNamespace(method="GET")))
    texts = [entry["text"] for entry in log.snapshot()]
    assert texts == [
        "navigated to https://app.example/checkout",
        "a background tab navigated to https://app.example/help",
        'frame "pay" loaded https://app.example/embed',
        "Error: boom at submit (https://app.example/app.js:12:4)",
        "GET https://app.example/sub/favicon.ico 404",
    ]


def test_native_tools_fail_step_and_expanded_blockable_codes(monkeypatch):
    from io import BytesIO
    from e2e_web import AssertionFailed, DeepSeekExecutor, models

    seen_tools = []

    def send(request, *, timeout):
        doc = json.loads(request.data)
        seen_tools.append([t["function"]["name"] for t in doc.get("tools", [])])
        return BytesIO(json.dumps({
            "choices": [{"message": {"tool_calls": [
                {"id": "f1", "type": "function", "function": {"name": "fail_step", "arguments": '{"failed":"order rejected"}'}}
            ]}}],
        }).encode())

    monkeypatch.setattr(models, "urlopen", send)
    executor = DeepSeekExecutor(model="tools-model", api_key="test", native_tools=True)
    with WebSession(Engine(), name="native-fail", app_identity="app", executor=executor,
                    cache=CacheConfig(mode="off")) as s:
        with pytest.raises(AssertionFailed, match="order rejected"):
            s.agent.act("Submit order")
    assert "fail_step" in seen_tools[0]

    for code in ("AUTHENTICATION_FAILED", "SEED_DATA_MISSING", "ENVIRONMENT_UNAVAILABLE"):
        with WebSession(Engine(), name=f"block-{code}", app_identity="app",
                        executor=FunctionExecutor(lambda req, *, c=code, **_: {"blocked": "blocked", "error_code": c}),
                        cache=CacheConfig(mode="off")) as s:
            with pytest.raises(E2EError) as exc_info:
                s.agent.act("Run step")
            assert exc_info.value.code == code


def test_fill_secret_scrubs_plaintext_from_engine_errors():
    from contextlib import contextmanager
    from types import SimpleNamespace
    from e2e_web.browser import BrowserEngine

    secret = Secret("api_pass", "UltraSecretValue!42")

    class LeakyTarget:
        def evaluate(self, script):
            return True if "isContentEditable" in script else "password"

        def is_enabled(self):
            return True

        def is_editable(self):
            return True

        def fill(self, value, *, timeout):
            raise RuntimeError(f"failed to type {value} into field")

    engine = object.__new__(BrowserEngine)

    @contextmanager
    def fake_input_target(*args, **kwargs):
        yield LeakyTarget(), False

    engine._input_target = fake_input_target
    engine.masked_vision = False
    with pytest.raises(E2EError) as exc_info:
        engine.fill_secret(target(), secret, timeout=2)
    assert secret.value not in str(exc_info.value)
    assert "<secret:api_pass>" in str(exc_info.value)


def test_protected_app_header_override_and_context_validators(tmp_path):
    from types import SimpleNamespace
    from e2e_web.protected_app import (
        ProtectedApp,
        header_problem,
        read_init_script,
        validate_locale,
        validate_timezone_id,
        validate_user_agent,
    )

    cfg = ProtectedApp.build(
        base_url="https://app.example/dashboard",
        headers={"X-App-Token": "configured-token", "Accept-Language": "en-US"},
        basic_auth=("alice", Secret("pw", "secret-pass")),
    )
    assert cfg is not None
    assert cfg.configured_headers_for("https://app.example/api")["x-app-token"] == "configured-token"
    assert cfg.configured_headers_for("https://other.example/api") is None

    # ProtectedApp.install replaces same-named page headers case-insensitively.
    installed = []

    class FakeContext:
        def route(self, matcher, handler):
            installed.append((matcher, handler))

    cfg.install(FakeContext())
    assert len(installed) == 1
    matcher, handler = installed[0]
    assert matcher("https://app.example/api") is True
    assert matcher("https://other.example/api") is False

    continued = {}

    class FakeRoute:
        request = SimpleNamespace(
            url="https://app.example/api",
            headers={"X-App-Token": "stale-page-token", "Authorization": "Bearer stale", "x-keep": "yes"},
        )

        def fallback(self, **kwargs):
            continued.update(kwargs)

    handler(FakeRoute())
    hdrs = continued["headers"]
    assert hdrs["x-app-token"] == "configured-token"
    assert hdrs["authorization"] == "Bearer stale"
    assert hdrs["x-keep"] == "yes"

    # Context option validators + header conflict checks
    assert validate_user_agent("MyAgent/1.0") == "MyAgent/1.0"
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_user_agent("   ")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_user_agent("Agent\r\nBad")
    with pytest.raises(E2EError, match="user-agent"):
        validate_user_agent("MyAgent/1.0", headers={"user-agent": "Conflict/1.0"})

    assert validate_locale("zh-Hans-CN") == "zh-Hans-CN"
    assert validate_locale("en-US") == "en-US"
    for bad in ("", "und", "en_US", "123", "en--US"):
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            validate_locale(bad)
    with pytest.raises(E2EError, match="accept-language"):
        validate_locale("en-US", headers={"Accept-Language": "fr-FR"})

    assert validate_timezone_id("UTC") == "UTC"
    assert validate_timezone_id("Asia/Shanghai") == "Asia/Shanghai"
    for bad in ("", "+08:00", "-05:00", "asia/shanghai", "Mars/Phobos"):
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            validate_timezone_id(bad)

    assert header_problem("X-Custom", "a\tb") is None
    assert header_problem("Bad Name", "ok") is not None
    assert header_problem("X-Custom", "bad\nval") is not None

    # read_init_script reads Path and sanitizes sourceURL
    script_file = tmp_path / "init.js"
    script_file.write_text("window.__loaded = 1;", encoding="utf-8")
    loaded = read_init_script(script_file)
    assert "window.__loaded = 1;" in loaded and "//# sourceURL=" in loaded
    assert read_init_script("window.__inline = 2;") == "window.__inline = 2;"
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        read_init_script(tmp_path / "missing.js")


def test_web_chromium_sandbox_and_persistent_cdp_creation_option_guards(monkeypatch):
    from unittest.mock import Mock
    from e2e_web import Web

    with pytest.raises(E2EError, match="chromium_sandbox"):
        Web(chromium_sandbox="no")

    pw = Mock()
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: Mock(start=lambda: pw))
    with Web(chromium_sandbox=False):
        assert pw.chromium.launch.call_args.kwargs["chromium_sandbox"] is False

    pw.chromium.launch.side_effect = RuntimeError("BrowserType.launch: Chromium sandboxing failed! check kernel")
    with pytest.raises(E2EError, match="chromium_sandbox=False") as exc_info:
        with Web():
            pass
    assert exc_info.value.code == "BROWSER_CONNECTION_FAILED"

    # Persistent CDP rejects creation-only session options
    pw.chromium.launch.side_effect = None
    default_ctx = Mock()
    page = Mock()
    default_ctx.pages = [page]
    cdp_browser = Mock()
    cdp_browser.contexts = [default_ctx]
    pw.chromium.connect_over_cdp.return_value = cdp_browser
    host = Web(cdp_url="http://browser.test", reconnect_endpoint="http://browser.test")
    with host:
        for bad_kwargs in (
            {"user_agent": "Bot/1.0"},
            {"locale": "en-US"},
            {"timezone_id": "UTC"},
            {"headers": {"X-Test": "1"}},
            {"basic_auth": ("u", "p")},
            {"context_options": {"locale": "en-US"}},
        ):
            with pytest.raises(E2EError, match="persistent CDP"):
                host.session(name="bad-cdp", app_identity="app", **bad_kwargs)


def test_routes_pattern_matching_validation_and_continue_merging(tmp_path):
    import re
    from types import SimpleNamespace
    from e2e_web.protected_app import ProtectedApp
    from e2e_web.routes import WebRoute, compile_route_pattern, route_pattern_matches

    assert route_pattern_matches("**/api/*/items\\?v=?", "https://app.example/v1/api/42/items?v=2")
    assert not route_pattern_matches("**/api/*/items\\?v=?", "https://app.example/v1/api/42/99/items?v=2")
    assert route_pattern_matches(re.compile(r"/orders/\d+$"), "https://app.example/orders/123")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        compile_route_pattern("")

    calls = []

    class FakePwRoute:
        def __init__(self, url="https://app.example/api", headers=None):
            self.request = SimpleNamespace(
                url=url, method="GET", resource_type="fetch", headers=headers or {},
                post_data=None, is_navigation_request=lambda: False,
            )

        def fulfill(self, **kwargs):
            calls.append(("fulfill", kwargs))

        def continue_(self, **kwargs):
            calls.append(("continue", kwargs))

        def abort(self, error_code=None):
            calls.append(("abort", error_code))

    # Validation checks on fulfill
    r = WebRoute(FakePwRoute(), resolve_url=lambda u: u, configured_headers=lambda u: None, note_abort=lambda u: None)
    with pytest.raises(E2EError, match="status"):
        r.fulfill(status=99)
    with pytest.raises(E2EError, match="status"):
        r.fulfill(status=True)
    with pytest.raises(E2EError, match="takes one of"):
        r.fulfill(body="hi", json={"a": 1})
    with pytest.raises(E2EError, match="finite"):
        r.fulfill(json={"bad": float("nan")})
    with pytest.raises(E2EError, match="not a readable file"):
        r.fulfill(path=tmp_path / "nope.bin")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        r.fulfill(headers={"X-Bad": "line1\nline2"})

    # Valid fulfill with multiline set-cookie + double-decision rejection
    r.fulfill(status=201, json={"ok": True}, headers={"Set-Cookie": "a=1\nb=2"})
    assert calls[-1][0] == "fulfill"
    assert calls[-1][1]["status"] == 201
    assert calls[-1][1]["json"] == {"ok": True}
    assert calls[-1][1]["headers"]["Set-Cookie"] == "a=1\nb=2"
    with pytest.raises(E2EError, match="already decided"):
        r.abort()

    # continue_ merges ProtectedApp headers, removes None headers, enforces scheme preservation
    protected = ProtectedApp.build(base_url="https://app.example/", headers={"X-Auth": "tok"})
    r2 = WebRoute(
        FakePwRoute("https://app.example/data", {"x-auth": "old", "x-drop": "1", "x-keep": "2"}),
        resolve_url=lambda u: u,
        configured_headers=protected.configured_headers_for,
        note_abort=lambda u: None,
    )
    with pytest.raises(E2EError, match="scheme"):
        r2.continue_(url="file:///etc/passwd")
    with pytest.raises(E2EError, match="scheme"):
        r2.continue_(url="http://app.example/downgrade")
    r2.continue_(headers={**r2.request.headers, "x-drop": None, "X-Added": "3"})
    merged = calls[-1][1]["headers"]
    assert merged["x-auth"] == "tok"
    assert "x-drop" not in merged and merged["x-keep"] == "2" and merged["x-added"] == "3"


def test_evaluation_boundary_compile_and_decode():
    from e2e_web.evaluation import compile_evaluation, decode_evaluation, validate_eval_argument

    src = compile_evaluation("x => x + 1", has_argument=True)
    assert "getPrototypeOf" in src and "expr(arg)" in src
    assert validate_eval_argument({"ok": [1, True, None]}) == {"ok": [1, True, None]}
    assert decode_evaluation('{"ok":true,"value":42}') == 42

    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        compile_evaluation("   ", has_argument=False)
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_eval_argument(float("nan"))
    cyclic: dict = {}
    cyclic["self"] = cyclic
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_eval_argument(cyclic)
    with pytest.raises(E2EError) as exc_thrown:
        decode_evaluation('{"ok":false,"message":"ReferenceError: nope"}')
    assert exc_thrown.value.code == "EVALUATE_FAILED"
    with pytest.raises(E2EError) as exc_invalid:
        decode_evaluation('{"ok":false,"invalid":"contains a cycle"}')
    assert exc_invalid.value.code == "INVALID_ARGUMENT"


def test_cache_end_mismatch_self_heals_without_repair_and_evicts_with_repair(tmp_path):
    class DriftEngine:
        name = "drift"

        def __init__(self, outcome_label="Saved v1", start_url="https://app.example/form"):
            self.outcome_label = outcome_label
            self.url = start_url
            self.saved = False
            self.repaired = False
            self.actions = []

        def observe(self, *, timeout):
            lines = ['- button "Apply"']
            if self.saved:
                lines.append(f'- status "{self.outcome_label}"')
            if self.repaired:
                lines.append('- status "Repaired"')
            return dict(id="obs", url=self.url, tree="\n".join(lines), frames=[], active_tab=1, tab_count=1)

        def perform(self, action, *, timeout):
            self.actions.append(action)
            if action["op"] == "click" and action["target"].get("name") == "Apply":
                self.saved = True
            elif action["op"] == "click" and action["target"].get("name") == "Fix":
                self.repaired = True
            return {"ok": True}

    cache_dir = tmp_path / "cache"
    apply_btn = dict(by="role", value="button", name="Apply")

    def initial_model(req, *, timeout):
        if not req["history"]:
            return {"action": dict(op="click", target=apply_btn)}
        return {"done": True, "summary": "Applied"}

    # 1. Record and confirm v1
    with WebSession(DriftEngine("Saved v1"), name="heal", app_identity="app",
                    executor=FunctionExecutor(initial_model),
                    cache=CacheConfig(directory=cache_dir)) as s1:
        s1.agent.act("Save form")
        s1.verify(lambda: s1.engine.saved)

    # 2. Outcome text drifted to "Saved v2": model concludes without repair -> self-heals!
    with WebSession(DriftEngine("Saved v2"), name="heal", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: {"done": True, "summary": "Applied v2"}),
                    cache=CacheConfig(directory=cache_dir)) as s2:
        r2 = s2.agent.act("Save form")
        assert r2.cache["mode"] == "handoff"
        assert r2.cache["reason"] == "end-mismatch"
        assert "missing" in r2.cache["detail"]
        s2.verify(lambda: s2.engine.saved)

    # 3. Third run replays v2 with zero model calls!
    with WebSession(DriftEngine("Saved v2"), name="heal", app_identity="app",
                    executor=FunctionExecutor(lambda req, **_: pytest.fail("should replay")),
                    cache=CacheConfig(directory=cache_dir)) as s3:
        r3 = s3.agent.act("Save form")
        assert r3.cache["mode"] == "replay" and r3.model_calls == 0
        s3.verify(lambda: s3.engine.saved)

    # 4. Wrong-context reports diagnostic detail without breaking execution
    with WebSession(DriftEngine("Saved v2", start_url="https://app.example/other"), name="heal", app_identity="app",
                    executor=FunctionExecutor(initial_model),
                    cache=CacheConfig(directory=cache_dir, mode="read-only")) as s_wrong:
        r_wrong = s_wrong.agent.act("Save form")
        assert r_wrong.cache["mode"] == "miss" and r_wrong.cache["reason"] == "wrong-context"
        assert "/form" in r_wrong.cache["detail"] and "/other" in r_wrong.cache["detail"]

    # 5. Outcome drifted to "Saved v3" AND model dispatches a repair action -> evicts stale entry
    def repair_model(req, *, timeout):
        if any(item.get("action", {}).get("target", {}).get("name") == "Fix" for item in req["history"]):
            return {"done": True, "summary": "Fixed"}
        return {"action": dict(op="click", target=dict(by="role", value="button", name="Fix"))}

    with WebSession(DriftEngine("Saved v3"), name="heal", app_identity="app",
                    executor=FunctionExecutor(repair_model),
                    cache=CacheConfig(directory=cache_dir)) as s4:
        r4 = s4.agent.act("Save form")
        assert r4.cache["mode"] == "handoff" and r4.cache["reason"] == "end-mismatch"
        s4.verify(lambda: s4.engine.repaired)
    assert list(cache_dir.glob("*.json")) == []


def test_model_usage_cache_write_token_accounting_reasoning_and_app_log_status_text(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace
    from e2e_web import DeepSeekExecutor, models
    from e2e_web.app_log import AppLog

    secret = Secret("api_key", "VeryPrivateReasoningSecret99")
    long_reason = f"Checked token {secret.value} " + ("detail " * 120)
    responses = iter([
        {
            "choices": [{"message": {"content": '{"done":true,"summary":"ok"}', "reasoning_content": long_reason}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 50, "cache_creation_input_tokens": 300},
        },
        {
            "choices": [{"message": {"content": '{"passed":true,"reason":"ok"}'}}],
            # Missing usage triggers adapter-upper-bound accounting
        },
    ])
    monkeypatch.setattr(models, "urlopen", lambda req, *, timeout: BytesIO(json.dumps(next(responses)).encode()))
    executor = DeepSeekExecutor(model="reason-model", api_key="test")
    with WebSession(Engine(), name="usage-test", app_identity="app", executor=executor,
                    secrets=(secret,), cache=CacheConfig(mode="off")) as s:
        s.agent.act("Check state")
        s.agent.assert_("State looks good")
        assert s.steps[0].model_usage["cache_write_tokens"] == 300
        assert "token_accounting" not in s.steps[0].model_usage
        assert secret.value not in s.steps[0].reasoning
        assert "<secret:api_key>" in s.steps[0].reasoning
        assert len(s.steps[0].reasoning.encode()) <= 600
        assert s.steps[1].model_usage["token_accounting"] == "adapter-upper-bound"
        assert s.total_usage["token_accounting"] == "adapter-upper-bound"

    # AppLog appends status_text when present, omits when absent/empty
    log = AppLog()
    log._response(SimpleNamespace(status=500, status_text="Internal Server Error",
                                  url="https://app.example/api", request=SimpleNamespace(method="POST")))
    log._response(SimpleNamespace(status=502, status_text="",
                                  url="https://app.example/gw", request=SimpleNamespace(method="GET")))
    assert [e["text"] for e in log.snapshot()] == [
        "POST https://app.example/api 500 Internal Server Error",
        "GET https://app.example/gw 502",
    ]


def test_redaction_handles_serialized_fragments_and_known_markers():
    import base64
    from e2e_web._utils import Ledger

    ledger = Ledger()
    ledger.register(Secret("apiKey", 'Tést "Key"\tLongValue'))
    ledger.register_redaction("api", "short")
    assert ledger.redact("<secret:apiKey> api") == "<secret:apiKey> <secret:short>"
    assert ledger.redact(r"T%C3%A9ST+&quot;KEY&quot;\u0009LONGVALUE") == "<secret:apiKey>"
    assert ledger.redact_cut("prefix TÉST \"Ke") == "prefix <secret:apiKey>"
    encoded = base64.urlsafe_b64encode(b"Key\" LongValue").decode().rstrip("=")
    assert ledger.redact_fragments("pre" + encoded) == "<secret:apiKey>"
    encoded_value = base64.b64encode('Tést "Key"\tLongValue'.encode()).decode()
    assert ledger.redact("other" + encoded_value) == "<secret:apiKey>"


def test_model_batches_actions_and_writes_a_redacted_devtools_trace(tmp_path):
    secret = Secret("wire", "ProviderPrivateValue123")
    engine = Engine()
    hooks = []
    requests = []

    def decide(request, *, timeout):
        requests.append(request)
        if not request["history"]:
            return {"actions": [dict(op="fill", target=target(), value="hello"),
                                dict(op="click", target=target("button", "Apply"))]}
        return {"done": True, "summary": secret.value}

    with WebSession(engine, name="batch", app_identity="app", executor=FunctionExecutor(decide),
                    artifacts_dir=tmp_path, trace_models=True, secrets=(secret,),
                    cache=CacheConfig(mode="off")) as session:
        result = session.agent.act("Apply input", {"value": "hello"},
                                   on_action=lambda action: hooks.append(action["action"]["op"]))
        assert (result.actions, result.model_calls) == (2, 2)
        assert "ProviderPrivateValue" not in result.summary
        assert hooks == ["fill", "click"]
        assert {event["category"] for event in session.steps[-1].events} >= {"model", "engine", "observation"}

    raw = (tmp_path / "ai-trace.json").read_text()
    assert secret.value not in raw
    trace = json.loads(raw)
    assert len(trace["runs"]) == 1 and len(trace["steps"]) == 2
    assert all(step["run_id"] == trace["runs"][0]["id"] for step in trace["steps"])
    assert json.loads(trace["steps"][1]["output"])["summary"] == "<secret:wire>"


def test_extract_projects_schema_and_validates_the_original_rules():
    requests = []

    def extract(request, *, timeout):
        requests.append(request)
        assert request["schema"] == {"type": "string"}
        return {"value": "no"} if len(requests) == 1 else {"value": "OK-123"}

    with WebSession(Engine(), name="extract", app_identity="app", judge=FunctionExecutor(extract),
                    cache=CacheConfig(mode="off")) as session:
        assert session.agent.extract("Read code", schema={"type": "string", "pattern": "^OK-"}) == "OK-123"
    assert len(requests) == 2


def test_before_action_hook_error_is_not_retried_by_the_model():
    def reject(event):
        raise E2EError("ACTION_FAILED", "blocked by the hook")

    calls = []

    def decide(request, *, timeout):
        calls.append(request)
        return {"action": dict(op="click", target=target("button", "Apply"))}

    with WebSession(Engine(), name="hooks", app_identity="app", executor=FunctionExecutor(decide),
                    cache=CacheConfig(mode="off")) as session:
        with pytest.raises(E2EError, match="blocked by the hook"):
            session.agent.act("Apply", on_before_action=reject)
        assert len(calls) == 1 and not session.engine.actions

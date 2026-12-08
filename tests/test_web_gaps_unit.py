"""Unit tests for gestures, visual diff PNGs, SampleHistory, structured anchors, and StepExecutor."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from e2e_web import (
    AgentConfig,
    AssertionFailed,
    CacheConfig,
    E2EError,
    ExecutorModelCall,
    FunctionExecutor,
    SampleHistory,
    Secret,
    StepTurn,
    StepVerdict,
    WebSession,
    is_step_executor,
)
from e2e_web.cache import (
    SCHEMA,
    describe_structured_delta,
    structured_delta_evidenced,
    structured_delta_mismatch,
    valid_entry,
)
from e2e_web.image import _encode
from e2e_web.visual_baselines import compare_png_with_diff, save_visual_diff_artifacts
from e2e_web.web_gestures import (
    parse_point,
    validate_direction,
    validate_long_press_duration,
    validate_modifiers,
    validate_momentum,
    validate_swipe_duration,
)


def _solid_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    pixels = bytearray(bytes(rgba) * (width * height))
    return _encode(pixels, width, height, 4)


def _patch_png(width: int, height: int, base: tuple[int, int, int, int], patch: tuple[int, int, int, int]) -> bytes:
    pixels = bytearray(bytes(base) * (width * height))
    pixels[0:4] = bytes(patch)
    return _encode(pixels, width, height, 4)


class _StubEngine:
    name = "stub-web"

    def __init__(self) -> None:
        self.actions: list[dict] = []
        self.secrets_filled: list[tuple[dict, str]] = []
        self.nodes = [
            {"id": "n1", "role": "button", "name": "Save", "value": ""},
            {"id": "n2", "role": "textbox", "name": "Password", "value": "", "secure": True},
        ]

    def observe(self, *, timeout: float) -> dict:
        return {
            "id": "obs-1",
            "url": "https://app.example/form",
            "title": "Form",
            "tree": '- button "Save"\n- textbox "Password" [secure]',
            "frames": [],
            "nodes": list(self.nodes),
            "viewport": {"width": 1280, "height": 720},
            "truncated": False,
        }

    def perform(self, action: dict, *, timeout: float):
        self.actions.append(action)
        return {"ok": True}

    def fill_secret(self, descriptor: dict, secret: Secret, *, timeout: float) -> None:
        self.secrets_filled.append((descriptor, secret.value))


def test_gesture_validators_accept_valid_and_reject_bad_inputs():
    assert parse_point(10, 20) == (10.0, 20.0)
    assert parse_point((3, 4)) == (3.0, 4.0)
    assert parse_point({"x": 5, "y": 6}) == (5.0, 6.0)
    for bad in ((-1, 0), {"x": 1}, (math.nan, 1), (True, 1)):
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            parse_point(bad)

    assert validate_modifiers(["Shift", "Control"], "click") == ["Shift", "Control"]
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_modifiers(["Shift", "Shift"], "click")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_modifiers(["Bogus"], "click")

    assert validate_long_press_duration(None) == 0.5
    assert validate_long_press_duration(1.2) == 1.2
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_long_press_duration(0.05)

    assert validate_swipe_duration(0.25) == 250
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_swipe_duration(0.005)

    assert validate_direction("down") == "down"
    assert validate_momentum("slow") == "slow"
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_direction("diagonal")
    with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
        validate_momentum("warp")


def test_visual_diff_png_and_threshold_and_artifacts(tmp_path: Path):
    base = _solid_png(4, 4, (20, 40, 60, 255))
    changed = _patch_png(4, 4, (20, 40, 60, 255), (200, 40, 60, 255))
    slight = _patch_png(4, 4, (20, 40, 60, 255), (25, 40, 60, 255))

    mismatch = compare_png_with_diff(changed, base, max_diff_ratio=0.0, render_diff=True)
    assert not mismatch.matched
    assert mismatch.diff_pixels == 1
    assert mismatch.total_pixels == 16
    assert mismatch.diff_png is not None
    assert mismatch.diff_png.startswith(b"\x89PNG\r\n\x1a\n")

    tolerant = compare_png_with_diff(slight, base, threshold=0.05)
    assert tolerant.matched

    explicit_diff = tmp_path / "custom-diff.png"
    saved = save_visual_diff_artifacts(
        tmp_path / "artifacts", "checkout card",
        actual=changed, expected=base, diff_png=mismatch.diff_png, diff_path=explicit_diff,
    )
    assert explicit_diff.exists()
    assert Path(saved["actual"]).exists()
    assert Path(saved["expected"]).exists()


def test_sample_history_folds_and_redacts_before_clipping():
    secret = "super-secret-token-999"
    history = SampleHistory("to_have_text", redact=lambda text: text.replace(secret, "<secret:tok>"))
    history.add(f"loading {secret}")
    history.add(f"loading {secret}")
    history.add("step-2")
    history.add("step-3")
    history.add("step-4")
    history.add("step-5")

    detail = history.detail()
    assert secret not in detail
    assert "<secret:tok>" in detail
    assert "x2" in detail
    assert "… -> " in detail
    assert "step-5" in detail


def test_structured_end_state_anchors_priorities_tiers_alerts_and_cjk_counts():
    before = [
        {"id": "n1", "role": "textbox", "name": "Title", "value": ""},
        {"id": "n2", "role": "text", "name": "41件です"},
        {"id": "n3", "role": "button", "name": "Submit", "test_id": "btn-1"},
    ]
    after = [
        {"id": "n1", "role": "textbox", "name": "Title", "value": "Report"},
        {"id": "n2", "role": "text", "name": "42件です"},
        {"id": "n4", "role": "status", "name": "Saved successfully", "test_id": "toast-99"},
        {"id": "n5", "role": "text", "name": "第3条"},
    ]
    delta = describe_structured_delta(before, after, route_moved=False)
    assert delta.appeared[0]["role"] == "status"
    assert delta.appeared[0]["name"] == "Saved successfully"
    # Running CJK count (41件です -> 42件です) is filtered out as data, while ordinal 第3条 stays.
    names = [item.get("name") for item in delta.appeared]
    assert "42件です" not in names
    assert "第3条" in names

    # Tiered test_id churn forgiveness on appeared anchors.
    replay_live = [
        {"id": "n1", "role": "textbox", "name": "Title", "value": "Report"},
        {"id": "n4", "role": "status", "name": "Saved successfully", "test_id": "toast-100"},
        {"id": "n5", "role": "text", "name": "第3条"},
    ]
    assert structured_delta_mismatch(delta.appeared, delta.gone, replay_live, before) is None

    # Unrecorded alert fails verification even when all other anchors match.
    with_alert = [*replay_live, {"id": "n9", "role": "alert", "name": "Rate limit exceeded at 12:34"}]
    mismatch = structured_delta_mismatch(delta.appeared, delta.gone, with_alert, before)
    assert mismatch is not None
    assert len(mismatch.unrecorded_alerts) == 1

    # Echo exclusion: typing alone is not evidence when another outcome anchor didn't move.
    assert structured_delta_evidenced(delta.appeared, delta.gone, before, [{"role": "textbox", "name": "Title"}]) is True
    assert structured_delta_evidenced(delta.appeared, delta.gone, replay_live, [{"role": "textbox", "name": "Title"}]) is False

    # Cache validator accepts valid structured anchors and rejects malformed ones.
    key = "a" * 64
    base_entry = {
        "schema": SCHEMA,
        "key": key,
        "provenance": {"test": "t"},
        "start": "/a",
        "end": "/b",
        "start_origin": key,
        "end_origin": key,
        "action_origins": [key],
        "actions": [{"op": "click", "target": {"by": "semantic", "value": "button", "name": "Go"}}],
        "appeared": [],
        "gone": [],
        "end_anchors": [{"role": "status", "name": "Saved"}],
        "gone_anchors": [],
    }
    assert valid_entry(base_entry, key)
    bad_entry = dict(base_entry, end_anchors=[{"role": "status", "states": {"checked": "yes"}}])
    assert not valid_entry(bad_entry, key)


def test_step_executor_protocol_usage_merging_memory_and_verdicts(tmp_path: Path):
    engine = _StubEngine()
    secret = Secret("pw", "top-secret-42", purpose="password")

    class CustomStepExecutor:
        name = "custom-brain"
        cache = "off"
        vision = True

        def run_step(self, ctx):
            ctx.attempt.memory["visits"] = ctx.attempt.memory.get("visits", 0) + 1
            obs = ctx.observe(tree=True)
            assert "Save" in obs["text"]
            ctx.budgets.record_model_call(
                ExecutorModelCall(
                    input_tokens=120,
                    output_tokens=30,
                    cache_read_tokens=40,
                    estimated_cost_usd=0.0025,
                    provider="custom-llm",
                    model_id="brain-v1",
                    reasoning="Click save after filling secret",
                )
            )
            if ctx.step.kind == "act":
                ctx.actions.type_secret("n2", "pw")
                ctx.actions.tap("n1", modifiers=["Shift"])
                ctx.attach_transcript("trace with top-secret-42 inside")
                ctx.attach_screenshot(_solid_png(2, 2, (0, 255, 0, 255)), "after-save")
                return StepVerdict("passed", "saved form")
            assert ctx.step.vision == "only"
            return StepVerdict("passed", "form looks saved")

    executor = CustomStepExecutor()
    assert is_step_executor(executor)

    with WebSession(
        engine,
        executor=executor,
        name="step-exec-test",
        app_identity="app",
        cache=CacheConfig(mode="off"),
        artifacts_dir=tmp_path,
    ) as session:
        result = session.agent.act("save form", params={"password": secret})
        assert result.summary == "saved form"
        assert result.actions == 2
        assert result.model_calls == 1
        assert engine.secrets_filled[0][1] == "top-secret-42"
        assert engine.actions[0]["modifiers"] == ["Shift"]

        session.agent.assert_("form is saved", vision="only")
        assert session._executor_memory["visits"] == 2
        assert session.total_usage["prompt_tokens"] == 240
        assert session.total_usage["completion_tokens"] == 60
        assert session.total_usage["cached_prompt_tokens"] == 80
        assert session.total_usage["estimated_cost_usd"] == pytest.approx(0.005)
        transcript = (tmp_path / "step-0-transcript.log").read_text(encoding="utf-8")
        assert "top-secret-42" not in transcript


def test_step_executor_validates_actions_and_secret_handles_before_dispatch():
    engine = _StubEngine()
    secret = Secret("pw", "top-secret-42", purpose="password")

    class Executor:
        name = "validated-actions"

        def run_step(self, ctx):
            ctx.observe()
            with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
                ctx.actions.resize(False, 600)
            with pytest.raises(E2EError, match="POLICY_DENIED"):
                ctx.actions.type_secret("n2", "pw")
            assert ctx.budgets.actions_used() == 0
            assert not ctx.step.secrets
            return StepVerdict("passed", "validated")

    with WebSession(
        engine, executor=Executor(), name="validation", app_identity="app",
        secrets=(secret,), cache=CacheConfig(mode="off"),
    ) as session:
        session.agent.act("check input", {"fake": {"kind": "secret", "name": "pw"}})
    assert not engine.actions
    assert not engine.secrets_filled


def test_step_executor_exposes_judge_and_keeps_bounded_turns():
    secret = Secret("pw", "top-secret-42", purpose="password")

    class Executor:
        name = "whole-step"
        judge = FunctionExecutor(lambda request, timeout: {"value": "Saved"})

        def run_step(self, ctx):
            assert ctx.step.kind == "assert"
            assert ctx.model is self.judge
            ctx.attach_turns([StepTurn(index, ("read(top-secret-42)",), "Saved") for index in range(1, 15)])
            return StepVerdict("passed", "saved")

    with WebSession(
        _StubEngine(), executor=Executor(), name="judgment", app_identity="app",
        secrets=(secret,), cache=CacheConfig(mode="off"),
    ) as session:
        session.agent.assert_("Check the status")
        turns = session.steps[-1].turns
        assert len(turns) == 12 and turns[0].index == 3 and turns[-1].index == 14
        assert "top-secret-42" not in repr(turns)
        assert session.agent.extract("Extract the status") == "Saved"


def test_step_executor_enforces_budgets_assert_mutation_and_verdict_guards():
    engine = _StubEngine()

    class BadExecutor:
        name = "bad-brain"

        def __init__(self, mode: str) -> None:
            self.mode = mode

        def run_step(self, ctx):
            if self.mode == "model-cap":
                ctx.budgets.record_model_call()
                ctx.budgets.record_model_call()
                return StepVerdict("passed", "never")
            if self.mode == "mutate-in-assert":
                ctx.observe()
                ctx.actions.tap("n1")
                return StepVerdict("passed", "never")
            if self.mode == "invent-runtime-code":
                return StepVerdict("blocked", "timeout", error_code="STEP_TIMEOUT")
            if self.mode == "fail-assert":
                return StepVerdict("failed", "banner missing")
            return StepVerdict("blocked", "env down", error_code="ENVIRONMENT_UNAVAILABLE")

    with WebSession(
        engine,
        executor=BadExecutor("model-cap"),
        name="budget-test",
        app_identity="app",
        agent=AgentConfig(max_model_calls=1),
        cache=CacheConfig(mode="off"),
    ) as session:
        with pytest.raises(E2EError, match="STEP_BUDGET_EXHAUSTED"):
            session.agent.act("exceed budget")

    with WebSession(
        engine,
        executor=BadExecutor("mutate-in-assert"),
        name="assert-mut",
        app_identity="app",
        cache=CacheConfig(mode="off"),
    ) as session:
        with pytest.raises(E2EError, match="POLICY_DENIED"):
            session.agent.assert_("cannot tap")

    with WebSession(
        engine,
        executor=BadExecutor("invent-runtime-code"),
        name="runtime-code",
        app_identity="app",
        cache=CacheConfig(mode="off"),
    ) as session:
        with pytest.raises(E2EError, match="MODEL_OUTPUT_INVALID"):
            session.agent.act("bad verdict")

    with WebSession(
        engine,
        executor=BadExecutor("fail-assert"),
        name="fail-assert",
        app_identity="app",
        cache=CacheConfig(mode="off"),
    ) as session:
        with pytest.raises(AssertionFailed, match="banner missing"):
            session.agent.assert_("banner shown")
        with pytest.raises(E2EError, match="UNSUPPORTED_CAPABILITY"):
            session.agent.assert_("visual check", vision=True)

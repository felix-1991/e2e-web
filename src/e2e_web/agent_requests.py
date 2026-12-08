"""Model request construction, history compaction, derived-value provenance, and executor invocation."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import time
from typing import Any
from uuid import uuid4

from ._utils import Deadline, canonical
from .agent_history import (
    bound_history,
    build_prior_steps,
    derived_reason,
    note_shown_texts,
    replay_inputs,
    target_purpose,
    verbatim_actions,
)
from .step_executor import decision_model
from .agent_support import (
    ACTIVATION_OPS,
    FOCUS_ONLY_KEYS,
    INTERACTIVE_ROLES,
    fit_request,
    repair_note,
    shrink_request,
)
from .browser import BrowserEngine
from .cache import complete_view
from .errors import AssertionFailed, E2EError
from .model_errors import unserved_model_explanation
from .models import ChatCompletionsExecutor, _model_step


def capture_model_image(session: Any, deadline: Deadline):
    if not session._vision_allowed():
        raise E2EError("POLICY_DENIED", "vision disabled while secrets are registered on an engine without masking")
    capture = getattr(session.engine, "capture_vision", None)
    if callable(capture):
        return session._read_browser(deadline, lambda left: capture(timeout=left))
    screenshot = getattr(session.engine, "screenshot", None)
    if not callable(screenshot):
        raise E2EError("UNSUPPORTED_CAPABILITY", "this engine cannot capture a screenshot")
    return session._read_browser(deadline, lambda left: screenshot(timeout=left)), None


def build_model_request(
    agent: Any,
    *,
    kind: str,
    instruction: str,
    params: dict[str, Any],
    observation: dict[str, Any],
    vision: Any,
    history: list[dict[str, Any]] | None,
    schema: Any,
    repair: str | None,
    single_action: bool,
    explore: bool,
    after_action: dict[str, Any] | None,
    after_op: str | None,
    focus_key: bool,
    wind_down: str | None,
    force_conclude: bool,
) -> tuple[dict[str, Any], bool]:
    s = agent._s
    request: dict[str, Any] = {
        "kind": kind,
        "instruction": s._ledger.redact(instruction),
        "params": params,
        "context": s._ledger.redact(s.config.context),
        "observation": observation,
    }
    semantic_unchanged = bool(
        after_action
        and after_op in ACTIVATION_OPS
        and not focus_key
        and complete_view(after_action)
        and complete_view(observation)
        and not (observation.get("dialogs") or observation.get("downloads"))
        and agent._observation_shape(after_action) == agent._observation_shape(observation)
    )
    if semantic_unchanged:
        request["action_effect"] = (
            "After waiting, the semantic listing and tabs match the pre-action observation. "
            "If it could commit a change, check its outcome before trying again."
        )
    _apply_request_flags(
        s, request, kind=kind, vision=vision, history=history, schema=schema, repair=repair,
        single_action=single_action, explore=explore, wind_down=wind_down, force_conclude=force_conclude,
    )
    return request, semantic_unchanged


def _apply_request_flags(
    session: Any,
    request: dict[str, Any],
    *,
    kind: str,
    vision: Any,
    history: list[dict[str, Any]] | None,
    schema: Any,
    repair: str | None,
    single_action: bool,
    explore: bool,
    wind_down: str | None,
    force_conclude: bool,
) -> None:
    if explore:
        request["explore"] = True
    if (kind == "act" or explore) and vision == "on_demand" and session._vision_allowed():
        request["vision_mode"] = "on_demand"
    if single_action:
        request["single_action"] = True
    if wind_down:
        request["wind_down"] = wind_down
    if force_conclude:
        request["force_conclude"] = True
    if kind == "act" and not explore and session.config.stateful:
        request["stateful"] = True
    if history is not None:
        request["history"] = bound_history(history)
        if not explore:
            request["prior_steps"] = build_prior_steps(session)
        request["tools"] = [
            {"name": t.name, "description": t.description, "schema": t.schema, "mutates": t.mutates}
            for t in session.tools.values()
            if not explore or not t.mutates
        ]
    if schema is not None:
        request["schema"] = schema
    if repair:
        request["repair"] = repair


def attach_request_screenshot(
    agent: Any,
    request: dict[str, Any],
    observation: dict[str, Any],
    *,
    vision: Any,
    history: list[dict[str, Any]] | None,
    capture_requested: bool,
    image: Any,
    semantic_unchanged: bool,
    deadline: Deadline,
) -> None:
    s = agent._s
    zero_interactive = (
        vision == "on_demand"
        and not history
        and s._vision_allowed()
        and isinstance(s.engine, BrowserEngine)
        and isinstance(observation.get("nodes"), list)
        and not any(node.get("editable") or node.get("role") in INTERACTIVE_ROLES for node in observation["nodes"])
    )
    previous_digest = getattr(agent, "_last_screenshot_digest", None)
    agent._last_capture = None
    should_capture = vision is True or vision == "only" or (
        vision == "on_demand"
        and (
            capture_requested
            or observation.get("tree_unavailable")
            or zero_interactive
            or (getattr(agent, "_pixels_shown", False) and s._vision_allowed())
        )
    )
    if not should_capture:
        return
    revision = s._connection_revision
    data, visual = image if image is not None else capture_model_image(s, deadline)
    if s._connection_revision != revision and vision != "only":
        observation = agent._last_observation = s._observe(deadline, fallback=bool(vision))
        request["observation"] = observation
        request.pop("action_effect", None)
        semantic_unchanged = False
        note_shown_texts(agent, observation)
    if visual is not None:
        request["visual"] = visual
        agent._last_visual = visual
    current_digest = hashlib.sha256(data).hexdigest()
    agent._last_screenshot_digest = current_digest
    if semantic_unchanged and previous_digest is not None and current_digest != previous_digest:
        request["action_effect"] = "Listed nodes are unchanged, but the screenshot changed."
    request["screenshot"] = base64.b64encode(data).decode()
    agent._last_capture = data
    agent._pixels_shown = True


def _redact_request_payload(session: Any, document: dict[str, Any]) -> dict[str, Any]:
    screenshot = document.get("screenshot")
    payload = session._ledger.redact({key: value for key, value in document.items() if key != "screenshot"})
    if screenshot:
        payload["screenshot"] = screenshot
    return payload


def _try_recover_overflow(
    session: Any,
    request: dict[str, Any],
    *,
    explore: bool,
    overflow_retried: bool,
    attempt: int,
) -> tuple[bool, dict[str, Any]]:
    if explore:
        raise AssertionFailed("ASSERTION_INCONCLUSIVE", "context window overflow while exploring viewport evidence") from None
    if overflow_retried or attempt >= 2:
        return False, request
    before_size = len(canonical(request).encode())
    shrunk = shrink_request(request)
    retained = bool(session._screen_presenter.messages)
    if retained or len(canonical(shrunk).encode()) < before_size:
        if retained:
            session._screen_presenter.restart_conversation()
        return True, shrunk
    return False, request


def _run_executor_attempt(
    session: Any,
    executor: Any,
    payload: dict[str, Any],
    *,
    kind: str,
    row: Any,
    deadline: Deadline,
    history: list[dict[str, Any]] | None,
    native: bool,
    wire_budget: bool,
) -> Any:
    wire = {} if session._model_trace is not None else None
    usage_scope = _model_step.set((
        row.model_usage, native,
        session._screen_presenter if native and kind == "act" else None,
        len(history or ()),
        session.config.max_input_tokens if wire_budget else None,
        (row, session._ledger.redact_cut),
        wire,
    ))
    model_started = time.monotonic()
    started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    answer = error = None
    try:
        answer = executor.complete(payload, timeout=deadline.remaining())
        deadline.remaining()
        return answer
    except E2EError as exc:
        if explanation := unserved_model_explanation(exc):
            row.explanation = explanation
        error = {"code": exc.code, "message": str(exc), "details": exc.details}
        raise
    except Exception:
        error = {"code": "MODEL_PROVIDER_FAILED", "message": "executor failed"}
        raise E2EError("MODEL_PROVIDER_FAILED", "executor failed") from None
    finally:
        _model_step.reset(usage_scope)
        session._trace_model_call(row, executor, payload, answer, error, model_started, started_at, wire or {})


def invoke_executor(
    session: Any,
    executor: Any,
    request: dict[str, Any],
    *,
    kind: str,
    row: Any,
    deadline: Deadline,
    budget: int,
    history: list[dict[str, Any]] | None,
    explore: bool,
    native: bool,
    wire_budget: bool,
) -> dict[str, Any]:
    """Call ``executor.complete`` with overflow compaction, one invalid-JSON repair, and model tracing."""
    payload = _redact_request_payload(session, request)
    overflow_retried = False
    for attempt in range(3):
        if attempt:
            if row.model_calls >= budget:
                raise E2EError("STEP_BUDGET_EXHAUSTED", "model-call budget exhausted")
            row.model_calls += 1
        try:
            answer = _run_executor_attempt(
                session, executor, payload, kind=kind, row=row, deadline=deadline,
                history=history, native=native, wire_budget=wire_budget,
            )
        except E2EError as exc:
            if exc.code == "CONTEXT_OVERFLOW":
                recovered, request = _try_recover_overflow(
                    session, request, explore=explore, overflow_retried=overflow_retried, attempt=attempt,
                )
                if recovered:
                    overflow_retried = True
                    payload = _redact_request_payload(session, request)
                    continue
            if exc.code == "MODEL_OUTPUT_INVALID" and attempt < 1 and row.model_calls < budget:
                payload = _redact_request_payload(session, dict(request, repair=repair_note(exc, session._ledger.redact_cut)))
                continue
            raise
        if isinstance(answer, dict) and len(canonical(answer).encode()) <= 1048576:
            return session._ledger.redact(answer)
        if attempt == 2:
            break
        payload = _redact_request_payload(session, dict(request, repair="Return one JSON object under 1 MiB."))
    raise E2EError("MODEL_OUTPUT_INVALID", "executor must return a bounded JSON object")


def _resolve_ask_observation(
    agent: Any,
    *,
    vision: Any,
    observation: dict[str, Any] | None,
    after_action: dict[str, Any] | None,
    after_op: str | None,
    focus_key: bool,
    deadline: Deadline,
) -> dict[str, Any]:
    if vision == "only":
        return {
            "id": uuid4().hex, "nodes": [], "tree": "", "frames": [],
            "tree_unavailable": True, "pixel_only": True,
        }
    if observation is not None:
        return observation
    if after_action:
        return agent._observe_after_action(
            deadline, after_action, fallback=bool(vision), op=after_op, focus_key=focus_key,
        )
    return agent._s._observe(deadline, fallback=bool(vision))


def ask_model(
    agent: Any,
    kind: str,
    instruction: str,
    params: dict[str, Any],
    row: Any,
    deadline: Deadline,
    budget: int,
    *,
    history: list[dict[str, Any]] | None = None,
    schema: Any = None,
    repair: str | None = None,
    vision: Any = None,
    single_action: bool = False,
    capture_requested: bool = False,
    explore: bool = False,
    after_action: dict[str, Any] | None = None,
    after_op: str | None = None,
    after_key: str | None = None,
    observation: dict[str, Any] | None = None,
    image: Any = None,
    wind_down: str | None = None,
    force_conclude: bool = False,
) -> dict[str, Any]:
    """Prepare observation, screenshot, and input budget, then invoke the configured executor."""
    s = agent._s
    vision = s._vision if vision is None else vision
    executor = decision_model(s, judgment=kind != "act" and not explore)
    if executor is None and explore:
        executor = decision_model(s, judgment=True)
    if executor is None:
        raise E2EError("MODEL_UNAVAILABLE", "configure an executor or judge")
    if row.model_calls >= budget:
        raise E2EError("STEP_BUDGET_EXHAUSTED", "model-call budget exhausted")
    if vision == "only" and (kind == "act" or explore):
        raise E2EError("INVALID_ARGUMENT", "vision='only' is available for judgments and extraction")
    focus_key = after_op in {"press", "press_at"} and bool(FOCUS_ONLY_KEYS.fullmatch((after_key or "").strip()))
    observation = _resolve_ask_observation(
        agent, vision=vision, observation=observation, after_action=after_action,
        after_op=after_op, focus_key=focus_key, deadline=deadline,
    )
    agent._flush_hooks(deadline)
    request, semantic_unchanged = build_model_request(
        agent, kind=kind, instruction=instruction, params=params, observation=observation, vision=vision,
        history=history, schema=schema, repair=repair, single_action=single_action, explore=explore,
        after_action=after_action, after_op=after_op, focus_key=focus_key,
        wind_down=wind_down, force_conclude=force_conclude,
    )
    agent._last_observation = request["observation"]
    note_shown_texts(agent, request["observation"])
    agent._last_visual = None
    attach_request_screenshot(
        agent, request, observation, vision=vision, history=history, capture_requested=capture_requested,
        image=image, semantic_unchanged=semantic_unchanged, deadline=deadline,
    )
    native = getattr(s.engine.observe, "__func__", None) is BrowserEngine.observe
    wire_budget = native and getattr(executor.complete, "__func__", None) is ChatCompletionsExecutor.complete
    if s.config.max_input_tokens is not None and not wire_budget:
        request = fit_request(request, s.config.max_input_tokens)
    row.model_calls += 1
    return invoke_executor(
        s, executor, request, kind=kind, row=row, deadline=deadline, budget=budget,
        history=history, explore=explore, native=native, wire_budget=wire_budget,
    )

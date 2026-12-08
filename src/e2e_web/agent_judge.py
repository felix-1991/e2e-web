"""Judgment primitives (`assert_`, exploring assertions, `wait_for`, and `extract`) for Agent."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import time
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from ._utils import canonical, collect_param_refs, digest, positive, truncate_utf8
from .agent_support import (
    MAX_ACTION_FAILURES,
    RECOVERABLE_ACTION_CODES,
    LoopGuard,
    _CLOCK,
    mask_clock,
    schema_shape,
    validate_instruction,
)
from .browser import BrowserEngine
from .errors import AssertionFailed, E2EError, StepTimeout
from .step_executor import StepExecutor, execute_step_callback, executor_step, is_step_executor
from .types import VisionMode


def judge_once(agent: Any, instruction: str, params: dict, row: Any, deadline: Any, budget: int, vision: Any, *, observation=None, image=None):
    effective_vision = agent._s._vision if vision is None else vision
    for repair in (None, "Return a JSON object with a boolean passed and a string reason."):
        result = agent._ask(
            "assert", instruction, params, row, deadline, budget,
            repair=repair, vision=vision, observation=observation, image=image,
        )
        verdict = result.get("verdict")
        reason = result.get("reason", result.get("explanation", ""))
        if verdict in {"holds", "fails", "inconclusive"} and isinstance(reason, str):
            result = {
                "passed": verdict == "holds",
                "reason": reason,
                **({"inconclusive": True} if verdict == "inconclusive" else {}),
            }
        if type(result.get("passed")) is bool and isinstance(result.get("reason", ""), str):
            row.explanation = result.get("reason", "")[:1000]
            if result.get("inconclusive") is True and not result["passed"]:
                hint = (
                    " (enable vision=True to inspect visual state)"
                    if not effective_vision and agent._s._vision_allowed()
                    else ""
                )
                result["inconclusive_hint"] = hint
            return result
    raise E2EError("MODEL_OUTPUT_INVALID", "judgment failed validation after one repair")


def save_assert_screenshot(agent: Any, row: Any, deadline: Any, *, data: bytes | None = None) -> None:
    s = agent._s
    if data is None:
        if not s._vision_allowed():
            raise E2EError("POLICY_DENIED", "assertion evidence requires an engine with masking")
        data = s._read_browser(deadline, lambda left: s.engine.screenshot(timeout=left))
    directory = s.artifacts_dir or Path(tempfile.mkdtemp(prefix="e2e-web-evidence-"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"assert-{row.index:03d}.png"
    path.write_bytes(data)
    row.screenshot = str(path.resolve())


def run_executor_assert(
    agent: Any,
    executor: StepExecutor,
    *,
    instruction: str,
    params: dict[str, Any] | None,
    timeout: float | None,
    max_actions: int | None,
    max_model_calls: int | None,
    vision: VisionMode | None,
    screenshot: bool = False,
) -> None:
    """Run an assertion through a whole-step executor and confirm pending recordings."""
    session = agent._s
    if vision and not getattr(executor, "vision", False):
        raise E2EError("UNSUPPORTED_CAPABILITY", f"executor {executor.name!r} does not declare vision=True")
    projected_params, _slots = agent._params(params)
    allowed_secrets: set[str] = set()
    step_timeout = session.config.judgment_timeout if timeout is None else timeout
    actions_limit = agent._limit(
        max_actions if max_actions is not None else min(10, session.config.max_actions),
        session.config.max_actions,
        "max_actions",
    )
    model_limit = agent._limit(
        max_model_calls if max_model_calls is not None else min(6, session.config.max_model_calls),
        session.config.max_model_calls,
        "max_model_calls",
    )

    with session._step("assert", instruction, step_timeout) as (row, deadline):
        step = executor_step(session, row, projected_params, allowed_secrets, kind="assert", vision=vision)
        try:
            execute_step_callback(
                agent, executor, step=step, row=row, deadline=deadline,
                max_actions=actions_limit, max_model_calls=model_limit, allowed_secrets=allowed_secrets,
            )
        except AssertionFailed as failure:
            if screenshot:
                try:
                    save_assert_screenshot(agent, row, deadline)
                    failure.screenshot = row.screenshot
                except Exception as evidence_error:
                    failure.add_note(session._ledger.redact_cut(str(evidence_error)))
            raise
        except E2EError as exc:
            if exc.code in {"STEP_TIMEOUT", "STEP_BUDGET_EXHAUSTED", "STEP_NO_CONCLUSION"}:
                raise AssertionFailed("ASSERTION_INCONCLUSIVE", str(exc)) from None
            raise
        if screenshot:
            save_assert_screenshot(agent, row, deadline)
        session._confirm()


def run_assert(
    agent: Any,
    instruction: str,
    params: dict | None = None,
    *,
    timeout: float | None = None,
    vision: VisionMode | None = None,
    explore: bool = False,
    max_actions: int | None = None,
    max_model_calls: int | None = None,
    screenshot: bool = False,
) -> None:
    s = agent._s
    instruction = validate_instruction(instruction, "assert_")
    if type(explore) is not bool or (not explore and (max_actions is not None or max_model_calls is not None)):
        raise E2EError("INVALID_ARGUMENT", "assertion action and model budgets require explore=True")
    if type(screenshot) is not bool:
        raise E2EError("INVALID_ARGUMENT", "screenshot must be a bool")
    step_executor = s.judge if is_step_executor(s.judge) else s.executor
    if is_step_executor(step_executor):
        run_executor_assert(
            agent, step_executor, instruction=instruction, params=params,
            timeout=timeout, max_actions=max_actions, max_model_calls=max_model_calls, vision=vision,
            screenshot=screenshot,
        )
        return
    projected, _ = agent._params(params)
    step_timeout = timeout if timeout is not None else s.config.judgment_timeout
    with s._step("assert", instruction, step_timeout) as (row, deadline), agent._hooks():
        if explore:
            actions_limit = agent._limit(
                max_actions if max_actions is not None else min(10, s.config.max_actions),
                s.config.max_actions, "max_actions",
            )
            model_limit = agent._limit(
                max_model_calls if max_model_calls is not None else min(6, s.config.max_model_calls),
                s.config.max_model_calls, "max_model_calls",
            )
            result = agent._assert_exploring(instruction, projected, row, deadline, actions_limit, model_limit, vision)
            row.explanation = result.get("reason", "")[:1000]
        else:
            result = agent._judge(instruction, projected, row, deadline, min(2, s.config.max_model_calls), vision)
        if screenshot:
            save_assert_screenshot(agent, row, deadline, data=agent._last_capture)
        if not result["passed"]:
            if result.get("inconclusive") is True:
                raise AssertionFailed(
                    "ASSERTION_INCONCLUSIVE",
                    str(result.get("reason", instruction)) + result.get("inconclusive_hint", ""),
                    screenshot=row.screenshot,
                )
            raise AssertionFailed("ASSERTION_FAILED", str(result.get("reason", instruction)), screenshot=row.screenshot)
        s._confirm()


def assert_exploring(agent: Any, instruction: str, params: dict, row: Any, deadline: Any, actions_limit: int, model_limit: int, vision: Any):
    history: list[dict[str, Any]] = []
    after_action, after_op = None, None
    loop = LoopGuard()
    failures, invalid = 0, 0
    finishing = capture_requested = False
    vision = agent._s._vision if vision is None else vision
    try:
        while row.model_calls < model_limit:
            force = finishing or row.actions >= actions_limit or model_limit - row.model_calls <= 1
            answer = agent._ask(
                "assert", instruction, params, row, deadline, model_limit,
                history=history, vision=vision, explore=True, after_action=after_action, after_op=after_op,
                capture_requested=capture_requested, force_conclude=force,
                wind_down="Return a verdict or explain what evidence is missing." if force else None,
            )
            after_action, after_op = None, None
            if (
                type(answer.get("passed")) is bool
                and set(answer) <= {"passed", "reason", "inconclusive"}
                and isinstance(answer.get("reason", ""), str)
            ):
                return answer
            if set(answer) <= {"blocked", "error_code"} and isinstance(answer.get("blocked"), str):
                raise AssertionFailed("ASSERTION_INCONCLUSIVE", answer["blocked"])
            action, invalid = agent._parse_explore_action(answer, force, invalid, row, model_limit, history)
            if action is None:
                continue
            if action["op"] == "screenshot":
                if vision != "on_demand" or not agent._s._vision_allowed():
                    raise E2EError("POLICY_DENIED", "exploration screenshots require on-demand vision")
                capture_requested = True
                history.append({"notice": "Viewport screenshot attached to the next observation."})
                continue
            finishing, skip = agent._check_explore_loop(loop, action, history)
            if skip:
                continue
            after_action, after_op, failures = agent._run_explore_action(
                action, row, deadline, actions_limit, failures, history
            )
    except StepTimeout as exc:
        raise AssertionFailed("ASSERTION_INCONCLUSIVE", f"exploring assertion timed out: {exc}") from None
    except E2EError as exc:
        if exc.code == "STEP_BUDGET_EXHAUSTED":
            raise AssertionFailed("ASSERTION_INCONCLUSIVE", "assertion model-call budget exhausted") from None
        raise
    raise AssertionFailed("ASSERTION_INCONCLUSIVE", "assertion model-call budget exhausted")


def parse_explore_action(agent: Any, answer: dict, force: bool, invalid: int, row: Any, model_limit: int, history: list):
    try:
        if force or set(answer) != {"action"}:
            raise E2EError("MODEL_OUTPUT_INVALID", "exploring assertion requires a permitted action or a verdict")
        return agent._validate_model_action(answer["action"]), 0
    except E2EError as exc:
        invalid += 1
        if invalid >= 2 or row.model_calls >= model_limit:
            raise AssertionFailed("ASSERTION_INCONCLUSIVE", str(exc)) from None
        history.append({"notice": str(exc), "dispatched": False})
        return None, invalid


def check_explore_loop(agent: Any, loop: LoopGuard, action: dict, history: list) -> tuple[bool, bool]:
    screen = digest(agent._observation_shape(agent._last_observation, scroll=True))
    try:
        warning = loop.check(action["op"], digest(action), screen)
    except E2EError as exc:
        if exc.code == "STEP_NO_CONCLUSION":
            history.append({"notice": str(exc), "dispatched": False})
            return True, True
        raise
    if warning:
        history.append({"notice": warning})
    if action["op"] == "observe":
        history.append({"action": action})
        return False, True
    return False, False


def run_explore_action(agent: Any, action: dict, row: Any, deadline: Any, actions_limit: int, failures: int, history: list):
    tool = agent._s.tools.get(action.get("name")) if action["op"] == "tool" else None
    if action["op"] not in {"scroll", "scroll_to", "scroll_find"} and (tool is None or tool.mutates):
        raise E2EError("POLICY_DENIED", "exploring assertions only allow scrolling and read-only project tools")
    if tool is None and row.actions >= actions_limit:
        raise AssertionFailed("ASSERTION_INCONCLUSIVE", "assertion scroll budget exhausted")
    try:
        result, _ = agent._dispatch(action, row, deadline, "model", set())
    except E2EError as exc:
        if exc.code in RECOVERABLE_ACTION_CODES and not getattr(exc, "_from_hook", False):
            failures += 1
            msg = agent._s._ledger.redact(str(exc))[:512]
            if failures >= MAX_ACTION_FAILURES:
                raise AssertionFailed("ASSERTION_INCONCLUSIVE", msg) from None
            history.append({"action": action, "dispatched": False, "error": {"code": exc.code, "message": msg}})
            return None, None, failures
        raise
    visible = [
        {"role": node["role"], "name": node["name"][:100], "value": node.get("value", "")[:64]}
        for node in agent._last_observation.get("nodes", [])
        if node.get("in_viewport")
    ]
    history.append({"action": action, "result": result, "visible_nodes": visible[:20]})
    if tool is None:
        return agent._last_observation, action["op"], 0
    return None, None, 0


def browser_wait_shape(agent: Any, revision: int, view: dict, image: Any, vision: Any) -> str:
    if vision == "only" and image:
        return digest((revision, hashlib.sha256(image[0]).hexdigest()))
    nodes = view.get("nodes", [])
    positions = {node["id"]: index for index, node in enumerate(nodes)}
    return digest(
        (
            revision,
            agent._observation_shape(view),
            view.get("truncated"),
            view.get("tree_unavailable"),
            [
                (
                    positions.get(node.get("parent_id")),
                    [positions.get(target) for target in node.get("controls", [])],
                    {
                        key: mask_clock(value)
                        for key, value in node.items()
                        if key not in {"id", "parent_id", "bounds", "controls"}
                    },
                )
                for node in nodes
            ],
            hashlib.sha256(image[0]).hexdigest()
            if image and (vision == "only" or not _CLOCK.search(view.get("tree") or ""))
            else None,
        )
    )


def wait_for_browser(agent: Any, instruction: str, params: dict, row: Any, deadline: Any, interval: float, budget: int, vision: Any) -> None:
    judged_shape = previous_shape = None
    changed_at = observed_at = judged_at = None
    judge_on_change = False
    last_reason = ""
    try:
        while True:
            s = agent._s
            sampled_at = time.monotonic()
            view = {} if vision == "only" else s._observe(deadline, fallback=bool(vision))
            revision = s._connection_revision
            need_image = vision is True or vision == "only" or (vision == "on_demand" and view.get("tree_unavailable"))
            image = agent._capture_model_image(deadline) if need_image else None
            if s._connection_revision != revision:
                continue
            shape = agent._browser_wait_shape(revision, view, image, vision)
            s._event("poll", sampled_at, changed=shape != previous_shape)
            now = time.monotonic()
            if previous_shape is not None and shape != previous_shape:
                judge_on_change = changed_at is None or observed_at - changed_at >= interval
                changed_at = now
            previous_shape, observed_at = shape, now
            should_judge = (
                judged_at is None
                or view.get("dialogs")
                or view.get("downloads")
                or (shape != judged_shape and (judge_on_change or now - judged_at >= interval))
            )
            if should_judge:
                result = agent._judge(
                    instruction, params, row, deadline, budget, vision, observation=view, image=image
                )
                if result["passed"]:
                    return
                reason = str(result.get("reason", "") or "") + str(result.get("inconclusive_hint", "") or "")
                last_reason = reason or last_reason
                judged_shape, judged_at = shape, time.monotonic()
                judge_on_change = False
                if row.model_calls >= budget:
                    suffix = f"; last judgment: {last_reason}" if last_reason else ""
                    raise E2EError(
                        "STEP_BUDGET_EXHAUSTED",
                        f"model-call budget exhausted while waiting for page evidence{suffix}",
                    )
            time.sleep(min(0.1, interval, deadline.remaining()))
    except StepTimeout as exc:
        if last_reason:
            raise StepTimeout("STEP_TIMEOUT", f"{exc}; last judgment: {last_reason}") from None
        raise


def run_wait_for(
    agent: Any,
    instruction: str,
    params: dict | None = None,
    *,
    timeout: float | None = None,
    interval: float = 1,
    max_model_calls: int | None = None,
    vision: VisionMode | None = None,
) -> None:
    s = agent._s
    instruction = validate_instruction(instruction, "wait_for")
    projected, _ = agent._params(params)
    positive(interval, "interval")
    budget = agent._limit(max_model_calls, s.config.max_model_calls, "max_model_calls")
    step_timeout = timeout if timeout is not None else s.config.judgment_timeout
    with s._step("wait_for", instruction, step_timeout) as (row, deadline):
        if isinstance(s.engine, BrowserEngine):
            agent._wait_for_browser(
                instruction, projected, row, deadline, interval, budget, s._vision if vision is None else vision
            )
            s._confirm()
            return
        last_reason = ""
        try:
            while True:
                result = agent._judge(instruction, projected, row, deadline, budget, vision)
                if result["passed"]:
                    s._confirm()
                    return
                reason = str(result.get("reason", "") or "") + str(result.get("inconclusive_hint", "") or "")
                last_reason = reason or last_reason
                time.sleep(min(interval, deadline.remaining()))
        except StepTimeout as exc:
            if last_reason:
                raise StepTimeout("STEP_TIMEOUT", f"{exc}; last judgment: {last_reason}") from None
            raise
        except E2EError as exc:
            if exc.code == "STEP_BUDGET_EXHAUSTED" and last_reason:
                raise E2EError("STEP_BUDGET_EXHAUSTED", f"{exc}; last judgment: {last_reason}") from None
            raise


def run_extract(
    agent: Any,
    instruction: str,
    *,
    schema: Any = None,
    timeout: float | None = None,
    vision: VisionMode | None = None,
) -> Any:
    s = agent._s
    instruction = validate_instruction(instruction, "extract")
    if schema is None:
        schema = {"type": "string"}
    model_type = schema if hasattr(schema, "model_json_schema") and hasattr(schema, "model_validate") else None
    document = schema.model_json_schema() if model_type else schema
    Draft202012Validator.check_schema(document)
    validator = Draft202012Validator(document)
    required_fields = document.get("required") if isinstance(document, dict) else None
    step_timeout = timeout if timeout is not None else s.config.judgment_timeout
    with s._step("extract", instruction, step_timeout) as (row, deadline):
        repair = None
        for attempt in range(2):
            result = agent._ask(
                "extract", instruction, {}, row, deadline, min(2, s.config.max_model_calls),
                schema=schema_shape(document), repair=repair, vision=vision,
            )
            extra_keys = set(result) - {"found", "value", "missing"}
            if extra_keys:
                issue = f"unexpected envelope keys: {', '.join(sorted(extra_keys))}"
                rejected = truncate_utf8(canonical(result), 600)
            elif "found" in result and type(result["found"]) is not bool:
                issue = "'found' must be a boolean"
                rejected = truncate_utf8(canonical(result), 600)
            elif result.get("found") is False:
                missing = truncate_utf8(str(result.get("missing") or "requested data is not visible on the page"), 8192)
                effective_vision = s._vision if vision is None else vision
                hint = (
                    " (enable vision=True to inspect visual state)"
                    if not effective_vision and s._vision_allowed()
                    else ""
                )
                raise AssertionFailed("ASSERTION_INCONCLUSIVE", missing + hint)
            elif "value" not in result:
                issue = "response must contain a 'value' field"
                rejected = truncate_utf8(canonical(result), 600)
            else:
                try:
                    validator.validate(result["value"])
                    return model_type.model_validate(result["value"]) if model_type else result["value"]
                except (ValidationError, ValueError) as exc:
                    issue = getattr(exc, "message", str(exc))[:300]
                    if isinstance(exc, ValidationError) and isinstance(exc.schema, dict) and exc.schema.get("required"):
                        required_fields = exc.schema["required"]
                    rejected = truncate_utf8(canonical(result["value"]), 600)
            if attempt == 1:
                break
            req_note = f" Required fields: {required_fields}." if required_fields else ""
            repair = (
                f"Previous extraction failed schema validation ({issue}). Rejected value: {rejected}."
                f'{req_note} Return {{"value": ...}} matching schema, or {{"found":false,"missing":"..."}} if absent.'
            )
        raise E2EError("MODEL_OUTPUT_INVALID", "extraction failed schema validation after one repair")

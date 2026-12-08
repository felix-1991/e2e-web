"""Action dispatch, stale-ref relocation, replay execution, and tool/secret helpers for Agent."""

from __future__ import annotations

import time
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from ._utils import bound_output, canonical
from .actions import TAB_OPS, TARGET_OPS, VISUAL_OPS, press_sequence
from .agent_replay_dispatch import (
    dispatch_replay,
    fold_scroll,
    relocate_with_backoff,
    replay_drag_pair,
    replay_targeted_action,
    replay_visual_anchors,
)
from .agent_support import (
    MAX_TOOL_OUTPUT_BYTES,
    MAX_TOOL_OUTPUT_LINES,
    TRANSIENT_SESSION_ERRORS,
)
from .browser import BrowserEngine
from .errors import E2EError, ReplayStale, StepTimeout
from .tools import ToolContext, invoke_tool_handler


def dispatch_with_cdp_guard(
    agent: Any,
    action: dict,
    row: Any,
    deadline: Any,
    source: str,
    allowed_secrets: set,
    *,
    mask_value: bool = False,
    resolved=None,
    resolved_destination=None,
    check_page=None,
    record_relative: bool = False,
):
    s = agent._s
    began_at = time.monotonic()
    if s._recover_browser(deadline):
        raise E2EError("NODE_STALE", "browser reconnected; observe again before dispatching", details="cdp-recovered")
    started = False

    def mark_dispatch() -> None:
        nonlocal started
        if s._browser_disconnected():
            raise E2EError("NODE_STALE", "browser disconnected before dispatch")
        started = True

    try:
        return agent._dispatch_action(
            action, row, deadline, source, allowed_secrets, mask_value=mask_value,
            resolved=resolved, resolved_destination=resolved_destination, check_page=check_page,
            record_relative=record_relative, mark_dispatch=mark_dispatch,
        )
    except Exception:
        if not s._browser_disconnected():
            raise
        try:
            s._recover_browser(deadline)
        except E2EError as recovery:
            if started:
                raise type(recovery)(
                    recovery.code,
                    "CDP disconnected during dispatch and recovery failed; the action may have committed. Verify the outcome.",
                ) from None
            raise
        if started:
            raise E2EError("ACTION_MAY_HAVE_COMMITTED", "CDP disconnected during dispatch; verify the outcome") from None
        raise E2EError(
            "NODE_STALE", "browser reconnected; observe again before dispatching", details="cdp-recovered"
        ) from None
    finally:
        s._event("engine", began_at, op=action["op"], source=source, dispatched=started)


def relocate_after_stale(agent: Any, exc: E2EError, action: dict, *, source: str, deadline: Any, inspect_input: bool, counted_box: list[bool], before_action):
    s = agent._s
    if (
        source == "replay"
        or exc.code != "NODE_STALE"
        or s._browser_disconnected()
        or not isinstance(s.engine, BrowserEngine)
        or action["op"] in {"tool", "fill_secret", "scroll_find"} | VISUAL_OPS | TAB_OPS
    ):
        raise agent._action_error(exc, deadline) from None
    descriptor = action.get("target", {})
    last_exc = exc
    for _ in range(2):
        try:
            resolved_target = s.engine.relocate_ref(
                descriptor, agent._last_observation, timeout=agent._action_budget(deadline)
            )
        except E2EError:
            raise agent._action_error(last_exc, deadline) from None
        if resolved_target is None:
            raise agent._action_error(last_exc, deadline) from None
        resolved_to = None
        try:
            if action["op"] == "drag" and action.get("to", {}).get("by") == "ref":
                try:
                    resolved_to = s.engine.relocate_ref(
                        action["to"], agent._last_observation, timeout=agent._action_budget(deadline)
                    )
                except E2EError:
                    raise agent._action_error(last_exc, deadline) from None
                if resolved_to is None:
                    raise agent._action_error(last_exc, deadline) from None
            if inspect_input:
                with s.engine._input_target(
                    descriptor, timeout=agent._action_budget(deadline), resolved=resolved_target
                ) as (target, otp):
                    if otp:
                        raise E2EError("NODE_STALE", "relocated input now expects a one-time code")
                    if not counted_box[0]:
                        before_action()
                    return s.engine._perform(action, timeout=agent._action_budget(deadline), input_target=target)
            if not counted_box[0]:
                before_action()
            return s.engine._perform(
                action, timeout=agent._action_budget(deadline),
                input_target=resolved_target, destination_target=resolved_to,
            )
        except E2EError as retry_exc:
            if retry_exc.code != "NODE_STALE" or s._browser_disconnected():
                raise agent._action_error(retry_exc, deadline) from None
            last_exc = retry_exc
        finally:
            if resolved_to is not None:
                resolved_to.handle.dispose()
            resolved_target.handle.dispose()
    raise agent._action_error(last_exc, deadline) from None


def _build_tool_context(agent: Any, deadline: Any | None, *, mutates: bool = False) -> ToolContext:
    session = agent._s

    def observe(*, tree: bool = True, pixels: bool = False) -> dict[str, Any]:
        if mutates:
            raise E2EError("POLICY_DENIED", "mutating project tools cannot call observe()")
        active_deadline = deadline if deadline is not None else session._deadline(session.config.action_timeout)
        view = dict(session._observe(active_deadline)) if tree else {"url": getattr(session.engine, "url", "")}
        if pixels and isinstance(session.engine, BrowserEngine) and session._vision_allowed():
            remaining = max(0.5, min(active_deadline.remaining(), session.config.action_timeout))
            image = session._read_browser(
                active_deadline,
                lambda left: session.engine._vision_image(timeout=min(left, remaining)),
            )
            view["pixels"] = image
        return view

    def read_style(target: dict[str, Any], properties: list[str], *, strict: bool = True) -> dict[str, str]:
        if mutates:
            raise E2EError("POLICY_DENIED", "mutating project tools cannot call read_style()")
        if not isinstance(session.engine, BrowserEngine):
            raise E2EError("POLICY_DENIED", "read_style requires a Playwright browser engine")
        active_deadline = deadline if deadline is not None else session._deadline(session.config.action_timeout)
        return session._read_browser(
            active_deadline,
            lambda left: session.engine.read_style(target, properties, timeout=left, strict=strict),
        )

    def attach_screenshot(png_bytes: bytes, label: str = "tool") -> str | None:
        if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
            raise E2EError("INVALID_ARGUMENT", "attach_screenshot requires non-empty PNG bytes")
        if session.artifacts_dir is None:
            return None
        safe_label = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in label).strip("-") or "tool"
        out_dir = session.artifacts_dir / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"step-{len(session.steps):03d}-{safe_label}.png"
        path.write_bytes(bytes(png_bytes))
        session._event("artifact", time.monotonic(), kind="screenshot", path=str(path), label=safe_label)
        return str(path)

    return ToolContext(observe=observe, read_style=read_style, attach_screenshot=attach_screenshot)


def _action_event_details(action: dict[str, Any]) -> dict[str, Any]:
    op = action.get("op")
    if op in {"click_at", "double_click_at", "right_click_at", "long_press_at", "hover_at", "press_at", "type_at"}:
        if "x" in action and "y" in action:
            return {"point": {"x": action["x"], "y": action["y"]}}
    if op == "drag_at" and isinstance(action.get("from"), dict) and isinstance(action.get("to"), dict):
        return {
            "from": {"x": action["from"]["x"], "y": action["from"]["y"]},
            "to": {"x": action["to"]["x"], "y": action["to"]["y"]},
        }
    return {}


def run_tool_action(agent: Any, action: dict, tool: Any, *, deadline: Any = None):
    s = agent._s
    if tool is None:
        raise E2EError("POLICY_DENIED", "unknown project tool")
    try:
        Draft202012Validator(tool.schema).validate(action["arguments"])
    except ValidationError:
        raise E2EError("INVALID_ARGUMENT", "tool arguments failed schema validation") from None
    context = _build_tool_context(agent, deadline, mutates=bool(getattr(tool, "mutates", False)))
    try:
        produced = invoke_tool_handler(tool, action["arguments"], context)
    except E2EError:
        raise
    except Exception as exc:
        raise E2EError("ACTION_FAILED", s._ledger.redact(str(exc))[:400] or "project tool failed") from None
    return bound_output(
        s._ledger.redact_fragments(produced),
        max_lines=MAX_TOOL_OUTPUT_LINES,
        max_bytes=MAX_TOOL_OUTPUT_BYTES,
    )


def run_fill_secret_action(agent: Any, action: dict, allowed_secrets: set, deadline: Any, check_page, resolved):
    s = agent._s
    secret_name = action["secret"]
    if secret_name not in allowed_secrets or secret_name not in s._ledger.secrets:
        raise E2EError("POLICY_DENIED", "secret was not declared in this act's params")
    fill = getattr(s.engine, "fill_secret", None)
    if not callable(fill):
        raise E2EError("POLICY_DENIED", "engine does not implement authorized secret filling")
    try:
        secret = s._ledger.secrets[secret_name]
        s._event("policy", time.monotonic(), event="secret.fill", secret=secret_name, purpose=secret.purpose)
        options = (
            {"check_page": check_page, "resolved": resolved}
            if getattr(fill, "__func__", None) is BrowserEngine.fill_secret
            else {}
        )
        return fill(action["target"], secret, timeout=agent._action_budget(deadline), **options)
    except E2EError as exc:
        raise agent._action_error(exc, deadline) from None


def _preflight_dispatch(agent: Any, action: dict, *, source: str, check_page):
    s = agent._s
    if isinstance(s.engine, BrowserEngine):
        live = source in {"model", "executor"}
        if live and s.engine.active_tab != agent._last_observation.get("active_tab", 1):
            raise E2EError("NODE_STALE", "active tab changed since the last observation")
        if (
            live
            and action["op"] in TARGET_OPS | {"scroll", "scroll_find"}
            and not agent._last_observation.get("tree_unavailable")
        ):
            observation_id = agent._last_observation["id"]
            check_page = lambda: s.engine.check_observed_page(observation_id)
            check_page()
    if action["op"] in VISUAL_OPS:
        visual = getattr(agent, "_last_visual", None)
        if not s._vision_allowed() or (source != "replay" and (not visual or visual["id"] != action["screenshot"])):
            raise E2EError(
                "POLICY_DENIED",
                "coordinate actions require vision in the current model request and secure-field masking when secrets are registered",
            )
    return check_page


def execute_engine_action(
    agent: Any,
    action: dict,
    *,
    source: str,
    deadline: Any,
    inspect_input: bool,
    before_action,
    resolved,
    resolved_destination,
    check_page,
    record_relative: bool,
):
    s = agent._s
    perform = s.engine.perform
    if source == "replay" and action["op"] in VISUAL_OPS:
        return s.engine._perform_visual(action, timeout=agent._action_budget(deadline), replay=True)
    if record_relative and action["op"] in VISUAL_OPS and getattr(perform, "__func__", None) is BrowserEngine.perform:
        return s.engine._perform(action, timeout=agent._action_budget(deadline), record_relative=True)
    if inspect_input:
        input_end = time.monotonic() + agent._action_budget(deadline)
        with s.engine._input_target(
            action.get("target"), timeout=agent._action_budget(deadline), resolved=resolved
        ) as (target, otp):
            before_action(otp)
            remaining = min(deadline.remaining(), input_end - time.monotonic())
            if remaining <= 0:
                raise StepTimeout("STEP_TIMEOUT", "input target resolution exhausted the action budget")
            return s.engine._perform(action, timeout=remaining, input_target=target)
    if resolved is not None:
        return s.engine._perform(
            action, timeout=agent._action_budget(deadline),
            input_target=resolved, destination_target=resolved_destination, check_page=check_page,
        )
    if check_page and getattr(perform, "__func__", None) is BrowserEngine.perform:
        return s.engine._perform(action, timeout=agent._action_budget(deadline), check_page=check_page)
    return perform(action, timeout=agent._action_budget(deadline))


def _emit_after_action(agent: Any, event: dict[str, Any], deadline: Any) -> None:
    scope = getattr(agent, "_hook_scope", None)
    if scope and scope[1] is not None:
        scope[2].append(event)
    elif scope is None:
        agent._call_hook(agent._s.config.on_action, event, deadline)


def _execute_dispatched_body(
    agent: Any,
    action: dict[str, Any],
    *,
    tool: Any,
    source: str,
    deadline: Any,
    allowed_secrets: set,
    inspect_input: bool,
    counted_box: list[bool],
    before_action: Any,
    resolved: Any,
    resolved_destination: Any,
    check_page: Any,
    record_relative: bool,
) -> Any:
    if action["op"] == "tool":
        return run_tool_action(agent, action, tool, deadline=deadline)
    if action["op"] == "fill_secret":
        return agent._run_fill_secret_action(action, allowed_secrets, deadline, check_page, resolved)
    if "<secret:" in canonical(action):
        raise E2EError("POLICY_DENIED", "secret handles require fill_secret")
    try:
        return agent._execute_engine_action(
            action, source=source, deadline=deadline, inspect_input=inspect_input,
            before_action=before_action, resolved=resolved, resolved_destination=resolved_destination,
            check_page=check_page, record_relative=record_relative,
        )
    except E2EError as exc:
        return agent._relocate_after_stale(
            exc, action, source=source, deadline=deadline,
            inspect_input=inspect_input, counted_box=counted_box, before_action=before_action,
        )


def dispatch_action(
    agent: Any,
    action: dict,
    row: Any,
    deadline: Any,
    source: str,
    allowed_secrets: set,
    *,
    mask_value: bool,
    resolved,
    resolved_destination,
    check_page,
    record_relative: bool,
    mark_dispatch,
):
    s = agent._s
    check_page = _preflight_dispatch(agent, action, source=source, check_page=check_page)
    tool = s.tools.get(action.get("name")) if action["op"] == "tool" else None
    counts_action = tool.mutates if tool else True
    event: dict[str, Any] = {
        "index": row.actions + 1,
        "source": source,
        "action": s._ledger.redact(action),
        **_action_event_details(action),
    }
    state = {"otp": False}
    counted_box = [False]

    def before_action(is_one_time_code: bool = False) -> None:
        state["otp"] = is_one_time_code or mask_value
        if state["otp"]:
            if source == "replay":
                raise ReplayStale("REPLAY_STALE", "recording targets a one-time-code field; reset the page before retrying")
            event["action"]["value"] = "<masked>"
        scope = getattr(agent, "_hook_scope", None)
        agent._call_hook(scope[0] if scope else s.config.on_before_action, event, deadline)
        if check_page:
            check_page()
        mark_dispatch()
        if counts_action:
            row.actions += 1
        counted_box[0] = True

    perform = s.engine.perform
    inspect_input = getattr(perform, "__func__", None) is BrowserEngine.perform and action["op"] in {"fill", "type", "press"}
    if not inspect_input:
        before_action()
    result = _execute_dispatched_body(
        agent, action, tool=tool, source=source, deadline=deadline, allowed_secrets=allowed_secrets,
        inspect_input=inspect_input, counted_box=counted_box, before_action=before_action,
        resolved=resolved, resolved_destination=resolved_destination, check_page=check_page,
        record_relative=record_relative,
    )
    deadline.remaining()
    if result is not None:
        canonical(result)
    _emit_after_action(agent, event, deadline)
    return s._ledger.redact(result), state["otp"]

"""Live execution loop and trace staging pipeline for `Agent.act` and `Agent.act_once`."""

from __future__ import annotations

from collections import Counter, deque
import time
from typing import Any

from ._utils import collect_param_refs, digest, normalize, template, templates_collide
from .actions import press_sequence
from .agent_live_trace import finalize_live_action, record_cache_arrival
from .agent_loop import (
    _check_loop_guard,
    _check_repeated_satisfied_fill,
    _compute_wind_down,
    _dispatch_live_sequence,
    _handle_screenshot_request,
    _interpret_live_answer,
    _next_model_turn,
)
from .agent_recording import stage_cache_recording
from .agent_replay import ActState, load_cached_entry, try_cached_replay
from .agent_support import validate_instruction
from .browser import BrowserEngine
from .cache import SCHEMA, complete_view
from .errors import E2EError
from .executor_act import run_executor_act
from .step_executor import is_step_executor
from .types import ActResult


def _prepare_live_loop_start(agent: Any, state: ActState) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
    initial_observation = None if state.history else state.before
    if state.replay_events:
        initial_observation = agent._s._observe(state.deadline, fallback=bool(state.vision))
        for event_name, earlier in state.replay_events.items():
            initial_observation[event_name] = earlier + initial_observation.get(event_name, [])
    state.last_action_at = time.monotonic() if state.recorded else None
    return initial_observation, list(state.prefix_arrivals), state.prefix_view["url"]


def _execute_live_action_step(
    agent: Any,
    state: ActState,
    action: dict[str, Any],
    *,
    marker: str,
    screen: str,
    last_fill: Any,
    warned_fill: bool,
    failures: int,
    failed_actions: Counter,
    queue: deque[dict[str, Any]],
    record_arrivals: list[dict[str, Any]],
    previous_record_url: str,
    constants: dict[str, Any],
) -> tuple[bool, Any, bool, int, str]:
    s = agent._s
    tool = s.tools.get(action.get("name")) if action["op"] == "tool" else None
    mutates = tool.mutates if tool else True
    sequence = press_sequence(action)
    if mutates and state.row.actions + len(sequence) > state.actions_limit:
        raise E2EError("STEP_BUDGET_EXHAUSTED", "action budget exhausted")
    fill, skip_fill, warned_fill = _check_repeated_satisfied_fill(agent, state, action, last_fill, warned_fill)
    if skip_fill:
        return False, last_fill, warned_fill, failures, previous_record_url
    previous_record_url, action_origin, action_route, recorded_url = record_cache_arrival(
        agent, state, action, tool=tool, mutates=mutates,
        record_arrivals=record_arrivals, previous_record_url=previous_record_url,
    )
    ok, result, one_time_code, failures = _dispatch_live_sequence(
        agent, state, action=action, sequence=sequence, marker=marker, screen=screen,
        failures=failures, failed_actions=failed_actions, queue=queue, constants=constants,
    )
    if not ok:
        return False, last_fill, warned_fill, failures, previous_record_url
    failed_actions.clear()
    finalize_live_action(
        agent, state, action, tool=tool, mutates=mutates, one_time_code=one_time_code,
        action_origin=action_origin, action_route=action_route, recorded_url=recorded_url,
        result=result, constants=constants,
    )
    return True, (None if one_time_code else fill), False, failures, previous_record_url


def _run_live_act_loop(agent: Any, state: ActState, *, constants: dict[str, Any]) -> list[dict[str, Any]]:
    loop = constants["loop_guard_cls"]()
    failures, failed_actions = 0, Counter()
    last_fill, warned_fill, refusals = None, False, 0
    initial_observation, record_arrivals, previous_record_url = _prepare_live_loop_start(agent, state)
    capture_requested = screenshot_corrected = force_finish = False
    queue: deque[dict[str, Any]] = deque()
    batch_observation, forced_turns = None, 0

    while True:
        wind_down, force_conclude = _compute_wind_down(state, queue=queue, force_finish=force_finish)
        answer, retry_view = _next_model_turn(
            agent, state, queue=queue, batch_observation=batch_observation,
            initial_observation=initial_observation, capture_requested=capture_requested,
            wind_down=wind_down, force_conclude=force_conclude,
        )
        if answer is None:
            initial_observation = retry_view
            continue
        initial_observation = state.after_action = None
        forced_turns += int(force_conclude)
        status, action, new_batch_obs, refusals = _interpret_live_answer(
            agent, state, answer, queue=queue, force_conclude=force_conclude,
            forced_turns=forced_turns, screenshot_corrected=screenshot_corrected,
            refusals=refusals, constants=constants,
        )
        if new_batch_obs is not None:
            batch_observation = new_batch_obs
        if status == "done":
            break
        if status == "continue":
            continue
        assert action is not None
        marker, screen, hit_finish, skip_turn = _check_loop_guard(
            agent, state, loop, action, queue=queue, constants=constants,
        )
        force_finish |= hit_finish
        if skip_turn:
            continue
        if action["op"] == "observe":
            state.history.append({"action": action})
            continue
        if action["op"] == "screenshot":
            capture_requested, screenshot_corrected = _handle_screenshot_request(
                agent, state, screenshot_corrected=screenshot_corrected,
            )
            continue
        done_step, last_fill, warned_fill, failures, previous_record_url = _execute_live_action_step(
            agent, state, action, marker=marker, screen=screen, last_fill=last_fill,
            warned_fill=warned_fill, failures=failures, failed_actions=failed_actions,
            queue=queue, record_arrivals=record_arrivals, previous_record_url=previous_record_url,
            constants=constants,
        )
        if done_step and state.single_action:
            break
    return record_arrivals


def _init_act_state(
    agent: Any,
    *,
    instruction: str,
    resolved_params: dict[str, Any],
    slots: dict[str, str],
    allowed_secrets: set[str],
    param_strings: set[str],
    single_action: bool,
    vision: Any,
    actions_limit: int,
    model_limit: int,
    step_timeout: float,
    signature: str,
    row: Any,
    deadline: Any,
    cache_enabled: bool,
    executor_version: str | None = None,
) -> ActState:
    s = agent._s
    occurrence = s._occurrences[signature]
    s._occurrences[signature] += 1
    provenance = {
        "project": s._identity["project"],
        "test": s._identity["test"],
        "signature": signature,
        "occurrence": occurrence,
        "agent": s.config.name,
    }
    redacted_provenance = s._ledger.redact(provenance)
    identity = dict(s._identity, context=digest(s._ledger.redact(s.config.context)))
    if executor_version is not None:
        identity["executor_version"] = digest(s._ledger.redact(executor_version))
    key = digest({"schema": SCHEMA, **identity, **provenance})
    key_context = {k: digest(v) for k, v in identity.items() if k not in {"project", "test", "agent"}}
    row.cache.update(mode="miss" if cache_enabled else "off", key=key)

    agent._shown_texts = set()
    agent._pixels_shown = False
    agent._last_screenshot_digest = None
    before = s._observe(deadline, fallback=bool(vision))
    browser = s.engine if isinstance(s.engine, BrowserEngine) else None
    start_position = browser._replay_position() if browser and cache_enabled else None
    start_frames = browser._replay_frame_positions() if start_position else None
    collision = templates_collide(resolved_params, slots)
    replayable_tab = not collision and not before.get("tree_unavailable") and (browser is not None or before.get("active_tab", 1) == 1)
    tab_states = [browser._tabs.fingerprint()] if browser and cache_enabled else []
    track_tabs = before.get("tab_count", 1) > 1 or before.get("active_tab", 1) != 1
    start_origin = s._current_origin(deadline) if cache_enabled and replayable_tab else None
    complete_start = complete_view(before)
    return ActState(
        instruction=instruction, params=resolved_params, slots=slots, allowed_secrets=allowed_secrets,
        param_strings=param_strings, single_action=single_action, vision=vision,
        actions_limit=actions_limit, model_limit=model_limit, step_timeout=step_timeout,
        key=key, provenance=provenance, redacted_provenance=redacted_provenance, key_context=key_context,
        row=row, deadline=deadline, before=before, browser=browser, start_position=start_position,
        start_frames=start_frames, replayable_tab=replayable_tab, complete_start=complete_start,
        start_origin=start_origin, tab_states=tab_states, track_tabs=track_tabs,
        cacheable=(cache_enabled and s._mode == "read-write" and replayable_tab and complete_start), prefix_view=before,
    )


def _should_evict_on_failure(state: ActState, exc: BaseException, constants: dict[str, Any]) -> bool:
    evict_on_fail = not state.keep_recording or state.consumed_replay
    return (
        evict_on_fail
        and state.complete_start
        and state.replayable_tab
        and not getattr(exc, "_from_hook", False)
        and not isinstance(exc, (KeyboardInterrupt, SystemExit))
        and getattr(exc, "code", "")
        not in (constants["transient_session_errors"] | {"STEP_BUDGET_EXHAUSTED", "ACTION_MAY_HAVE_COMMITTED"})
    )


def _flush_pending_act_hooks(agent: Any, state: ActState, *, single_action: bool, vision: Any) -> None:
    if not agent._hook_scope[2]:
        return
    if single_action and not state.cacheable:
        if state.after_action:
            agent._observe_after_action(state.deadline, state.after_action, fallback=bool(vision), op=state.last_op)
        else:
            agent._s._observe(state.deadline)
    agent._flush_hooks(state.deadline)


def _act_cache_namespace(cache_key: str | None, cache: bool | None) -> dict[str, str | bool]:
    if cache is not None and cache is not False:
        raise E2EError("INVALID_ARGUMENT", "act cache must be False when supplied")
    if cache_key is None:
        return {"cache": False} if cache is False else {}
    if not isinstance(cache_key, str) or not cache_key.strip() or cache is False:
        raise E2EError("INVALID_ARGUMENT", "cache_key requires a non-empty string and cannot be combined with cache=False")
    return {"cache_key": digest(cache_key.strip())}


def _prepare_act_signature(
    session: Any,
    instruction: str,
    resolved_params: dict[str, Any],
    slots: dict[str, str],
    *,
    single_action: bool,
    cache_key: str | None,
    cache: bool | None,
) -> tuple[str, Any, bool, str | None]:
    step_input: dict[str, Any] = {
        "instruction": normalize(session._ledger.redact(instruction)),
        "params": template(resolved_params, slots),
        **_act_cache_namespace(cache_key, cache),
    }
    if single_action:
        step_input["single_action"] = True
    executor = session.executor if is_step_executor(session.executor) else None
    cache_enabled = session._mode != "off" and cache is not False
    executor_version = None
    if executor is not None:
        cache_mode = getattr(executor, "cache", "inherit")
        executor_version = getattr(executor, "version", "")
        if cache_mode not in ("inherit", "off") or not isinstance(executor_version, str):
            raise E2EError("INVALID_ARGUMENT", "executor requires a string version and cache='inherit' or 'off'")
        cache_enabled = cache_enabled and cache_mode == "inherit"
        step_input["executor"] = session._ledger.redact(executor.name)
    return digest(step_input), executor, cache_enabled, executor_version


def run_act(
    agent: Any,
    instruction: str,
    params: dict[str, Any] | None,
    *,
    timeout: float | None,
    max_actions: int | None,
    max_model_calls: int | None,
    vision: Any,
    single_action: bool,
    cache_key: str | None,
    cache: bool | None,
    on_before_action: Any,
    on_action: Any,
    constants: dict[str, Any],
) -> ActResult:
    """Orchestrate cache replay, live model decision loop, and trace recording for one act step."""
    s = agent._s
    vision = s._vision if vision is None else vision
    if type(vision) is not bool and vision != "on_demand":
        raise E2EError("INVALID_ARGUMENT", "act vision must be a boolean or on_demand")
    api = "act_once" if single_action else "act"
    instruction = validate_instruction(instruction, api)
    actions_limit = agent._limit(max_actions, s.config.max_actions, "max_actions")
    model_limit = agent._limit(max_model_calls, s.config.max_model_calls, "max_model_calls")
    if any(hook is not None and not callable(hook) for hook in (on_before_action, on_action)):
        raise E2EError("INVALID_ARGUMENT", "action hooks must be callable")
    resolved_params, slots = agent._params(params)
    allowed_secrets: set[str] = set()
    param_strings: set[str] = set()
    collect_param_refs(params, allowed_secrets, param_strings)
    signature, executor, cache_enabled, executor_version = _prepare_act_signature(
        s, instruction, resolved_params, slots, single_action=single_action, cache_key=cache_key, cache=cache,
    )
    step_timeout = timeout if timeout is not None else s.config.timeout
    with s._step(api, instruction, step_timeout) as (row, deadline), agent._hooks(on_before_action, on_action):
        state = _init_act_state(
            agent, instruction=instruction, resolved_params=resolved_params, slots=slots,
            allowed_secrets=allowed_secrets, param_strings=param_strings, single_action=single_action,
            vision=vision, actions_limit=actions_limit, model_limit=model_limit,
            step_timeout=step_timeout, signature=signature, row=row, deadline=deadline,
            cache_enabled=cache_enabled, executor_version=executor_version,
        )
        try:
            entry = load_cached_entry(agent, state) if cache_enabled else None
            if entry is not None:
                replayed = try_cached_replay(agent, state, entry)
                if replayed is not None:
                    return replayed
            record_arrivals = (
                _run_live_act_loop(agent, state, constants=constants)
                if executor is None
                else run_executor_act(agent, executor, state, constants=constants)
            )
            row.explanation = state.summary
            if cache_enabled or (executor is None and cache is not False):
                stage_cache_recording(agent, state, record_arrivals, skip_keys=constants["action_template_skip_keys"])
            _flush_pending_act_hooks(agent, state, single_action=single_action, vision=vision)
            return ActResult(state.summary, row.actions, row.model_calls, row.cache)
        except BaseException as exc:
            if cache_enabled and _should_evict_on_failure(state, exc, constants):
                s._evict(state.key)
            raise

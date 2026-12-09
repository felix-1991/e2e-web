"""Natural-language Agent operations bound to a WebSession."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeVar, overload

from pydantic import TypeAdapter

from ._utils import Deadline
from .agent_act import run_act
from .agent_dispatch import (
    dispatch_action,
    dispatch_replay,
    dispatch_with_cdp_guard,
    execute_engine_action,
    fold_scroll,
    relocate_after_stale,
    relocate_with_backoff,
    replay_drag_pair,
    replay_targeted_action,
    replay_visual_anchors,
    run_fill_secret_action,
    run_tool_action,
)
from .agent_judge import (
    assert_exploring,
    browser_wait_shape,
    check_explore_loop,
    judge_once,
    parse_explore_action,
    run_assert,
    run_explore_action,
    run_extract,
    run_wait_for,
    wait_for_browser,
)
from .agent_observe import AgentObserveMixin, _has_secret
from .agent_requests import (
    ask_model,
    bound_history,
    build_model_request,
    build_prior_steps,
    capture_model_image,
    derived_reason,
    invoke_executor,
    note_shown_texts,
    replay_inputs,
    target_purpose,
    verbatim_actions,
)
from .agent_support import (
    ACTION_TEMPLATE_SKIP_KEYS,
    BLOCKABLE_CODES,
    MAX_ACTION_FAILURES,
    MAX_SAME_ACTION_FAILURES,
    RECOVERABLE_ACTION_CODES,
    SETTLE_SECONDS,
    TRANSIENT_SESSION_ERRORS,
    WAITING_OPS,
    LoopGuard,
)
from .errors import E2EError, StepTimeout
from .explore import run_explore
from .explore_state import DEFAULT_EXPLORE_TIMEOUT, DEFAULT_MAX_STEPS, ExploreResult
from .types import ActResult, VisionMode

_ExtractT = TypeVar("_ExtractT")


class Agent(AgentObserveMixin):
    """Natural-language operations bound to one WebSession."""

    def __init__(self, session: Any):
        self._s = session

    def _note_shown(self, view: dict) -> None:
        note_shown_texts(self, view)

    def _target_purpose(self, action: dict) -> str:
        return target_purpose(self, action)

    def _derived_reason(self, action: dict, instruction: str, params: dict) -> str | None:
        return derived_reason(self, action, instruction, params)

    @staticmethod
    def _replay_inputs(action: dict) -> list[str]:
        return replay_inputs(action)

    def _verbatim_actions(self, actions: list[dict]) -> list[dict] | None:
        return verbatim_actions(self._s, actions)

    def _prior_steps(self) -> list[dict]:
        return build_prior_steps(self._s)

    @staticmethod
    def _bounded_history(history: list[dict]) -> list[dict]:
        return bound_history(history)

    def _capture_model_image(self, deadline):
        return capture_model_image(self._s, deadline)

    def _build_model_request(self, **kwargs):
        return build_model_request(self, **kwargs)

    def _invoke_executor(self, executor: Any, request: dict[str, Any], **kwargs) -> dict[str, Any]:
        return invoke_executor(self._s, executor, request, **kwargs)

    def _ask(self, kind, instruction, params, row, deadline, budget, **kwargs):
        return ask_model(self, kind, instruction, params, row, deadline, budget, **kwargs)

    def _relocate_with_backoff(self, deadline, lookup, *, semantic, check_page=None, allow_ambiguous=False):
        return relocate_with_backoff(
            self, deadline, lookup, semantic=semantic, check_page=check_page, allow_ambiguous=allow_ambiguous,
        )

    @staticmethod
    def _fold_scroll(recorded, current):
        return fold_scroll(recorded, current)

    def _replay_visual_anchors(self, action, row, deadline, allowed_secrets, check_page) -> bool:
        return replay_visual_anchors(self, action, row, deadline, allowed_secrets, check_page)

    def _replay_drag_pair(self, action, row, deadline, allowed_secrets, check_page) -> bool:
        return replay_drag_pair(self, action, row, deadline, allowed_secrets, check_page)

    def _replay_targeted_action(self, action, field, spans, row, deadline, allowed_secrets, check_page) -> bool:
        return replay_targeted_action(self, action, field, spans, row, deadline, allowed_secrets, check_page)

    def _dispatch_replay(self, action, row, deadline, allowed_secrets, *, recover_missing, check_page=None):
        return dispatch_replay(
            self, action, row, deadline, allowed_secrets, recover_missing=recover_missing, check_page=check_page,
        )

    def _action_budget(self, deadline: Deadline) -> float:
        return min(deadline.remaining(), self._s.config.action_timeout)

    @staticmethod
    def _action_error(exc: E2EError, deadline: Deadline) -> E2EError:
        if isinstance(exc, StepTimeout) and deadline.remaining() > 0.05:
            return E2EError("ACTION_FAILED", "the control did not become actionable within the action budget")
        return exc

    def _dispatch(
        self,
        action,
        row,
        deadline,
        source,
        allowed_secrets,
        *,
        mask_value=False,
        resolved=None,
        resolved_destination=None,
        check_page=None,
        record_relative=False,
    ):
        return dispatch_with_cdp_guard(
            self, action, row, deadline, source, allowed_secrets,
            mask_value=mask_value, resolved=resolved, resolved_destination=resolved_destination,
            check_page=check_page, record_relative=record_relative,
        )

    def _relocate_after_stale(self, exc, action, *, source, deadline, inspect_input, counted_box, before_action):
        return relocate_after_stale(
            self, exc, action, source=source, deadline=deadline,
            inspect_input=inspect_input, counted_box=counted_box, before_action=before_action,
        )

    def _run_tool_action(self, action, tool):
        return run_tool_action(self, action, tool)

    def _run_fill_secret_action(self, action, allowed_secrets, deadline, check_page, resolved):
        return run_fill_secret_action(self, action, allowed_secrets, deadline, check_page, resolved)

    def _dispatch_action(
        self,
        action,
        row,
        deadline,
        source,
        allowed_secrets,
        *,
        mask_value,
        resolved,
        resolved_destination,
        check_page,
        record_relative,
        mark_dispatch,
    ):
        return dispatch_action(
            self, action, row, deadline, source, allowed_secrets,
            mask_value=mask_value, resolved=resolved, resolved_destination=resolved_destination,
            check_page=check_page, record_relative=record_relative, mark_dispatch=mark_dispatch,
        )

    def _execute_engine_action(
        self,
        action,
        *,
        source,
        deadline,
        inspect_input,
        before_action,
        resolved,
        resolved_destination,
        check_page,
        record_relative,
    ):
        return execute_engine_action(
            self, action, source=source, deadline=deadline, inspect_input=inspect_input,
            before_action=before_action, resolved=resolved, resolved_destination=resolved_destination,
            check_page=check_page, record_relative=record_relative,
        )

    def act(
        self,
        instruction: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
        max_actions: int | None = None,
        max_model_calls: int | None = None,
        vision: VisionMode | None = None,
        cache_key: str | None = None,
        cache: bool | None = None,
        on_before_action=None,
        on_action=None,
    ) -> ActResult:
        """Run a model-directed flow with verified local replay when available."""
        return self._act(
            instruction, params, timeout=timeout, max_actions=max_actions, max_model_calls=max_model_calls,
            vision=vision, single_action=False, cache_key=cache_key, cache=cache,
            on_before_action=on_before_action, on_action=on_action,
        )

    def act_once(
        self,
        instruction: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
        max_model_calls: int | None = None,
        vision: VisionMode | None = None,
        on_before_action=None,
        on_action=None,
    ) -> ActResult:
        """Execute at most one action, with a fresh decision when replay cannot dispatch it."""
        return self._act(
            instruction, params, timeout=timeout, max_actions=1, max_model_calls=max_model_calls,
            vision=vision, single_action=True, on_before_action=on_before_action, on_action=on_action,
        )

    def _act(
        self,
        instruction,
        params,
        *,
        timeout,
        max_actions,
        max_model_calls,
        vision,
        single_action,
        on_before_action,
        on_action,
        cache_key=None,
        cache=None,
    ):
        return run_act(
            self,
            instruction,
            params,
            timeout=timeout,
            max_actions=max_actions,
            max_model_calls=max_model_calls,
            vision=vision,
            single_action=single_action,
            cache_key=cache_key,
            cache=cache,
            on_before_action=on_before_action,
            on_action=on_action,
            constants={
                "loop_guard_cls": LoopGuard,
                "blockable_codes": BLOCKABLE_CODES,
                "waiting_ops": WAITING_OPS,
                "recoverable_action_codes": RECOVERABLE_ACTION_CODES,
                "max_action_failures": MAX_ACTION_FAILURES,
                "max_same_action_failures": MAX_SAME_ACTION_FAILURES,
                "settle_seconds": SETTLE_SECONDS,
                "action_template_skip_keys": ACTION_TEMPLATE_SKIP_KEYS,
                "transient_session_errors": TRANSIENT_SESSION_ERRORS,
            },
        )

    def _judge(self, instruction, params, row, deadline, budget, vision, *, observation=None, image=None):
        return judge_once(self, instruction, params, row, deadline, budget, vision, observation=observation, image=image)

    def assert_(
        self,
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
        """Judge fresh evidence and optionally save a screenshot alongside the step."""
        return run_assert(
            self, instruction, params, timeout=timeout, vision=vision, explore=explore,
            max_actions=max_actions, max_model_calls=max_model_calls, screenshot=screenshot,
        )

    def _assert_exploring(self, instruction, params, row, deadline, actions_limit, model_limit, vision):
        return assert_exploring(self, instruction, params, row, deadline, actions_limit, model_limit, vision)

    def _parse_explore_action(self, answer, force, invalid, row, model_limit, history):
        return parse_explore_action(self, answer, force, invalid, row, model_limit, history)

    def _check_explore_loop(self, loop, action, history) -> tuple[bool, bool]:
        return check_explore_loop(self, loop, action, history)

    def _run_explore_action(self, action, row, deadline, actions_limit, failures, history):
        return run_explore_action(self, action, row, deadline, actions_limit, failures, history)

    def wait_for(
        self,
        instruction: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
        interval: float = 1,
        max_model_calls: int | None = None,
        vision: VisionMode | None = None,
    ) -> None:
        """Poll fresh judgments under one deadline and model-call ceiling."""
        return run_wait_for(
            self, instruction, params, timeout=timeout, interval=interval,
            max_model_calls=max_model_calls, vision=vision,
        )

    def _browser_wait_shape(self, revision: int, view: dict, image: Any, vision: Any) -> str:
        return browser_wait_shape(self, revision, view, image, vision)

    def _wait_for_browser(self, instruction, params, row, deadline, interval, budget, vision):
        return wait_for_browser(self, instruction, params, row, deadline, interval, budget, vision)

    @overload
    def extract(
        self,
        instruction: str,
        schema: None = None,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> str: ...

    @overload
    def extract(
        self,
        instruction: str,
        schema: type[_ExtractT],
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> _ExtractT: ...

    @overload
    def extract(
        self,
        instruction: str,
        schema: TypeAdapter[_ExtractT],
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> _ExtractT: ...

    @overload
    def extract(
        self,
        instruction: str,
        schema: Mapping[str, Any] | bool,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> Any: ...

    @overload
    def extract(
        self,
        instruction: str,
        schema: Any,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> Any: ...

    def extract(
        self,
        instruction: str,
        schema: Any = None,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> Any:
        """Extract text by default, or validate a Python type / JSON Schema, with at most one repair."""
        return run_extract(self, instruction, schema, params=params, timeout=timeout, vision=vision)

    def explore(
        self,
        goal: str | None = None,
        *,
        max_steps: int = DEFAULT_MAX_STEPS,
        timeout: float = DEFAULT_EXPLORE_TIMEOUT,
        step_timeout: float = 240.0,
        max_actions: int | None = None,
        max_model_calls: int | None = None,
        changed_since: str | None = None,
        cwd: str | Path | None = None,
        vision: VisionMode | None = None,
        on_progress: Any = None,
        credentials: Any = None,
        accounts: Any = None,
        signed_in_session: str | None = None,
    ) -> ExploreResult:
        """Autonomously explore the app, execute planned charters, and collect findings."""
        return run_explore(
            self,
            goal,
            max_steps=max_steps,
            timeout=timeout,
            step_timeout=step_timeout,
            max_actions=max_actions,
            max_model_calls=max_model_calls,
            changed_since=changed_since,
            cwd=cwd,
            vision=vision,
            on_progress=on_progress,
            credentials=credentials,
            accounts=accounts,
            signed_in_session=signed_in_session,
        )

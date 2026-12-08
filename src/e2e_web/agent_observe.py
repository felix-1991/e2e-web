"""Hook scoping, parameter projection, settling observations, and action validation for Agent."""

from __future__ import annotations

from contextlib import contextmanager
import time
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from .actions import validate_action
from .agent_support import HELD_STILL_SECONDS, SETTLE_MODE, SETTLE_SECONDS, mask_clock
from .browser import BrowserEngine
from .errors import E2EError
from .types import Secret


def _has_secret(value: Any) -> bool:
    if isinstance(value, Secret):
        return True
    if isinstance(value, dict):
        return any(_has_secret(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return any(_has_secret(item) for item in value)
    return False


class AgentObserveMixin:
    """Hooks, parameter projection, post-action settling, and model-action validation for ``Agent``."""

    @contextmanager
    def _hooks(self, before=None, after=None):
        old = getattr(self, "_hook_scope", None)
        self._hook_scope = (
            self._s.config.on_before_action if before is None else before,
            self._s.config.on_action if after is None else after,
            [],
        )
        try:
            yield
        finally:
            self._hook_scope = old

    @staticmethod
    def _call_hook(hook, event, deadline):
        if hook is None:
            return
        try:
            hook(event)
        except Exception as exc:
            exc._from_hook = True
            raise
        deadline.remaining()

    def _flush_hooks(self, deadline):
        scope = getattr(self, "_hook_scope", None)
        if scope:
            _, hook, events = scope
            while events:
                self._call_hook(hook, events.pop(0), deadline)

    def _params(self, params):
        self._s._ensure_open()
        if self._s._lock.locked():
            raise E2EError("CONCURRENT_OPERATION", "finish the current operation before starting another")
        if params is not None and not isinstance(params, dict):
            raise E2EError("INVALID_ARGUMENT", "params must be an object")
        engine = self._s.engine
        recording = isinstance(engine, BrowserEngine) and engine._video is not None and engine._video.armed
        if (recording or self._s._popup_parent is not None) and _has_secret(params):
            self._s._require_video_safe()
        return self._s._ledger.project(params or {})

    def _limit(self, value, configured, label):
        value = configured if value is None else value
        if type(value) is not int or not 1 <= value <= configured:
            raise E2EError("INVALID_ARGUMENT", f"{label} must be from 1 to the configured ceiling {configured}")
        return value

    def _poll_observation(self, deadline, ready, *, fallback=False, wait=0.35, backoff=False):
        s = self._s
        end = time.monotonic() + min(wait, max(0, deadline.remaining() - 0.05))
        observation = s._observe(deadline, fallback=fallback)
        if not isinstance(s.engine, BrowserEngine):
            return observation
        interval = 0.05
        while not observation.get("tree_unavailable") and not ready(observation):
            delay = end - time.monotonic()
            if delay <= 0 or deadline.remaining() <= 0.05:
                break
            time.sleep(min(interval, delay, deadline.remaining() - 0.025))
            if backoff:
                interval = min(1.0, interval * 2)
            if deadline.remaining() <= 0.025:
                break
            observation = s._observe(deadline, fallback=fallback)
        return observation

    @staticmethod
    def _observation_shape(view, *, scroll=False, keyboard=False):
        fields = ("url", "title", "tree", "frames", "tabs", "active_tab", "viewport")
        shape = tuple(
            mask_clock(view.get(key)) if key in {"title", "tree", "frames"} else view.get(key) for key in fields
        )
        if scroll:
            shape += (tuple(node["id"] for node in view.get("nodes", []) if node.get("in_viewport")),)
        if keyboard:
            shape += (
                tuple(
                    (node.get("id"), node.get("focused"), node.get("active_descendant"), node.get("selection"))
                    for node in view.get("nodes", [])
                    if node.get("focused") or node.get("active_descendant") or node.get("selection")
                ),
            )
        return shape

    @staticmethod
    def _is_transitional_observation(view: dict[str, Any]) -> bool:
        return not (
            view.get("nodes")
            or view.get("tree_unavailable")
            or view.get("dialogs")
            or view.get("downloads")
        ) and view.get("url") not in {"", "about:blank"}

    def _observe_after_action(
        self, deadline, before, *, fallback=False, op=None, recording_end=False, focus_key=False, committed_at=None,
    ):
        if op in {"dialog", "wait"}:
            return self._s._observe(deadline, fallback=fallback)
        scroll = op in {"scroll", "scroll_to", "scroll_find"}
        keyboard = op in {"focus", "blur"} or (op in {"press", "press_at"} and focus_key)
        previous = self._observation_shape(before, scroll=scroll, keyboard=keyboard)
        change_wait = 0 if op == "fill_secret" else SETTLE_SECONDS.get(op, 0.35)
        if committed_at is not None:
            change_wait = max(0, change_wait - (time.monotonic() - committed_at))
        observation = self._poll_observation(
            deadline,
            lambda after: (
                not self._is_transitional_observation(after)
                and (
                    after.get("dialogs")
                    or after.get("downloads")
                    or self._observation_shape(after, scroll=scroll, keyboard=keyboard) != previous
                )
            ),
            fallback=fallback,
            wait=change_wait,
        )
        if not recording_end and SETTLE_MODE.get(op) == "after-change" and not self._is_transitional_observation(observation):
            return observation
        return self._settle_observe(
            deadline, fallback=fallback, wait=HELD_STILL_SECONDS, observation=observation, scroll=scroll, keyboard=keyboard
        )

    def _settle_observe(self, deadline, *, fallback=False, wait=1.5, observation=None, scroll=False, keyboard=False):
        s = self._s
        if observation is None:
            observation = s._observe(deadline, fallback=fallback)
        if not isinstance(s.engine, BrowserEngine):
            return observation
        end = time.monotonic() + min(wait, max(0, deadline.remaining() - 0.05))
        while not (observation.get("tree_unavailable") or observation.get("dialogs") or observation.get("downloads")):
            delay = min(0.15, end - time.monotonic())
            if delay <= 0 or deadline.remaining() <= 0.05:
                break
            time.sleep(delay)
            following = s._observe(deadline, fallback=fallback)
            settled = (
                not self._is_transitional_observation(following)
                and self._observation_shape(following, scroll=scroll, keyboard=keyboard)
                == self._observation_shape(observation, scroll=scroll, keyboard=keyboard)
            )
            observation = following
            if settled:
                break
        return observation

    def _validate_model_action(self, raw):
        action = validate_action(raw)
        if action["op"] == "tool":
            tool = self._s.tools.get(action["name"])
            if tool is None:
                raise E2EError("MODEL_OUTPUT_INVALID", "unknown project tool")
            try:
                Draft202012Validator(tool.schema).validate(action["arguments"])
            except ValidationError:
                raise E2EError("MODEL_OUTPUT_INVALID", "tool arguments failed schema validation") from None
        return action

    def _rebase_batch_action(self, action, original, current):
        if (current.get("url"), current.get("active_tab", 1)) != (original.get("url"), original.get("active_tab", 1)):
            return None
        action = dict(action)
        live = {node["id"]: node for node in current.get("nodes", ())}
        first = {node["id"]: node for node in original.get("nodes", ())}
        for field in ("target", "to", "container"):
            target = action.get(field, {})
            if target.get("by") != "ref":
                continue
            previous, now = first.get(target["value"]), live.get(target["value"])
            if (
                target.get("observation") != original.get("id")
                or previous is None
                or now is None
                or any(
                    now.get(key) != previous.get(key)
                    for key in ("role", "name", "test_id", "placeholder", "purpose", "parent_id", "frame_identity")
                )
            ):
                return None
            action[field] = dict(target, observation=current["id"])
        return action

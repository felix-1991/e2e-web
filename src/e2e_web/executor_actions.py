"""Action dispatch for whole-step executors."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from typing import TYPE_CHECKING, Any

from ._playwright import dispatch_input
from .actions import validate_action
from .browser import BrowserEngine
from .errors import E2EError
from .executor_budgets import RUNTIME_CODES
from .executor_points import inspect_point
from .keys import require_key
from .types import Secret

if TYPE_CHECKING:
    from .step_executor import StepExecutorContext


WEB_EXECUTOR_VERBS = frozenset({
    "tap", "double_tap", "long_press", "secondary_tap", "hover", "type", "type_secret",
    "press", "select", "check", "drag", "scroll_to", "scroll_until", "upload", "scroll",
    "navigate", "back", "resize", "switch_tab", "close_tab", "tap_at", "hover_at",
    "drag_at", "type_text", "press_key", "hit_test",
})


_READONLY_OPS = frozenset({"scroll", "scroll_to", "scroll_find"})
_MAX_SCROLL_UNTIL_TEXT = 200


class ExecutorActions:
    """Action proxy enforcing observation ref freshness, budgets, and policy for a StepExecutor."""

    def __init__(self, context: StepExecutorContext) -> None:
        self._ctx = context

    def _observation(self) -> dict[str, Any]:
        obs = self._ctx._latest_observation
        if obs is None:
            raise E2EError("NODE_STALE", "call observe() before using observed targets")
        return obs

    def _relocate_recent_id(self, clean_id: str, newest: dict[str, Any]) -> str | None:
        recent = getattr(self._ctx, "_recent_observations", ())
        prior = next(
            (
                node
                for obs in reversed(list(recent)[:-1])
                for node in obs.get("nodes", ())
                if node.get("id") == clean_id
            ),
            None,
        )
        if prior is None:
            return None
        matches = [
            node["id"]
            for node in newest.get("nodes", ())
            if node.get("role") == prior.get("role")
            and node.get("name") == prior.get("name")
            and node.get("test_id") == prior.get("test_id")
        ]
        return matches[0] if len(matches) == 1 else None

    def _ref(self, target_id: str) -> dict[str, Any]:
        if not isinstance(target_id, str) or not target_id.strip():
            raise E2EError("INVALID_ARGUMENT", "target_id must be a non-empty node id")
        clean_id = target_id.strip().lstrip("#")
        obs = self._observation()
        ids = {node.get("id") for node in obs.get("nodes", ())}
        if clean_id not in ids:
            relocated = self._relocate_recent_id(clean_id, obs)
            if relocated is None:
                raise E2EError("NODE_STALE", f"node id {target_id!r} is not in the newest observation")
            clean_id = relocated
        return {"by": "ref", "value": clean_id, "observation": obs.get("id", "")}

    def _dispatch(self, op: str, perform: Callable[[float], Any], *, mutates: bool = True, **details: Any) -> Any:
        self._ctx.budgets.reserve_action(mutates=mutates)
        if mutates:
            self._ctx._stop_recording()
        session = self._ctx._session
        deadline = self._ctx._deadline
        started = time.monotonic()
        action_timeout = session.config.action_timeout
        event = {"op": op, **details}
        if session.config.on_before_action is not None:
            session.config.on_before_action(event)
        try:
            if isinstance(session.engine, BrowserEngine):
                result = session._run_browser_operation(
                    session.engine, op,
                    lambda _engine, left: perform(min(action_timeout, left)),
                    deadline, retry=False,
                )
            else:
                result = perform(min(action_timeout, deadline.remaining()))
            if session.config.on_action is not None:
                session.config.on_action({**event, "outcome": "ok"})
            return result
        except Exception as exc:
            if session.config.on_action is not None:
                session.config.on_action({**event, "outcome": getattr(exc, "code", "error")})
            raise
        finally:
            session._event("action", started, op=op, **details)

    def _run(self, action: dict[str, Any]) -> Any:
        try:
            validated = validate_action(action)
        except E2EError as exc:
            raise E2EError("INVALID_ARGUMENT", str(exc).removeprefix(f"{exc.code}: ")) from None
        if self._ctx._dispatch_action is not None:
            try:
                return self._ctx._dispatch_action(validated, self._ctx._latest_observation)
            except E2EError as exc:
                if exc.code in RUNTIME_CODES:
                    self._ctx.budgets._note_hard_stop(exc)
                raise
        return self._dispatch(
            validated["op"],
            lambda left: self._ctx._session.engine.perform(validated, timeout=left),
            mutates=validated["op"] not in _READONLY_OPS,
        )

    def _fill_secret(self, target: dict[str, Any], secret: Secret, *, timeout: float) -> None:
        fill = getattr(self._ctx._session.engine, "fill_secret", None)
        if not callable(fill):
            raise E2EError("UNSUPPORTED_CAPABILITY", "engine does not support authorized secret fills")
        fill(target, secret, timeout=timeout)

    def tap(self, target_id: str, *, modifiers: Sequence[str] | None = None) -> None:
        action: dict[str, Any] = {"op": "click", "target": self._ref(target_id)}
        if modifiers:
            action["modifiers"] = list(modifiers)
        self._run(action)

    def double_tap(self, target_id: str, *, modifiers: Sequence[str] | None = None) -> None:
        action: dict[str, Any] = {"op": "double_click", "target": self._ref(target_id)}
        if modifiers:
            action["modifiers"] = list(modifiers)
        self._run(action)

    def secondary_tap(self, target_id: str, *, modifiers: Sequence[str] | None = None) -> None:
        action: dict[str, Any] = {"op": "right_click", "target": self._ref(target_id)}
        if modifiers:
            action["modifiers"] = list(modifiers)
        self._run(action)

    def long_press(self, target_id: str, *, duration_ms: int = 500) -> None:
        self._run({"op": "long_press", "target": self._ref(target_id), "duration_ms": duration_ms})

    def hover(self, target_id: str) -> None:
        self._run({"op": "hover", "target": self._ref(target_id)})

    def type(self, target_id: str, value: str) -> None:
        self._run({"op": "fill", "target": self._ref(target_id), "value": value})

    def type_secret(self, target_id: str, secret_name: str) -> None:
        session = self._ctx._session
        if secret_name not in self._ctx._allowed_secrets or secret_name not in session._ledger.secrets:
            raise E2EError("POLICY_DENIED", f"secret {secret_name!r} was not authorized in step params")
        session._require_video_safe()
        ref = self._ref(target_id)
        if self._ctx._dispatch_action is not None:
            self._run({"op": "fill_secret", "target": ref, "secret": secret_name})
            return
        secret = session._ledger.secrets[secret_name]
        self._dispatch("fill_secret", lambda left: self._fill_secret(ref, secret, timeout=left))

    def press(self, target_id: str, key: str) -> None:
        self._run({"op": "press", "target": self._ref(target_id), "value": require_key(key)})

    def select(self, target_id: str, value: str) -> None:
        self._run({"op": "select", "target": self._ref(target_id), "value": value})

    def check(self, target_id: str, checked: bool = True) -> None:
        if type(checked) is not bool:
            raise E2EError("INVALID_ARGUMENT", "checked must be a boolean")
        self._run({"op": "check" if checked else "uncheck", "target": self._ref(target_id)})

    def drag(self, source_id: str, destination_id: str) -> None:
        self._run({"op": "drag", "target": self._ref(source_id), "to": self._ref(destination_id)})

    def scroll_to(self, target_id: str) -> None:
        self._run({"op": "scroll_to", "target": self._ref(target_id)})

    def scroll(self, direction: str, *, target_id: str | None = None, momentum: str = "slow") -> None:
        action: dict[str, Any] = {"op": "scroll", "direction": direction, "momentum": momentum}
        if target_id is not None:
            action["target"] = self._ref(target_id)
        self._run(action)

    def scroll_until(self, text: str, direction: str = "down", *, list_id: str | None = None) -> None:
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_SCROLL_UNTIL_TEXT:
            raise E2EError("INVALID_ARGUMENT", f"scroll_until text must be 1..{_MAX_SCROLL_UNTIL_TEXT} chars")
        action: dict[str, Any] = {
            "op": "scroll_find",
            "direction": direction,
            "target": {"by": "text", "value": text, "exact": False},
            "steps": 800,
        }
        if list_id is not None:
            action["container"] = self._ref(list_id)
        self._run(action)

    def upload(self, target_id: str, paths: Sequence[str]) -> None:
        if isinstance(paths, (str, bytes)) or not isinstance(paths, Sequence):
            raise E2EError("INVALID_ARGUMENT", "paths must be a sequence of file paths")
        self._run({"op": "upload", "target": self._ref(target_id), "value": list(paths)})

    def navigate(self, url: str) -> None:
        self._run({"op": "navigate", "url": url})

    def back(self) -> None:
        self._run({"op": "back"})

    def resize(self, width: int, height: int) -> None:
        self._run({"op": "resize_viewport", "width": width, "height": height})

    def switch_tab(self, tab: int) -> None:
        self._run({"op": "switch_tab", "tab": tab})

    def close_tab(self, tab: int) -> None:
        self._run({"op": "close_tab", "tab": tab})

    def hit_test(self, x: float, y: float) -> dict[str, Any]:
        """Identify the observed node and control under a CSS viewport point."""
        obs = self._observation()
        session = self._ctx._session
        engine = session._require_browser("hit_test")
        return session._read_browser(
            self._ctx._deadline, lambda left: inspect_point(engine, x, y, obs, timeout=left),
        )

    def _point_action(self, op: str, x: float, y: float) -> dict[str, Any]:
        hit = self.hit_test(x, y)
        engine = self._ctx._session._require_browser(op)
        point = hit["point"]

        def perform(left: float) -> None:
            engine.check_observed_page(self._observation()["id"])
            action = "click" if op == "tap_at" else "move"
            dispatch_input(engine.page.mouse, action, point["x"], point["y"], end=time.monotonic() + left)

        self._dispatch(op, perform, point=point)
        return {"point": point, "target": hit["control"], "summary": hit["summary"]}

    def tap_at(self, x: float, y: float) -> dict[str, Any]:
        return self._point_action("tap_at", x, y)

    def hover_at(self, x: float, y: float) -> dict[str, Any]:
        return self._point_action("hover_at", x, y)

    def drag_at(self, from_x: float, from_y: float, to_x: float, to_y: float) -> dict[str, Any]:
        source = self.hit_test(from_x, from_y)
        destination = self.hit_test(to_x, to_y)
        start, finish = source["point"], destination["point"]
        engine = self._ctx._session._require_browser("drag_at")

        def perform(left: float) -> None:
            engine.check_observed_page(self._observation()["id"])
            engine._drag_points(
                (start["x"], start["y"]), (finish["x"], finish["y"]), end=time.monotonic() + left,
            )

        self._dispatch("drag_at", perform, **{"from": start, "to": finish})
        return {
            "from": start, "to": finish,
            "source": source["control"], "destination": destination["control"],
            "summary": f"Drag from {source['summary']} to {destination['summary']}",
        }

    def type_text(self, value: str, *, replace: bool = False) -> None:
        self._run({"op": "type", "value": value, "replace": replace})

    def press_key(self, key: str) -> None:
        self._run({"op": "press", "value": require_key(key)})

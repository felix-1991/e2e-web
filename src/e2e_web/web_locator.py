"""Tracked locator operations that resolve against the active browser connection."""

from __future__ import annotations

from collections.abc import Sequence
import math
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any

from .browser import _bounded_playwright
from .browser_forms import click_control, set_checked, upload_files_to_target
from .errors import E2EError, StepTimeout
from .keys import require_key
from .locator_expectations import LocatorMatch
from .locator_reads import read_locator, read_locator_list
from .locator_scope import Projection, Scope
from .locator_wait import wait_for_locator
from .poll_samples import sleep_poll
from .types import Secret
from .web_gestures import (
    parse_point,
    perform_element_swipe,
    validate_direction,
    validate_long_press_duration,
    validate_modifiers,
    validate_momentum,
)
from .web_screen import TextMatch, WebScreen, _validate_pattern

if TYPE_CHECKING:
    from .browser import BrowserEngine

_CHECKBOX_OR_RADIO = "el => el.matches('input[type=checkbox],input[type=radio]')"


def _scrub_secret_error(exc: Exception, plaintext: str) -> Exception:
    if not plaintext:
        return exc
    if isinstance(exc, E2EError):
        scrubbed = str(exc).replace(plaintext, "[redacted]")
        return E2EError(exc.code, scrubbed)
    return E2EError("ACTION_FAILED", str(exc).replace(plaintext, "[redacted]"))


def _validate_select_arguments(option: Any, value: Any, label: Any, index: Any) -> dict[str, Any]:
    if isinstance(option, (list, tuple)):
        raise E2EError("INVALID_ARGUMENT", "select_option takes one option per call")
    if option is not None:
        if any(item is not None for item in (value, label, index)):
            raise E2EError("INVALID_ARGUMENT", "pass either a positional option or keyword value/label/index")
        if isinstance(option, str):
            return {"label": option}
        if isinstance(option, dict) and len(option) == 1:
            value, label, index = option.get("value"), option.get("label"), option.get("index")
        else:
            raise E2EError("INVALID_ARGUMENT", "select_option requires a label string or one of value/label/index")
    provided = [(key, item) for key, item in (("value", value), ("label", label), ("index", index)) if item is not None]
    if len(provided) != 1:
        raise E2EError("INVALID_ARGUMENT", "select_option requires exactly one of value, label, or index")
    key, item = provided[0]
    if key == "index":
        if type(item) is not int or item < 0:
            raise E2EError("INVALID_ARGUMENT", "select_option index must be a non-negative integer")
    elif not isinstance(item, str):
        raise E2EError("INVALID_ARGUMENT", f"select_option {key} must be a string")
    return {key: item}


class WebLocator(WebScreen):
    """A lazy query with automatic step recording, budgeting and CDP recovery."""

    def _peer(self, other: WebLocator) -> WebLocator:
        if not isinstance(other, WebLocator) or other._session is not self._session:
            raise E2EError("INVALID_ARGUMENT", "both locators must belong to the same Web session")
        return other

    def _peer_scope(self, other: WebLocator, api: str) -> Scope:
        peer = self._peer(other)
        if self._frames != peer._frames:
            raise E2EError("UNSUPPORTED_CAPABILITY", f"{api} requires both locators in the same document")
        return peer._scope

    def filter(
        self, *, has: WebLocator | None = None, has_not: WebLocator | None = None,
        has_text: TextMatch | None = None, has_not_text: TextMatch | None = None, visible: bool | None = None,
    ) -> WebLocator:
        if all(item is None for item in (has, has_not, has_text, has_not_text, visible)):
            raise E2EError("INVALID_LOCATOR", "filter() requires at least one criterion")
        if has_text is not None:
            _validate_pattern(has_text)
        if has_not_text is not None:
            _validate_pattern(has_not_text)
        if visible is not None and type(visible) is not bool:
            raise E2EError("INVALID_ARGUMENT", "filter visible must be a boolean")
        inside = self._peer_scope(has, "filter") if has is not None else None
        outside = self._peer_scope(has_not, "filter") if has_not is not None else None

        def build(projection: Projection, locator: Any):
            relative = projection.relative()
            filtered = locator
            if any(item is not None for item in (inside, outside, has_text, has_not_text)) or visible is False:
                filtered = filtered.filter(
                    has=inside(relative) if inside is not None else None,
                    has_not=outside(relative) if outside is not None else None,
                    has_text=has_text,
                    has_not_text=has_not_text,
                    visible=False if visible is False else None,
                )
            if visible is True:
                return filtered.locator("e2e-shown=") if projection.engine.masked_vision else filtered.filter(visible=True)
            return filtered

        return self._query(build)

    def or_(self, other: WebLocator) -> WebLocator:
        right = self._peer_scope(other, "or_")
        return self._query(lambda projection, locator: locator.or_(right(projection.relative())))

    @property
    def first(self) -> WebLocator:
        return self.nth(0)

    @property
    def last(self) -> WebLocator:
        return self._query(lambda _engine, locator: locator.last)

    def nth(self, index: int) -> WebLocator:
        if type(index) is not int or index < 0:
            raise E2EError("INVALID_LOCATOR", "locator index must be a non-negative integer; use .last for the last match")
        return self._query(lambda _engine, locator: locator.nth(index))

    def _resolve_action(self, engine: BrowserEngine, *, end: float) -> Any:
        budget = self._session._deadline(engine._remaining_ms(end) / 1000)
        while True:
            budget.remaining()
            locator, document = self._resolve_document(engine, end=end)
            if not document.frame_missing:
                if not document.frame_hidden or _bounded_playwright(locator, "count", end=end):
                    return locator
            sleep_poll(self._session, min(0.05, end - time.monotonic()))

    def _action(self, method: str, *args: Any, timeout: float | None = None, **options: Any) -> None:
        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            action = getattr(self._resolve_action(engine, end=end), method)
            action(*args, timeout=engine._remaining_ms(end), **options)

        self._session._deterministic(f"locator.{method}", perform, timeout=timeout, trace_screen=True)

    def _read(
        self, method: str, *args: Any, timeout: float | None = None, rpc: bool = False, **options: Any,
    ) -> Any:
        def read(engine: BrowserEngine, left: float) -> Any:
            end = time.monotonic() + left
            locator = self._resolve(engine, end=end)
            if rpc:
                return _bounded_playwright(locator, method, *args, end=end)
            return getattr(locator, method)(*args, timeout=engine._remaining_ms(end), **options)

        return self._session._deterministic(f"locator.{method}", read, timeout=timeout, retry=True)

    def click(
        self,
        *,
        modifiers: Sequence[str] | None = None,
        position: Any = None,
        timeout: float | None = None,
        **options: Any,
    ) -> None:
        validated_modifiers = validate_modifiers(modifiers, "click")
        if position is not None and validated_modifiers is not None:
            raise E2EError("INVALID_ARGUMENT", "click() cannot combine modifiers with an explicit position")
        click_options = dict(options)
        if validated_modifiers is not None:
            click_options["modifiers"] = validated_modifiers
        if position is not None:
            px, py = parse_point(position, label="click position")
            click_options["position"] = {"x": px, "y": py}

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            while True:
                locator = self._resolve_action(engine, end=end)
                if "position" not in click_options and "button" not in click_options:
                    try:
                        with engine._element(locator, end=end) as element:
                            if _bounded_playwright(element, "evaluate", _CHECKBOX_OR_RADIO, None, end=end):
                                click_control(engine, element, end=end, **click_options)
                                return
                            element.click(timeout=engine._actionable_ms(end), **click_options)
                            return
                    except E2EError as exc:
                        if exc.code == "NODE_STALE" and end - time.monotonic() > 0.05:
                            sleep_poll(self._session, min(0.05, end - time.monotonic()))
                            continue
                        raise
                locator.click(timeout=engine._remaining_ms(end), **click_options)
                return

        self._session._deterministic("locator.click", perform, timeout=timeout, trace_screen=True)

    tap = click

    def double_click(
        self,
        *,
        modifiers: Sequence[str] | None = None,
        timeout: float | None = None,
        **options: Any,
    ) -> None:
        validated = validate_modifiers(modifiers, "double_click")
        click_options = dict(options)
        if validated is not None:
            click_options["modifiers"] = validated
        self._action("dblclick", timeout=timeout, **click_options)

    double_tap = double_click
    dblclick = double_click

    def secondary_tap(self, *, modifiers: Sequence[str] | None = None, timeout: float | None = None) -> None:
        validated = validate_modifiers(modifiers, "secondary_tap")
        click_options: dict[str, Any] = {"button": "right"}
        if validated is not None:
            click_options["modifiers"] = validated
        self._action("click", timeout=timeout, **click_options)

    def long_press(self, *, duration: float | None = None, timeout: float | None = None) -> None:
        hold_seconds = validate_long_press_duration(duration)
        delay_ms = round(hold_seconds * 1000)

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            if left <= hold_seconds:
                raise StepTimeout("STEP_TIMEOUT", "remaining timeout is too short for long_press")
            self._resolve_action(engine, end=end).click(delay=delay_ms, timeout=engine._remaining_ms(end))

        self._session._deterministic("locator.long_press", perform, timeout=timeout, trace_screen=True)

    def swipe(
        self,
        direction: str | None = None,
        *,
        momentum: str = "none",
        from_point: Any = None,
        to_point: Any = None,
        duration: float | None = None,
        timeout: float | None = None,
    ) -> None:
        """Scroll this locator's container using a wheel gesture sized to its bounding box."""
        if from_point is not None or to_point is not None or duration is not None:
            raise E2EError("INVALID_ARGUMENT", "locator.swipe takes direction and momentum only; use screen.swipe for path swipes")
        chosen_direction = validate_direction(direction)
        chosen_momentum = validate_momentum(momentum)

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            locator = self._resolve_action(engine, end=end)
            perform_element_swipe(engine, locator, chosen_direction, chosen_momentum, end=end)

        self._session._deterministic("locator.swipe", perform, timeout=timeout, trace_screen=True)

    def fill(self, value: str | Secret, *, timeout: float | None = None) -> None:
        if isinstance(value, Secret):
            self._fill_secret(value, timeout=timeout)
            return
        if not isinstance(value, str):
            raise E2EError("INVALID_ARGUMENT", "fill requires a string or Secret")
        self._action("fill", value, timeout=timeout)

    def _fill_secret(self, secret: Secret, *, timeout: float | None) -> None:
        self._session._ledger.register(secret)
        self._session._require_video_safe()

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            locator = self._resolve_action(engine, end=end)
            try:
                engine.fill_secret({"by": "locator"}, secret, timeout=engine._remaining_ms(end) / 1000, resolved=locator)
            except Exception as exc:
                raise _scrub_secret_error(exc, secret.value) from None
            engine._remaining_ms(end)

        self._session._deterministic("locator.fill", perform, timeout=timeout, trace_screen=True)

    def clear(self, *, timeout: float | None = None) -> None:
        self._action("clear", timeout=timeout)

    def press(self, key: str, *, timeout: float | None = None) -> None:
        self._action("press", require_key(key), timeout=timeout)

    def press_sequentially(self, text: str, *, delay: float = 0, timeout: float | None = None) -> None:
        if isinstance(text, Secret):
            raise E2EError("INVALID_ARGUMENT", "press_sequentially takes a plain string; pass Secret values to fill()")
        if not isinstance(text, str):
            raise E2EError("INVALID_ARGUMENT", "press_sequentially requires a string")
        if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay < 0:
            raise E2EError("INVALID_ARGUMENT", "press_sequentially delay must be a non-negative number of seconds")
        self._action("press_sequentially", text, delay=delay * 1000, timeout=timeout)

    def check(self, *, timeout: float | None = None) -> None:
        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            set_checked(engine, self._resolve_action(engine, end=end), True, end=end)

        self._session._deterministic("locator.check", perform, timeout=timeout, trace_screen=True)

    def uncheck(self, *, timeout: float | None = None) -> None:
        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            set_checked(engine, self._resolve_action(engine, end=end), False, end=end)

        self._session._deterministic("locator.uncheck", perform, timeout=timeout, trace_screen=True)

    def select_option(
        self,
        option: Any = None,
        *,
        value: Any = None,
        label: Any = None,
        index: Any = None,
        timeout: float | None = None,
    ) -> None:
        choice = _validate_select_arguments(option, value, label, index)
        self._action("select_option", timeout=timeout, **choice)

    def focus(self, *, timeout: float | None = None) -> None:
        self._action("focus", timeout=timeout)

    def blur(self, *, timeout: float | None = None) -> None:
        self._action("blur", timeout=timeout)

    def hover(self, *, timeout: float | None = None) -> None:
        self._action("hover", timeout=timeout)

    def scroll_into_view(self, *, timeout: float | None = None) -> None:
        self._action("scroll_into_view_if_needed", timeout=timeout)

    def drag_to(self, other: WebLocator, *, timeout: float | None = None) -> None:
        peer = self._peer(other)

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            source = self._resolve_action(engine, end=end)
            target = peer._resolve_action(engine, end=end)
            source.drag_to(target, timeout=engine._remaining_ms(end))

        self._session._deterministic("locator.drag_to", perform, timeout=timeout, trace_screen=True)

    def set_input_files(self, files: str | Path | Sequence[str | Path], *, timeout: float | None = None) -> None:
        if isinstance(files, (str, Path)):
            file_list: list[str | Path] = [files]
        elif isinstance(files, Sequence) and not isinstance(files, (bytes, bytearray)):
            file_list = list(files)
        else:
            raise E2EError("INVALID_ARGUMENT", "set_input_files requires a path or sequence of paths")
        for path in file_list:
            if not isinstance(path, (str, Path)) or (isinstance(path, str) and not path.strip()):
                raise E2EError("INVALID_ARGUMENT", "set_input_files paths must be non-empty strings or Path objects")
        paths = tuple(file_list)

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            upload_files_to_target(
                engine, self._resolve_action(engine, end=end), paths, end=end, enforce_roots=False,
            )

        self._session._deterministic("locator.set_input_files", perform, timeout=timeout, trace_screen=True)

    def count(self, *, timeout: float | None = None) -> int:
        return self._read("count", timeout=timeout, rpc=True)

    def all(self, *, timeout: float | None = None) -> list[WebLocator]:
        return [self.nth(index) for index in range(self.count(timeout=timeout))]

    def is_visible(self, *, timeout: float | None = None) -> bool:
        condition = LocatorMatch.create("to_be_visible", (), ignore_case=None)
        return self._session._deterministic(
            "locator.is_visible",
            lambda engine, left: self._sample(condition, engine, left)[0] is True,
            timeout=timeout,
            retry=True,
        )

    def is_hidden(self, *, timeout: float | None = None) -> bool:
        return not self.is_visible(timeout=timeout)

    def _sample(self, condition: LocatorMatch, engine: BrowserEngine, timeout: float) -> tuple[bool | None, str]:
        end = time.monotonic() + timeout
        locator, document = self._resolve_document(engine, end=end)
        return condition.sample(
            locator, engine._remaining_ms(end) / 1000,
            test_id_attribute=engine.test_id_attribute, frame_hidden=document.frame_hidden,
        )

    def _read_semantic_state(self, matcher: str, api: str, *, timeout: float | None) -> bool:
        condition = LocatorMatch.create(matcher, (), ignore_case=None)

        def read(engine: BrowserEngine, left: float) -> bool:
            end = time.monotonic() + left
            while True:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise StepTimeout("STEP_TIMEOUT", f"{api}() timed out waiting for element")
                matched, observed = self._sample(condition, engine, remaining)
                if matched is not None:
                    return matched
                if observed != "no node":
                    raise E2EError("ACTION_FAILED", f"{api}(): element is {observed}")
                sleep_poll(self._session, min(0.05, max(0.0, end - time.monotonic())))

        return self._session._deterministic(f"locator.{api}", read, timeout=timeout, retry=True)

    def is_enabled(self, *, timeout: float | None = None) -> bool:
        return self._read_semantic_state("to_be_enabled", "is_enabled", timeout=timeout)

    def is_disabled(self, *, timeout: float | None = None) -> bool:
        return self._read_semantic_state("to_be_disabled", "is_disabled", timeout=timeout)

    def is_checked(self, *, timeout: float | None = None) -> bool:
        return self._read_semantic_state("to_be_checked", "is_checked", timeout=timeout)

    def bounding_box(self, *, timeout: float | None = None) -> dict[str, float] | None:
        return self._read("bounding_box", timeout=timeout)

    def wait_for(self, *, state: str = "visible", timeout: float | None = None) -> None:
        """Wait for a tracked locator and confirm earlier recordings on success."""
        wait_for_locator(self, state, timeout=timeout)

    def _read_value(self, kind: str, method: str, timeout: float | None, *, name: str | None = None) -> Any:
        def read(engine: BrowserEngine, left: float) -> str | None:
            end = time.monotonic() + left
            locator = self._resolve(engine, end=end)
            return read_locator(locator, kind, name=name, timeout=engine._remaining_ms(end) / 1000)

        return self._session._deterministic(f"locator.{method}", read, timeout=timeout, retry=True)

    def input_value(self, *, timeout: float | None = None) -> str:
        return self._read_value("value", "input_value", timeout)

    def text_content(self, *, timeout: float | None = None) -> str:
        return self._read_value("text", "text_content", timeout)

    def get_attribute(self, name: str, *, timeout: float | None = None) -> str | None:
        if not isinstance(name, str) or not name.strip():
            raise E2EError("INVALID_ARGUMENT", "get_attribute requires a non-empty attribute name")
        return self._read_value("attribute", "get_attribute", timeout, name=name)

    def all_text_contents(self, *, timeout: float | None = None) -> list[str]:
        def read(engine: BrowserEngine, left: float) -> list[str]:
            end = time.monotonic() + left
            locator = self._resolve(engine, end=end)
            return read_locator_list(locator, "text", timeout=engine._remaining_ms(end) / 1000)

        return self._session._deterministic("locator.all_text_contents", read, timeout=timeout, retry=True)

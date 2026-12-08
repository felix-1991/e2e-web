"""Form control interactions: select, checkbox/radio stand-ins, focused typing, and file uploads."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
import re
import time
from typing import Any

from playwright.sync_api import Error as PlaywrightError

from . import semantics
from ._playwright import _bounded_playwright, dispatch_input, dispose_handle, replace_keyboard_text
from .errors import E2EError, StepTimeout
from .shadow import ClosedRoots

_DETACHED = re.compile(
    r"not attached|detached|execution context was destroyed|because of a navigation|target closed|target page",
    re.IGNORECASE,
)

_SELECT_PROBLEM_ERRORS: dict[str, tuple[str, str]] = {
    "not-select": ("ACTION_FAILED", "select requires a native select element"),
    "not-multiple": ("ACTION_FAILED", "a list of options requires a native multiple select"),
    "hidden": ("LOCATOR_NOT_FOUND", "a requested select option is hidden"),
    "ambiguous": ("LOCATOR_AMBIGUOUS", "a select option is ambiguous; use its value or index"),
    "disabled": ("ACTION_FAILED", "a requested select option is disabled"),
}


def ensure_control_semantics(engine: Any, element: Any, *, end: float) -> None:
    """Ensure the in-page semantic helper is installed in the target's document."""
    script = semantics.init_script(engine.test_id_attribute)
    element.evaluate("(el) => {" + script + "}", timeout=engine._remaining_ms(end))


def poll_select_options(
    engine: Any,
    target: Any,
    choices: list[dict[str, Any]],
    *,
    batch: bool,
    end: float,
    check_page: Callable[[], None] | None,
) -> tuple[Any, str | None]:
    """Poll until all requested <select> options appear or another terminal error is found."""
    while True:
        ms = engine._remaining_ms(end)
        if check_page:
            check_page()
        if not target.evaluate("() => !!globalThis[Symbol.for('e2e.web.semantic.v1')]", timeout=ms):
            ensure_control_semantics(engine, target, end=end)
        result = target.evaluate_handle(
            semantics.SELECT_OPTIONS,
            {"choices": choices, "batch": batch},
            timeout=engine._remaining_ms(end),
        )
        try:
            problem = _bounded_playwright(result, "evaluate", "result => result.problem || null", None, end=end)
        except BaseException:
            dispose_handle(result, end=end)
            raise
        if problem != "missing":
            return result, problem
        dispose_handle(result, end=end)
        remaining = end - time.monotonic()
        if remaining <= 0.025:
            raise E2EError("LOCATOR_NOT_FOUND", "a requested select option was not found")
        time.sleep(min(0.05, remaining - 0.025))


def select_control(
    engine: Any,
    target: Any,
    value: Any,
    *,
    end: float,
    check_page: Callable[[], None] | None = None,
) -> Any:
    """Select one or more visible, enabled options from a native <select> element."""
    batch = isinstance(value, list)
    raw_items = value if batch else [value]
    choices = [{"label": option} if isinstance(option, str) else option for option in raw_items]
    with ExitStack() as handles:
        result, problem = poll_select_options(engine, target, choices, batch=batch, end=end, check_page=check_page)
        handles.callback(dispose_handle, result, end=end)
        if problem:
            code, message = _SELECT_PROBLEM_ERRORS[problem]
            raise E2EError(code, message)
        select = _bounded_playwright(result, "get_property", "select", end=end).as_element()
        handles.callback(dispose_handle, select, end=end)
        if not choices:
            if check_page:
                check_page()
            return select.select_option(label=[], timeout=engine._remaining_ms(end))
        options = _bounded_playwright(result, "get_property", "options", end=end)
        handles.callback(dispose_handle, options, end=end)
        selected = list(_bounded_playwright(options, "get_properties", end=end).values())
        for option in selected:
            handles.callback(dispose_handle, option, end=end)
        if check_page:
            check_page()
        return select.select_option(
            element=[option.as_element() for option in selected],
            timeout=engine._remaining_ms(end),
        )


@contextmanager
def focused_element(engine: Any, *, end: float):
    """Yield the deepest currently focused DOM element across frames and closed shadow roots."""
    frame = engine.page.main_frame
    with ClosedRoots(engine.page, engine.test_id_attribute) as roots:
        while frame is not None:
            roots.prepare(frame, end=end)
            semantics.install(
                frame,
                timeout=engine._remaining_ms(end) / 1000,
                test_id_attribute=engine.test_id_attribute,
            )
            handle = _bounded_playwright(frame, "evaluate_handle", semantics.FOCUSED_ELEMENT, None, end=end)
            try:
                element = handle.as_element()
                if element is None:
                    break
                frame = _bounded_playwright(element, "content_frame", end=end)
                if frame is not None:
                    continue
                yield element
                return
            finally:
                dispose_handle(handle, end=end)
    yield None


def type_focused(engine: Any, value: str, *, replace: bool, end: float, element: Any = None) -> Any:
    """Type text into whichever editable or keyboard control currently holds focus."""
    with ExitStack() as handles:
        if element is None:
            element = handles.enter_context(focused_element(engine, end=end))
        kind = (
            _bounded_playwright(element, "evaluate", semantics.FOCUSED_INPUT, None, end=end)
            if element is not None else None
        )
        if kind is None:
            raise E2EError("ACTION_FAILED", "no writable field or keyboard control has focus")
        if kind == "editable":
            if replace:
                return element.fill(value, timeout=engine._remaining_ms(end))
            return element.type(value, timeout=engine._remaining_ms(end))
        if replace:
            return replace_keyboard_text(engine.page.keyboard, value, end=end)
        return dispatch_input(engine.page.keyboard, "type", value, end=end)


def click_control(engine: Any, element: Any, *, end: float, **options: Any) -> Any:
    """Click a checkbox/radio control, falling back to its visible stand-in <label>."""
    ensure_control_semantics(engine, semantics.ElementTarget(element), end=end)
    while True:
        stand_in = _bounded_playwright(element, "evaluate_handle", semantics.CHECK_LABEL, None, end=end)
        try:
            kind = _bounded_playwright(
                stand_in, "evaluate", "result => result === false ? 'wait' : result === null ? 'direct' : 'label'",
                None, end=end,
            )
            if kind == "label":
                label = _bounded_playwright(stand_in, "get_property", "label", end=end).as_element()
                try:
                    position = _bounded_playwright(stand_in, "evaluate", "result => result.position", None, end=end)
                    return label.click(position=position, timeout=engine._actionable_ms(end), **options)
                finally:
                    dispose_handle(label, end=end)
            if kind == "direct":
                return element.click(timeout=engine._actionable_ms(end), **options)
            if not _bounded_playwright(element, "evaluate", "el => el.isConnected", None, end=end):
                raise E2EError("NODE_STALE", "checkable element was detached before clicking")
        finally:
            dispose_handle(stand_in, end=end)
        remaining = end - time.monotonic()
        if remaining <= 0.02:
            raise E2EError("ACTION_FAILED", "the control and its labels did not become visible")
        time.sleep(min(0.05, remaining - 0.02))


def wait_checkable_enabled(engine: Any, element: Any, checked: bool, *, end: float) -> dict[str, Any] | None:
    """Wait until a checkable control is enabled and validate radio/mixed-checkbox transitions."""
    while True:
        state = _bounded_playwright(element, "evaluate", semantics.CHECK_STATE, None, end=end)
        if not state["connected"]:
            raise E2EError("NODE_STALE", "checkable target detached before clicking")
        if not state["checkable"]:
            raise E2EError("ACTION_FAILED", "target is not a checkbox, radio, switch or checkable option")
        current = state["checked"]
        if current == checked and not state["mixed"]:
            return None
        if not state["disabled"]:
            if not checked and state["type"] == "radio":
                raise E2EError("ACTION_FAILED", "choose another radio button to change a radio selection")
            if current == checked and state["type"] == "checkbox":
                raise E2EError("ACTION_FAILED", "clicking this mixed checkbox would reverse the requested state")
            return state
        remaining = end - time.monotonic()
        if remaining <= 0.02:
            raise E2EError("ACTION_FAILED", "checkable target did not become enabled")
        time.sleep(min(0.05, remaining - 0.02))


def confirm_checked_state(element: Any, checked: bool, *, end: float, control_type: str | None = None) -> None:
    """Poll after clicking a checkable control until its requested state takes effect."""
    first = True
    radio_hint = (
        "; a radio usually clears only when another radio in its group is selected"
        if not checked and control_type == "radio"
        else ""
    )
    while True:
        if time.monotonic() >= end:
            raise E2EError(
                "ACTION_MAY_HAVE_COMMITTED",
                f"control was clicked but the requested checked state was not confirmed{radio_hint}",
            )
        try:
            state = _bounded_playwright(element, "evaluate", semantics.CHECK_STATE, None, end=end)
            if not state["connected"]:
                if first:
                    return
                raise E2EError("ACTION_FAILED", "checkable element was replaced after clicking")
            if state["checkable"] and not state["mixed"] and state["checked"] == checked:
                return
        except StepTimeout:
            raise E2EError(
                "ACTION_MAY_HAVE_COMMITTED",
                f"control was clicked but the requested checked state was not confirmed{radio_hint}",
            ) from None
        except PlaywrightError as exc:
            if _DETACHED.search(str(exc).lower()):
                if first:
                    return
                raise E2EError("ACTION_FAILED", "checkable element was replaced after clicking") from None
            raise
        first = False
        time.sleep(max(0, min(0.05, end - time.monotonic())))


def set_checked(engine: Any, target: Any, checked: bool, *, end: float) -> None:
    """Set a checkbox, radio, or switch to ``checked`` using stand-in label clicks and state polling."""
    while True:
        try:
            with engine._element(target, end=end) as element:
                ensure_control_semantics(engine, semantics.ElementTarget(element), end=end)
                state = wait_checkable_enabled(engine, element, checked, end=end)
                if state is None:
                    return
                click_control(engine, element, end=end)
                confirm_checked_state(element, checked, end=end, control_type=state.get("type") or state.get("role"))
                return
        except E2EError as exc:
            if exc.code == "NODE_STALE" and end - time.monotonic() > 0.05:
                time.sleep(min(0.05, end - time.monotonic()))
                continue
            raise


def upload_files_to_target(
    engine: Any,
    target: Any,
    paths: Sequence[str | Path],
    *,
    end: float,
    enforce_roots: bool = True,
) -> Any:
    """Attach files directly to a file input (or its label), or click a trigger opening a file chooser."""
    files = engine._resolve_upload_files(paths, enforce_roots=enforce_roots) if paths else []
    file_input = target.evaluate_handle(semantics.FILE_INPUT, timeout=engine._remaining_ms(end))
    try:
        if element := file_input.as_element():
            return element.set_input_files(files, timeout=engine._remaining_ms(end))
    finally:
        file_input.dispose()
    clicked = False
    try:
        with engine.page.expect_file_chooser(timeout=engine._remaining_ms(end)) as chooser:
            target.click(timeout=engine._actionable_ms(end))
            clicked = True
        return chooser.value.set_files(files, timeout=engine._remaining_ms(end))
    except (PlaywrightError, StepTimeout):
        if clicked:
            raise E2EError(
                "ACTION_FAILED",
                "upload clicked the control but it opened no file chooser",
            ) from None
        raise

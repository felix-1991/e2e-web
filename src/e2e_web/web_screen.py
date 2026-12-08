"""Lazy, composable queries for a session's active document."""

from __future__ import annotations

from collections.abc import Callable
import json
import re
import time
from typing import TYPE_CHECKING, Any

from .browser_locators import ARIA_ROLE_ALIASES, glyph_tolerant_name, test_id_regex_selector, test_id_selector
from .errors import E2EError
from .locator_scope import FrameHop, Projection, Scope, document_root, project_document
from .web_gestures import (
    parse_point,
    perform_path_swipe,
    perform_point_tap,
    perform_viewport_swipe,
    scroll_until_locator_visible,
    validate_direction,
    validate_momentum,
    validate_swipe_duration,
)

if TYPE_CHECKING:
    from .browser import BrowserEngine
    from .session import WebSession
    from .web_locator import WebLocator

TextMatch = str | re.Pattern[str]


def selector_text(selector: str) -> str:
    if not isinstance(selector, str) or not selector.strip():
        raise E2EError("INVALID_ARGUMENT", "a locator requires a non-empty selector")
    return selector


def _validate_pattern(pattern: TextMatch) -> None:
    if not isinstance(pattern, str) and not (
        isinstance(pattern, re.Pattern) and isinstance(pattern.pattern, str)
    ):
        raise E2EError("INVALID_ARGUMENT", "a locator query requires text or a compiled text regex")
    if isinstance(pattern, re.Pattern) and pattern.flags & ~(re.I | re.M | re.S | re.U):
        raise E2EError("INVALID_ARGUMENT", "browser regexes support IGNORECASE, MULTILINE and DOTALL")


def _query_options(exact: bool, visible: bool) -> None:
    if type(exact) is not bool or type(visible) is not bool:
        raise E2EError("INVALID_ARGUMENT", "exact and visible must be booleans")


def _pattern_payload(value: TextMatch, exact: bool) -> dict[str, Any]:
    if isinstance(value, str):
        return {"value": value, "exact": exact}
    flags = "".join(letter for flag, letter in ((re.I, "i"), (re.M, "m"), (re.S, "s")) if value.flags & flag)
    return {"pattern": value.pattern, "flags": flags}


_CAPTURE_SELECTOR = re.compile(r"(?:^|>>\s*)\*(?:[a-zA-Z_-]+=|\s*$|\s*>>)")


class WebScreen:
    """Query the active page, a frame or the descendants of another locator."""

    def __init__(
        self,
        session: WebSession,
        scope: Scope = document_root,
        *,
        frames: tuple[FrameHop, ...] = (),
    ) -> None:
        self._session = session
        self._root = scope is document_root and not frames
        self._scope = scope
        self._frames = frames

    def _resolve(self, engine: BrowserEngine, *, end: float) -> Any:
        return self._resolve_document(engine, end=end)[0]

    def _resolve_document(self, engine: BrowserEngine, *, end: float) -> tuple[Any, Projection]:
        document = project_document(engine, self._frames, end=end)
        return self._scope(document), document

    def tree(self, *, timeout: float | None = None) -> str:
        """Return the session's current semantic tree, including observed frames."""
        if not self._root:
            raise E2EError("UNSUPPORTED_CAPABILITY", "tree() requires the session's root screen")
        observation = self._session.observe(timeout=timeout)
        sections = [observation.get("tree", "")]
        for frame in observation.get("frames", ()):
            sections.extend((f"Frame {frame['selector']}", frame["tree"]))
        return "\n".join(section for section in sections if section)

    def debug(self, *, timeout: float | None = None) -> str:
        """Print and return the session's current semantic tree for quick debugging."""
        if not self._root:
            raise E2EError("UNSUPPORTED_CAPABILITY", "debug() requires the session's root screen")
        rendered = self.tree(timeout=timeout)
        print(rendered)
        return rendered

    def pause(self) -> None:
        """Invoke the session's optional host debugging callback."""
        if not self._root:
            raise E2EError("INVALID_ARGUMENT", "pause() requires the session's root screen")
        self._session._pause()

    def tap_at(self, x_or_point: Any, y: float | None = None, *, timeout: float | None = None) -> None:
        """Click a viewport coordinate in CSS pixels."""
        x, y_coord = parse_point(x_or_point, y, label="tap_at")

        def perform(engine: BrowserEngine, left: float) -> None:
            perform_point_tap(engine, x, y_coord, double=False, end=time.monotonic() + left)

        self._session._deterministic("screen.tap_at", perform, timeout=timeout, trace_screen=True)

    def double_tap_at(self, x_or_point: Any, y: float | None = None, *, timeout: float | None = None) -> None:
        """Double-click a viewport coordinate in CSS pixels."""
        x, y_coord = parse_point(x_or_point, y, label="double_tap_at")

        def perform(engine: BrowserEngine, left: float) -> None:
            perform_point_tap(engine, x, y_coord, double=True, end=time.monotonic() + left)

        self._session._deterministic("screen.double_tap_at", perform, timeout=timeout, trace_screen=True)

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
        """Swipe the viewport by direction or drag along a ``(from_point, to_point)`` path."""
        has_path = from_point is not None or to_point is not None
        if has_path:
            if direction is not None:
                raise E2EError("INVALID_ARGUMENT", "swipe accepts either direction or from_point/to_point, not both")
            start = parse_point(from_point, label="swipe from_point")
            finish = parse_point(to_point, label="swipe to_point")
            duration_ms = validate_swipe_duration(duration)

            def perform_path(engine: BrowserEngine, left: float) -> None:
                perform_path_swipe(engine, start, finish, duration_ms=duration_ms, end=time.monotonic() + left)

            self._session._deterministic("screen.swipe", perform_path, timeout=timeout, trace_screen=True)
            return

        if duration is not None:
            raise E2EError("INVALID_ARGUMENT", "duration is only valid for path swipes with from_point and to_point")
        chosen_direction = validate_direction(direction)
        chosen_momentum = validate_momentum(momentum)

        def perform_dir(engine: BrowserEngine, left: float) -> None:
            perform_viewport_swipe(engine, chosen_direction, chosen_momentum, end=time.monotonic() + left)

        self._session._deterministic("screen.swipe", perform_dir, timeout=timeout, trace_screen=True)

    def scroll_until_visible(
        self,
        target: WebLocator,
        *,
        direction: str = "down",
        momentum: str = "slow",
        timeout: float = 30.0,
    ) -> None:
        """Scroll the viewport (or scoped container) until ``target`` becomes visible."""
        from .web_locator import WebLocator

        if not isinstance(target, WebLocator) or target._session is not self._session:
            raise E2EError("INVALID_ARGUMENT", "scroll_until_visible requires a WebLocator from the same session")
        chosen_direction = validate_direction(direction)
        chosen_momentum = validate_momentum(momentum)
        scoped_locator = isinstance(self, WebLocator)

        def perform(engine: BrowserEngine, left: float) -> None:
            end = time.monotonic() + left
            scroll_until_locator_visible(
                engine,
                target,
                scope_locator=self._resolve(engine, end=end) if scoped_locator else None,
                direction=chosen_direction,
                momentum=chosen_momentum,
                end=end,
            )

        self._session._deterministic("screen.scroll_until_visible", perform, timeout=timeout, trace_screen=True)

    def _query(
        self,
        build: Callable[[Projection, Any], Any],
        *,
        visible: bool = False,
        role: bool = False,
    ) -> WebLocator:
        from .web_locator import WebLocator

        def resolve(projection: Projection):
            locator = build(projection, self._scope(projection))
            if projection.frame_hidden and (visible or role):
                return locator.locator("css=:not(*)")
            if visible:
                if projection.engine.masked_vision:
                    return locator.locator("e2e-shown=")
                return locator.filter(visible=True)
            return locator

        return WebLocator(self._session, resolve, frames=self._frames)

    def locator(self, selector: str) -> WebLocator:
        selector = selector_text(selector)
        if _CAPTURE_SELECTOR.search(selector):
            raise E2EError("INVALID_LOCATOR", "capture selectors ('*') are not supported")
        return self._query(lambda _engine, scope: scope.locator(selector))

    def frame_locator(self, selector: str) -> WebScreen:
        selector = selector_text(selector)
        return WebScreen(self._session, frames=(*self._frames, FrameHop(self._scope, selector)))

    def get_by_role(
        self, role: str, name: TextMatch | None = None, *, exact: bool = True,
        visible: bool = False, checked: bool | None = None, disabled: bool | None = None,
        expanded: bool | None = None, pressed: bool | None = None,
        selected: bool | None = None, level: int | None = None,
    ) -> WebLocator:
        role = selector_text(role)
        _query_options(exact, visible)
        if name is not None:
            _validate_pattern(name)
        if isinstance(name, str):
            name = glyph_tolerant_name(name, exact)
        states = {
            "checked": checked,
            "disabled": disabled,
            "expanded": expanded,
            "pressed": pressed,
            "selected": selected,
            "level": level,
        }
        for flag_name in ("checked", "disabled", "expanded", "pressed", "selected"):
            flag_value = states[flag_name]
            if flag_value is not None and type(flag_value) is not bool:
                raise E2EError("INVALID_ARGUMENT", f"get_by_role {flag_name} must be a boolean")
        if level is not None and (type(level) is not int or not 1 <= level <= 6):
            raise E2EError("INVALID_ARGUMENT", "get_by_role level must be an integer from 1 to 6")

        def build(projection: Projection, scope: Any):
            roots = self._search_roots(projection.engine, scope)
            return roots.get_by_role(ARIA_ROLE_ALIASES.get(role, role), name=name, exact=exact, **states)

        return self._query(build, visible=visible, role=True)

    def get_by_label(self, text: TextMatch, *, exact: bool = True, visible: bool = False) -> WebLocator:
        _validate_pattern(text)
        _query_options(exact, visible)

        def build(projection: Projection, scope: Any):
            engine = projection.engine
            if engine.masked_vision and exact and isinstance(text, str):
                return scope.locator("e2e-label=" + json.dumps({"value": text}))
            return self._search_roots(engine, scope).get_by_label(text, exact=exact)

        return self._query(build, visible=visible)

    def get_by_text(self, text: TextMatch, *, exact: bool = True, visible: bool = False) -> WebLocator:
        return self._text_query("get_by_text", text, exact=exact, visible=visible)

    def get_by_placeholder(self, text: TextMatch, *, exact: bool = True, visible: bool = False) -> WebLocator:
        return self._text_query("get_by_placeholder", text, exact=exact, visible=visible)

    def get_by_test_id(self, value: TextMatch, *, visible: bool = False) -> WebLocator:
        _validate_pattern(value)
        _query_options(True, visible)

        def build(projection: Projection, scope: Any):
            engine = projection.engine
            if engine.masked_vision:
                return scope.locator("e2e-roots=" + json.dumps({"by": "test_id", **_pattern_payload(value, True)}))
            if isinstance(value, str):
                return scope.locator(test_id_selector(engine.test_id_attribute, value))
            return scope.locator(test_id_regex_selector(engine.test_id_attribute, value))

        return self._query(build, visible=visible)

    def get_by_display_value(self, value: TextMatch, *, exact: bool = True, visible: bool = False) -> WebLocator:
        _validate_pattern(value)
        _query_options(exact, visible)
        selector = "e2e-roots=" + json.dumps({"by": "display_value", **_pattern_payload(value, exact)})

        def build(projection: Projection, scope: Any):
            engine = projection.engine
            if not engine.masked_vision:
                from .cdp import register_selector_engine
                from .semantics import SELECTOR_ENGINES, install

                install(projection.frame, timeout=2.0, test_id_attribute=engine.test_id_attribute)
                try:
                    register_selector_engine(engine.page.context, "e2e-roots", SELECTOR_ENGINES["e2e-roots"])
                except E2EError:
                    raise E2EError("UNSUPPORTED_CAPABILITY", "display-value queries require selector engine support") from None
            return scope.locator(selector)

        return self._query(build, visible=visible)

    def _text_query(self, getter: str, text: TextMatch, *, exact: bool, visible: bool) -> WebLocator:
        _validate_pattern(text)
        _query_options(exact, visible)

        def build(projection: Projection, scope: Any):
            roots = self._search_roots(projection.engine, scope)
            return getattr(roots, getter)(text, exact=exact)

        return self._query(build, visible=visible)

    @staticmethod
    def _search_roots(engine: BrowserEngine, scope: Any):
        return scope.locator("e2e-roots=") if engine.masked_vision else scope

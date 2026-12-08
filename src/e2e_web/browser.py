"""Web-only engine over a borrowed synchronous Playwright Page."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary, WeakSet

from playwright.sync_api import Error as PlaywrightError

from . import semantics
from ._playwright import _bounded_playwright
from ._utils import digest
from .actions import press_sequence, validate_action
from .app_log import AppLog
from .browser_actions import (
    drag_elements,
    drag_points,
    perform_action,
    perform_visual_action,
    scroll_direction,
    scroll_find,
)
from .browser_elements import (
    _DETACHED,
    _ONE_TIME_CODE,
    _may_have_committed,
    fill_secret_control,
    infer_browser_type as _infer_browser_type,
    read_page_title,
    translate_playwright_error,
    validate_observation_config as _validate_observation_config,
)
from .browser_events import BrowserEventsMixin, _MAX_UPLOAD_FILES, _PAGE_OWNERS
from .browser_state import BrowserStateMixin, _ENV_SENTINEL
from .browser_forms import (
    click_control,
    confirm_checked_state,
    ensure_control_semantics,
    focused_element,
    poll_select_options,
    select_control,
    set_checked,
    type_focused,
    wait_checkable_enabled,
)
from .browser_locators import (
    build_relocation_descriptor,
    positioned_matches,
    record_action_anchors,
    resolve_frame_scope,
    resolve_semantic_target,
    resolve_target,
    semantic_matches,
    test_id_shape as _test_id_shape,
)
from .browser_network import validate_media, validate_permissions
from .browser_observation import observe_page
from .browser_vision import (
    capture_screenshot,
    capture_vision_token,
    element_at_point,
    locate_point_anchors,
    point_owner,
    record_point_anchor,
)
from .dialogs import DialogRegistration as _DialogRegistration
from .downloads import collect_downloads
from .errors import E2EError, ReplayStale, StepTimeout
from .image import MAX_SCREENSHOT_LONG_SIDE, downscale_png
from .protected_app import ProtectedApp
from .shadow import ClosedRoots
from .tabs import Tabs
from .types import DownloadedFile, ObservationConfig, Secret
from .url_policy import frame_on_site, navigation_url

class BrowserEngine(BrowserStateMixin, BrowserEventsMixin):
    """Do not own or change the caller's Page/context default timeout."""

    name = "playwright-web-v1"

    def __init__(
        self,
        page: Any,
        *,
        base_url: str | None = None,
        upload_roots: tuple[Path, ...] | None = None,
        observation: ObservationConfig | None = None,
        own_initial: bool = False,
        test_id_attribute: str = "data-testid",
        identify_tab: Any = None,
        initial_identity: Any = None,
        media: Mapping[str, str] | None = None,
        protected_app: ProtectedApp | None = None,
        init_scripts: list[str] | None = None,
        browser_type: str | None = None,
    ):
        self.test_id_attribute = test_id_attribute
        self.browser_type = _infer_browser_type(page, browser_type)
        self._configured_base_url: str | None = base_url
        self.base_url = base_url or page.url
        self.observation = _validate_observation_config(observation)
        self.masked_vision = False
        self.upload_roots = (
            tuple(Path(p).resolve() for p in upload_roots)
            if upload_roots is not None
            else (Path.cwd().resolve(),)
        )
        self._init_event_state(media=media, protected_app=protected_app, init_scripts=init_scripts)
        self._init_observation_state()
        self._tabs = Tabs(
            page,
            own_initial=own_initial,
            on_page=self._install_dialogs,
            on_active_changed=self._on_active_tab_changed,
            identify=identify_tab,
            initial_identity=initial_identity,
        )
        self._attach_context_listeners(self._tabs)
        if self._context_log_owner is page.context and page in self._dialog_pages:
            with suppress(Exception):
                page.remove_listener("dialog", self._on_dialog)
                for event, listener in self.app_log.listeners():
                    page.remove_listener(event, listener)

    def _init_event_state(
        self,
        *,
        media: Mapping[str, str] | None,
        protected_app: ProtectedApp | None,
        init_scripts: list[str] | None,
    ) -> None:
        self._dialog_policy: dict[str, Any] = {"action": "dismiss"}
        self._dialog_handlers: list[_DialogRegistration] = []
        self._latched_error: Exception | None = None
        self._dialogs: list[dict[str, Any]] = []
        self._downloads: list[dict[str, Any]] = []
        self._dialog_pages: WeakSet[Any] = WeakSet()
        self._context_log_owner: Any = None
        self._route_timeout_budget: Any = None
        self._announced_tabs: WeakKeyDictionary[Any, str] = WeakKeyDictionary()
        self._unannounced_tabs: WeakSet[Any] = WeakSet()
        self._navigation_versions: WeakKeyDictionary[Any, int] = WeakKeyDictionary()
        self._requested_viewport: dict[str, int] | None = None
        self._media: dict[str, str] = dict(media or {})
        self._protected_app: ProtectedApp | None = protected_app
        self._init_scripts: list[str] = list(init_scripts or ())
        self._routes: list[tuple[tuple[str, Any], Any, Any]] = []
        self._pending_response_bodies: set[asyncio.Task[bytes]] = set()
        self._own_navigation = 0
        self._creating_tab = False
        self._video: Any = None
        self._remote_download_cdp: Any = None
        self._navigation_aborts: list[dict[str, str | None]] = []
        self._download_counter = 0
        self._environment: Any = _ENV_SENTINEL
        self.app_log = AppLog()
        self.redact_observation = lambda value: value

    def _init_observation_state(self) -> None:
        self._observation_id: str | None = None
        self._observation_page: Any = None
        self._observation_url: str | None = None
        self._observation_navigation: int | None = None
        self._observation_truncated = True
        self._nodes: dict[str, dict[str, Any]] = {}
        self._scopes: dict[tuple[str, ...], tuple[Any, str]] = {}
        self._visual: dict[str, Any] | None = None
        self._recorded_pixels: str | None = None
        self._recorded_points: list[dict[str, Any]] | None = None

    def _current_viewport(self, *, end: float | None = None) -> dict[str, int]:
        size = self.page.viewport_size
        if size is not None:
            return size
        expression = "() => ({width: window.innerWidth, height: window.innerHeight})"
        if end is None:
            return self.page.evaluate(expression)
        return _bounded_playwright(self.page, "evaluate", expression, None, end=end)

    def wait_for_downloads(
        self,
        trigger: Callable[[], Any],
        *,
        count: int,
        directory: Path,
        timeout: float,
        remote_dir: str | None = None,
        remote_read: Any = None,
    ) -> list[DownloadedFile]:
        return collect_downloads(
            self,
            trigger,
            count=count,
            directory=directory,
            timeout=timeout,
            remote_dir=remote_dir,
            remote_read=remote_read,
            bounded_call=_bounded_playwright,
        )

    @property
    def page(self):
        return self._tabs.page

    @property
    def current_url(self) -> str:
        return self.page.url

    @property
    def active_tab(self) -> int:
        self._tabs.refresh()
        return self._tabs.active

    def resolve_navigation(self, value: str) -> str:
        base = self.base_url
        if not base or urlsplit(base).scheme not in {"http", "https"}:
            page_url = self.page.url
            if urlsplit(page_url).scheme in {"http", "https"}:
                base = page_url
        return navigation_url(value, base)

    @staticmethod
    def _semantic_matches(nodes, target, *, shape_only=False, relocating=False):
        return semantic_matches(nodes, target, shape_only=shape_only, relocating=relocating)

    @staticmethod
    def _positioned(matches, target):
        return positioned_matches(matches, target)

    def relocation_descriptor(self, ref: dict, observation: dict) -> dict | None:
        return build_relocation_descriptor(self, ref, observation)

    def relocate_ref(self, ref, observation, *, timeout):
        descriptor = self.relocation_descriptor(ref, observation)
        if descriptor is None:
            return None
        _, document = self._scopes[tuple(descriptor.get("frame", []))]
        try:
            return self.target(descriptor, timeout=timeout, expected_document=document)
        except PlaywrightError as exc:
            raise self.translate(exc) from None

    def _frame_scope(self, path, *, end, semantic=False, identities=None, check_visible=False):
        return resolve_frame_scope(
            self, path, end=end, semantic=semantic, identities=identities, check_visible=check_visible
        )

    def _prepare_closed_roots(self, scope, *, end):
        with ClosedRoots(self.page, self.test_id_attribute) as roots:
            roots.prepare(scope, end=end)

    def _semantic_target(self, scope, target, *, end, within, expected_document=None, fallback=False):
        return resolve_semantic_target(
            self,
            scope,
            target,
            end=end,
            within=within,
            expected_document=expected_document,
            fallback=fallback,
        )

    def target(self, descriptor: dict[str, Any], *, timeout: float = 3, within=None, expected_document=None):
        return resolve_target(self, descriptor, timeout=timeout, within=within, expected_document=expected_document)

    def observe(self, *, timeout: float, pixel_fallback: bool = False) -> dict[str, Any]:
        return observe_page(self, timeout=timeout, detached_re=_DETACHED, pixel_fallback=pixel_fallback)

    def record_action(self, action: dict) -> dict | None:
        return record_action_anchors(self, action)

    def _scroll_target(self, target, x, y, *, end, ratio=None, check_page=None):
        with self._element(target, end=end) as element:
            scroll_handle = element.evaluate_handle(semantics.SCROLLABLE_CONTAINER, {"x": x, "y": y})
            try:
                scroller = scroll_handle.as_element()
                self._element_wheel(scroller or element, x, y, end=end, ratio=ratio, check_page=check_page)
            finally:
                scroll_handle.dispose()

    def _scroll_find(self, action, *, end, check_page=None, container_target=None):
        return scroll_find(self, action, end=end, check_page=check_page, container_target=container_target)

    def _scroll_direction(self, action, *, end, container=None, check_page=None):
        return scroll_direction(self, action, end=end, container=container, check_page=check_page)

    @staticmethod
    def _remaining_ms(end: float) -> float:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise StepTimeout("STEP_TIMEOUT", "action deadline elapsed")
        return max(1, remaining * 1000)

    @classmethod
    def _actionable_ms(cls, end: float) -> float:
        remaining = cls._remaining_ms(end)
        return max(1, remaining - min(250, remaining / 4))

    @contextmanager
    def _element(self, target, *, end):
        if isinstance(target, semantics.ElementTarget):
            yield target.handle
            return
        handle = target.element_handle(timeout=self._remaining_ms(end))
        try:
            yield handle
        finally:
            handle.dispose()

    def _pin_replay_target(self, descriptor, *, timeout):
        end = time.monotonic() + timeout
        target = self.target(descriptor, timeout=timeout)
        if isinstance(target, semantics.ElementTarget):
            return target
        return semantics.ElementTarget(target.element_handle(timeout=self._remaining_ms(end)))

    def _select(self, target, value, *, end, check_page=None):
        return select_control(self, target, value, end=end, check_page=check_page)

    def _poll_select_options(self, target, choices, *, batch: bool, end: float, check_page):
        return poll_select_options(self, target, choices, batch=batch, end=end, check_page=check_page)

    @contextmanager
    def _focused_element(self, *, end):
        with focused_element(self, end=end) as element:
            yield element

    def _type_focused(self, value, *, replace, end, element=None):
        return type_focused(self, value, replace=replace, end=end, element=element)

    def _ensure_control_semantics(self, element, *, end):
        ensure_control_semantics(self, element, end=end)

    def _click_control(self, element, *, end, **options):
        return click_control(self, element, end=end, **options)

    def _set_checked(self, target, checked, *, end):
        return set_checked(self, target, checked, end=end)

    def _wait_checkable_enabled(self, element, checked: bool, *, end: float):
        return wait_checkable_enabled(self, element, checked, end=end)

    @staticmethod
    def _confirm_checked_state(element, checked: bool, *, end: float) -> None:
        confirm_checked_state(element, checked, end=end)

    def perform(self, action: dict[str, Any], *, timeout: float) -> Any:
        if not isinstance(action, dict) or action.get("op") != "press" or "times" not in action:
            return self._perform(action, timeout=timeout)
        end = time.monotonic() + timeout
        for press in press_sequence(validate_action(action)):
            self._perform(press, timeout=self._remaining_ms(end) / 1000)
        return None

    @contextmanager
    def _input_target(self, descriptor, *, timeout, resolved=None):
        end = time.monotonic() + timeout
        with ExitStack() as stack:
            try:
                if descriptor is None:
                    element = stack.enter_context(self._focused_element(end=end))
                else:
                    target = self.target(descriptor, timeout=timeout) if resolved is None else resolved
                    if resolved is None and isinstance(target, semantics.ElementTarget):
                        stack.callback(target.handle.dispose)
                    element = stack.enter_context(self._element(target, end=end))
                if element is not None and not element.evaluate(semantics.IN_ACTIVE_MODAL):
                    if descriptor is not None:
                        raise E2EError("NODE_STALE", "input target is behind a modal dialog")
                    element = None
                one_time_code = element is not None and element.evaluate(_ONE_TIME_CODE)
            except E2EError:
                raise
            except Exception as exc:
                raise self.translate(exc, deadline_passed=time.monotonic() >= end) from None
            yield (None if element is None else semantics.ElementTarget(element)), one_time_code

    def _perform(
        self,
        action: dict[str, Any],
        *,
        timeout: float,
        input_target=None,
        check_page=None,
        record_relative=False,
        destination_target=None,
    ) -> Any:
        return perform_action(
            self,
            action,
            timeout=timeout,
            input_target=input_target,
            check_page=check_page,
            record_relative=record_relative,
            destination_target=destination_target,
            may_have_committed=_may_have_committed,
        )

    def _drag_elements(self, source, destination, *, end):
        return drag_elements(self, source, destination, end=end)

    def screenshot(self, *, timeout: float, target: Any = None, clip: dict[str, float] | None = None) -> bytes:
        return capture_screenshot(self, timeout=timeout, target=target, clip=clip)

    def _vision_image(self, *, timeout: float) -> bytes:
        return downscale_png(self.screenshot(timeout=timeout), MAX_SCREENSHOT_LONG_SIDE)

    def capture_vision(self, *, timeout: float):
        return capture_vision_token(self, timeout=timeout)

    @contextmanager
    def _at_point(self, x, y, *, end):
        with element_at_point(self, x, y, end=end) as element:
            yield element

    def _pixel_signature(self, visual):
        return digest([visual["url"], visual["frame_urls"], visual["width"], visual["height"], visual["digest"]])

    def current_pixel_signature(self, *, timeout):
        self.capture_vision(timeout=timeout)
        return self._pixel_signature(self._visual)

    def replay_pixels(self, action, *, timeout):
        _, token = self.capture_vision(timeout=timeout)
        if not action.get("point_anchors") and self._pixel_signature(self._visual) != action["screenshot"]:
            self._visual = None
            raise ReplayStale("REPLAY_STALE", "recorded viewport pixels or URL changed")
        return dict(action, screenshot=token["id"])

    @contextmanager
    def _point_owner(self, point, *, end):
        with point_owner(self, point, end=end) as element:
            yield element

    def _record_point(self, point, *, end):
        return record_point_anchor(self, point, end=end)

    def _locate_points(self, anchors, visual, *, end, stack):
        return locate_point_anchors(self, anchors, visual, end=end, stack=stack)

    def _perform_visual(self, action, *, timeout, replay=False, record_relative=False):
        return perform_visual_action(self, action, timeout=timeout, replay=replay, record_relative=record_relative)

    def _drag_points(self, source, destination, *, moved=False, end, duration_ms=None):
        return drag_points(self, source, destination, moved=moved, end=end, duration_ms=duration_ms)

    def fill_secret(self, descriptor: dict[str, Any], secret: Secret, *, timeout: float, check_page=None, resolved=None) -> None:
        fill_secret_control(self, descriptor, secret, timeout=timeout, check_page=check_page, resolved=resolved)

    @staticmethod
    def translate(exc: Exception, *, deadline_passed: bool = False) -> E2EError:
        """Classify browser failures without persisting potentially sensitive messages."""
        return translate_playwright_error(exc, deadline_passed=deadline_passed)

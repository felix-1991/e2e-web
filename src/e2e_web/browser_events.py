"""Page event wiring, dialog/download handlers, rebinding, upload policy, and wheel helpers for BrowserEngine."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
import time
from typing import Any
from weakref import WeakKeyDictionary

from playwright.sync_api import Error as PlaywrightError

from . import semantics
from ._playwright import dispatch_input
from .browser_elements import _bounded_playwright
from .dialogs import dispatch_dialog, register_dialog_handler
from .errors import E2EError, StepTimeout
from .samples import SAMPLE_PREFIX, resolve_sample
from .tabs import Tabs
from .url_policy import frame_on_site

_MAX_UPLOAD_FILES = 20
_PAGE_OWNERS: WeakKeyDictionary[Any, Any] = WeakKeyDictionary()


class BrowserEventsMixin:
    """Page event listener management, rebinding, upload resolution, and wheel scrolling."""

    def _attach_context_listeners(self, tabs: Tabs) -> None:
        context = tabs.context
        if not tabs.own_initial or not callable(getattr(context, "on", None)):
            return
        if self._context_log_owner is context:
            return
        self._detach_context_listeners()
        for event, listener in self.app_log.context_listeners():
            context.on(event, listener)
        context.on("dialog", self._on_dialog)
        self._context_log_owner = context

    def _detach_context_listeners(self) -> None:
        context = getattr(self, "_context_log_owner", None)
        if context is None:
            return
        remove = getattr(context, "remove_listener", None)
        if callable(remove):
            for event, listener in self.app_log.context_listeners():
                with suppress(Exception):
                    remove(event, listener)
            with suppress(Exception):
                remove("dialog", self._on_dialog)
        self._context_log_owner = None

    def _on_active_tab_changed(self, page: Any) -> None:
        with suppress(Exception):
            self._apply_viewport()

    def detach_page(self, page: Any) -> None:
        if page in self._dialog_pages:
            page.remove_listener("dialog", self._on_dialog)
            page.remove_listener("download", self._on_download)
            page.remove_listener("popup", self._install_dialogs)
            page.remove_listener("framenavigated", self._on_navigation)
            for event, listener in self.app_log.listeners():
                page.remove_listener(event, listener)
            self._dialog_pages.discard(page)
            if _PAGE_OWNERS.get(page) is self:
                del _PAGE_OWNERS[page]

    def on_dialog(self, handler: Any) -> Callable[[], None]:
        """Register a stackable dialog handler (LIFO); returns an idempotent unsubscribe."""
        return register_dialog_handler(self._dialog_handlers, handler)

    def _latch_error(self, error: Exception) -> None:
        if self._latched_error is None:
            self._latched_error = error

    def throw_pending_error(self) -> None:
        """Raise once any error latched by an asynchronous page callback."""
        if self._latched_error is not None:
            error = self._latched_error
            self._latched_error = None
            raise error

    def detach_events(self) -> None:
        for task in tuple(self._pending_response_bodies):
            task.cancel()
        if self._remote_download_cdp is not None:
            with suppress(Exception):
                self._remote_download_cdp[1].detach()
            self._remote_download_cdp = None
        self.unroute_all()
        self._detach_context_listeners()
        self._tabs.detach()
        for page in tuple(self._dialog_pages):
            self.detach_page(page)

    def rebind(self, tabs: Tabs) -> None:
        """Invalidate references when a persistent browser returns new Playwright objects."""
        if tabs.context is not self._tabs.context:
            added = []
            try:
                for _, matcher, pw_handler in self._routes:
                    tabs.context.route(matcher, pw_handler)
                    added.append((matcher, pw_handler))
            except BaseException:
                for matcher, handler in added:
                    with suppress(Exception):
                        tabs.context.unroute(matcher, handler)
                tabs.detach()
                raise
        self._detach_context_listeners()
        self._tabs.detach()
        for page in tuple(self._dialog_pages):
            self.detach_page(page)
        self._navigation_versions.clear()
        self._nodes.clear()
        self._scopes.clear()
        self._observation_id = self._observation_page = self._observation_url = self._visual = None
        self._observation_navigation = None
        self._recorded_pixels = None
        self._recorded_points = None
        self._observation_truncated = True
        self._tabs = tabs
        self._attach_context_listeners(tabs)
        tabs.on_page = self._install_dialogs
        tabs.on_active_changed = self._on_active_tab_changed
        previous_creating = self._creating_tab
        self._creating_tab = True
        try:
            for page, _ in tabs.entries.values():
                self._install_dialogs(page)
        finally:
            self._creating_tab = previous_creating
        if self._video is not None:
            self._video.follow(self.page)

    def _install_dialogs(self, page: Any) -> None:
        if page is None or page in self._dialog_pages:
            return
        previous = _PAGE_OWNERS.get(page)
        if previous is not None and previous is not self:
            tabs = getattr(self, "_tabs", None)
            if tabs is None or page is tabs.initial or not tabs.own_initial:
                previous.detach_page(page)
                previous._tabs.exclude({page})
            else:
                return
        self._dialog_pages.add(page)
        _PAGE_OWNERS[page] = self
        context_attached = getattr(self, "_context_log_owner", None) is getattr(page, "context", None)
        if not context_attached:
            page.on("dialog", self._on_dialog)
            for event, listener in self.app_log.listeners():
                page.on(event, listener)
        page.on("download", self._on_download)
        page.on("popup", self._install_dialogs)
        page.on("framenavigated", self._on_navigation)
        if self._requested_viewport is not None:
            with suppress(Exception):
                if page.viewport_size != self._requested_viewport:
                    page.set_viewport_size(self._requested_viewport)
        if self._media:
            with suppress(Exception):
                page.emulate_media(**self._media)
        if not self._creating_tab and getattr(self, "_tabs", None) is not None and page is not self._tabs.initial:
            url = getattr(page, "url", "") or ""
            if url == "":
                self._unannounced_tabs.add(page)
            else:
                self._announced_tabs[page] = url
                self.app_log.record_tab_opened(url)

    def _on_navigation(self, frame: Any) -> None:
        self._navigation_versions[frame] = self._navigation_versions.get(frame, 0) + 1
        url = getattr(frame, "url", "") or ""
        page = getattr(frame, "page", None)
        is_main = getattr(frame, "parent_frame", None) is None
        if is_main and page is not None:
            if page in self._unannounced_tabs:
                if url == "":
                    return
                self._unannounced_tabs.discard(page)
                self.app_log.record_tab_opened(url)
                return
            if page in self._announced_tabs:
                initial_url = self._announced_tabs.pop(page)
                if url == initial_url:
                    return
            background = page is not self.page
            if not background and self._own_navigation > 0:
                return
            self.app_log.record_navigation(url, background=background)
        elif not is_main:
            self.app_log.record_navigation(url, frame_name=getattr(frame, "name", "") or "")

    def _replay_position(self):
        page = self.page
        return page, page.url, self._navigation_versions.get(page.main_frame, 0)

    def check_observed_page(self, observation_id: str) -> None:
        if (
            observation_id != self._observation_id
            or self._replay_position() != (self._observation_page, self._observation_url, self._observation_navigation)
        ):
            raise E2EError("NODE_STALE", "page changed since the last observation")

    def _visual_position(self):
        page = self.page
        return page, tuple((frame, frame.url, self._navigation_versions.get(frame, 0)) for frame in page.frames)

    def _replay_frame_positions(self):
        page = self.page
        return {
            frame: (frame.url, self._navigation_versions.get(frame, 0))
            for frame in page.frames
            if frame.parent_frame and frame_on_site(frame.url, self.app_site_url)
        }

    def _on_download(self, download: Any) -> None:
        self._downloads.append(
            {
                "suggested_filename": self.redact_observation(download.suggested_filename or "")[:256],
                "url": self.redact_observation(download.url or "")[:512],
            }
        )
        del self._downloads[:-5]

    def _on_dialog(self, dialog: Any) -> None:
        page = getattr(dialog, "page", None)
        if page is not None and _PAGE_OWNERS.get(page) not in (None, self):
            return
        dispatch_dialog(
            dialog,
            handlers=self._dialog_handlers,
            policy=self._dialog_policy,
            records=self._dialogs,
            redact=self.redact_observation,
            latch_error=self._latch_error,
        )

    def _resolve_upload_files(self, paths, *, enforce_roots: bool = True):
        if len(paths) > _MAX_UPLOAD_FILES:
            raise E2EError("INVALID_ARGUMENT", f"upload accepts at most {_MAX_UPLOAD_FILES} files per action")
        files = []
        for path in paths:
            if isinstance(path, str) and path.startswith(SAMPLE_PREFIX):
                sample = resolve_sample(path)
                if sample is None:
                    raise E2EError("INVALID_ARGUMENT", "unknown built-in upload sample")
                files.append(sample)
                continue
            raw_path = Path(path).expanduser()
            if enforce_roots and not raw_path.is_absolute() and self.upload_roots:
                candidates = [(root / raw_path).resolve() for root in self.upload_roots]
                file = next((c for c in candidates if c.is_file()), candidates[0])
            else:
                file = raw_path.resolve()
            if enforce_roots:
                root = next((r for r in self.upload_roots if file.is_relative_to(r)), None)
                if root is None:
                    raise E2EError("POLICY_DENIED", "upload path is outside the allowed upload roots")
                relative = file.relative_to(root)
                if any(part.startswith(".") for part in relative.parts if part not in {".", ".."}):
                    raise E2EError("POLICY_DENIED", "upload refuses hidden files and directories")
            if not file.is_file():
                raise E2EError("INVALID_ARGUMENT", f"upload path is not a readable file: {path}")
            files.append(file)
        return [str(file) for file in files]

    def _wheel_rendered(self, dx: float, dy: float, *, end: float) -> None:
        dispatch_input(self.page.mouse, "wheel", dx, dy, end=end)
        if end - time.monotonic() > 0.05:
            with suppress(PlaywrightError, StepTimeout):
                _bounded_playwright(self.page, "evaluate", semantics.NEXT_FRAME, None, end=min(end, time.monotonic() + 0.1))

    def _element_wheel(self, element, x, y, *, end, ratio=None, check_page=None):
        element.scroll_into_view_if_needed(timeout=self._actionable_ms(end))
        bounds = _bounded_playwright(element, "bounding_box", end=end)
        viewport = self._current_viewport(end=end)
        if not bounds:
            raise E2EError("ACTION_FAILED", "the scroll target has no visible box")
        left, top = max(0, bounds["x"]), max(0, bounds["y"])
        right = min(viewport["width"], bounds["x"] + bounds["width"])
        bottom = min(viewport["height"], bounds["y"] + bounds["height"])
        if right <= left or bottom <= top:
            raise E2EError("ACTION_FAILED", "the scroll target is outside the viewport")
        cx, cy = (left + right) / 2, (top + bottom) / 2
        blocked = False
        with suppress(PlaywrightError, StepTimeout):
            blocked = bool(_bounded_playwright(
                element,
                "evaluate",
                "(el, pt) => { const hit = el.getRootNode().elementFromPoint(pt.x, pt.y); "
                "if (!hit || hit === el || el.contains(hit) || hit.contains(el)) return false; "
                "for (const slot of el.querySelectorAll('slot')) { "
                "for (const assigned of slot.assignedElements({flatten: true})) { "
                "if (assigned === hit || assigned.contains(hit)) return false; } } "
                "for (let cur = hit; cur; cur = cur.assignedSlot || cur.parentElement || cur.getRootNode()?.host || null) "
                "{ if (cur === el) return false; } return true; }",
                {"x": cx, "y": cy},
                end=min(end, time.monotonic() + 0.25),
            ))
        if blocked:
            element.hover(timeout=self._actionable_ms(end))
        else:
            dispatch_input(self.page.mouse, "move", cx, cy, end=end)
        if check_page:
            check_page()
        if ratio is not None:
            x *= bounds["width"] * ratio
            y *= bounds["height"] * ratio
        self._wheel_rendered(x, y, end=end)

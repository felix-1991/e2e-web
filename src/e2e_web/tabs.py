"""Track the tab and descendants that belong to one Playwright session."""

from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit
from weakref import WeakKeyDictionary, WeakSet

from ._utils import digest
from .browser_elements import read_page_title
from .errors import E2EError


class BrowserTab:
    """Stable handle representing a single tab within a session."""

    def __init__(
        self,
        *,
        number: int,
        page: Any,
        tabs: Tabs,
        on_activate: Callable[[int], dict[str, Any]],
        on_close: Callable[[int], dict[str, Any]],
        on_title: Callable[[Any, float | None], str] | None = None,
        current_tabs: Callable[[], Tabs | None] | None = None,
    ):
        self.number = number
        self._lifetime = tabs.lifetime
        self._current_tabs = current_tabs or (lambda: tabs)
        self._on_activate = on_activate
        self._on_close = on_close
        self._on_title = on_title

    @property
    def is_active(self) -> bool:
        tabs = self._binding()
        return tabs is not None and tabs.active == self.number and self.number in tabs.entries

    @property
    def is_closed(self) -> bool:
        tabs = self._binding()
        return tabs is None or self.number not in tabs.entries

    def _binding(self) -> Tabs | None:
        tabs = self._current_tabs()
        if tabs is None or tabs.lifetime is not self._lifetime:
            return None
        tabs.refresh()
        return tabs

    def _require_binding(self) -> tuple[Tabs, Any]:
        tabs = self._binding()
        if tabs is None or self.number not in tabs.entries:
            raise E2EError("LOCATOR_NOT_FOUND", "tab is already closed")
        return tabs, tabs.entries[self.number][0]

    def url(self) -> str:
        """Return the tab's URL, falling back to its in-flight initial navigation URL."""
        tabs, page = self._require_binding()
        current = page.url
        if not current or current == "about:blank":
            pending = tabs.pending_url_for(page)
            if pending:
                return pending
        return current

    def title(self, *, timeout: float | None = None) -> str:
        _, page = self._require_binding()
        if self._on_title is not None:
            return self._on_title(page, timeout)
        return read_page_title(page, 30.0 if timeout is None else timeout)

    def activate(self) -> dict[str, Any]:
        tabs = self._binding()
        if tabs is None or self.number not in tabs.entries:
            raise E2EError("ACTION_FAILED", "tab is already closed")
        return self._on_activate(self.number)

    def close(self) -> dict[str, Any]:
        self._require_binding()
        return self._on_close(self.number)

    def __repr__(self) -> str:
        status = "closed" if self.is_closed else ("active" if self.is_active else "open")
        return f"BrowserTab(number={self.number}, status={status!r})"


class Tabs:
    def __init__(self, page, *, own_initial, on_page=None, on_active_changed=None, identify=None, initial_identity=None):
        self.context = page.context
        self.lifetime = object()
        self.initial = page
        self.own_initial = own_initial
        self.active = 1
        self.next_id = 2
        self.entries = {1: (page, None)}
        self._app_tabs: set[int] = set()
        self.recent = [1]
        self.on_page = on_page
        self.on_active_changed = on_active_changed
        self.identify = identify
        self.identities = {1: initial_identity} if initial_identity is not None else {}
        self.excluded = WeakSet(
            candidate for candidate in self.context.pages if not own_initial and candidate is not page
        )
        self._pending_urls: WeakKeyDictionary[Any, str] = WeakKeyDictionary()
        self._pending_listeners: WeakKeyDictionary[Any, tuple[Any, Any, Any]] = WeakKeyDictionary()
        self._context_listening = False
        if own_initial and callable(getattr(self.context, "on", None)):
            self.context.on("page", self._on_context_page)
            self._context_listening = True
        self._watch_pending_navigation(page)
        if on_page is not None:
            on_page(page)

    def _watch_pending_navigation(self, page: Any) -> None:
        if page in self._pending_listeners or not callable(getattr(page, "on", None)):
            return

        def on_request(request: Any) -> None:
            try:
                if request.is_navigation_request() and request.frame == page.main_frame:
                    if page.url in {"", "about:blank"} and request.url:
                        self._pending_urls[page] = request.url
            except Exception:
                pass

        def on_navigated(frame: Any) -> None:
            try:
                if frame == page.main_frame and frame.url not in {"", "about:blank"}:
                    self._pending_urls.pop(page, None)
            except Exception:
                pass

        def on_close(_closed: Any = None) -> None:
            if self.identify is not None:
                return
            try:
                was_active = self.entries.get(self.active, (None, None))[0] is page
                self.refresh()
                if was_active and self.entries and self.on_active_changed is not None:
                    self.on_active_changed(self.entries[self.active][0])
            except Exception:
                pass

        page.on("request", on_request)
        page.on("framenavigated", on_navigated)
        page.on("close", on_close)
        self._pending_listeners[page] = (on_request, on_navigated, on_close)

    def pending_url_for(self, page: Any) -> str | None:
        return self._pending_urls.get(page)

    def detach(self) -> None:
        if self._context_listening and callable(getattr(self.context, "remove_listener", None)):
            try:
                self.context.remove_listener("page", self._on_context_page)
            except Exception:
                pass
            self._context_listening = False
        for page, (on_request, on_navigated, on_close) in list(self._pending_listeners.items()):
            remove = getattr(page, "remove_listener", None)
            if callable(remove):
                try:
                    remove("request", on_request)
                    remove("framenavigated", on_navigated)
                    remove("close", on_close)
                except Exception:
                    pass
        self._pending_listeners.clear()

    def _on_context_page(self, page: Any) -> None:
        if page is None or page in self.excluded:
            return
        self._watch_pending_navigation(page)
        # Attach listeners immediately on owned contexts so rel=noopener tabs
        # never miss early dialogs, errors, or navigations.
        if self.on_page is not None:
            self.on_page(page)

    def adopt(self, page: Any, *, opener=None, from_app: bool = False) -> int:
        """Assign a stable number to a newly created tab, including blank pages."""
        if page in self.excluded or page.is_closed():
            raise E2EError("NODE_STALE", "the new tab is no longer available")
        known = next((number for number, (candidate, _) in self.entries.items() if page is candidate), None)
        if known is not None:
            return known
        number = self.next_id
        if self.identify is not None:
            self.identities[number] = self.identify(page)
        self.entries[number] = (page, opener)
        if from_app:
            self._app_tabs.add(number)
        self.next_id += 1
        self._watch_pending_navigation(page)
        if self.on_page is not None:
            self.on_page(page)
        return number

    def first_popup(self, first_new_tab: int) -> int | None:
        self.refresh()
        return next(
            (number for number in self.entries if number >= first_new_tab and number in self._app_tabs),
            None,
        )

    def active_identity(self):
        self.refresh()
        return self.identities.get(self.active)

    def exclude(self, pages) -> None:
        """Give a popup to its independent WebSession."""
        self.excluded.update(pages)
        self.refresh()

    def refresh(self) -> None:
        if self.identify is not None and not self.context.browser.is_connected():
            return  # A dead client handle is not a closed tab on the remote browser.
        known = {page: number for number, (page, _) in self.entries.items()}
        for page in self.context.pages:
            if page in known or page in self.excluded or page.is_closed():
                continue
            parent = page.opener()
            if parent is not None and parent in self.excluded:
                self.excluded.add(page)
                continue
            opener = known.get(parent)
            if opener is None and not self.own_initial:
                # In a borrowed context an unrelated page is the caller's, but a context
                # this session owns has no other author: a popup with rel=noopener is the app's.
                continue
            # Defer adopting a blank target="_blank" download tab until it commits a URL.
            if page.url == "":
                self._watch_pending_navigation(page)
                if self.on_page is not None:
                    self.on_page(page)
                continue
            known[page] = self.adopt(page, opener=opener, from_app=True)

        if self.identify is not None and not self.context.browser.is_connected():
            return
        removed = {
            number
            for number, (page, _) in self.entries.items()
            if page.is_closed() or page in self.excluded
        }
        if not removed:
            return
        openers = {number: opener for number, (_, opener) in self.entries.items()}
        self._app_tabs.difference_update(removed)
        for number in removed:
            del self.entries[number]
            self.identities.pop(number, None)
        self.recent = [number for number in self.recent if number in self.entries]
        for number, (page, opener) in self.entries.items():
            if opener in removed:
                self.entries[number] = page, self._surviving_opener(opener, openers)
        if self.active not in self.entries and self.entries:
            fallback = self._surviving_opener(openers.get(self.active), openers)
            self.active = (
                fallback
                if fallback in self.entries
                else self.recent[-1] if self.recent else next(iter(self.entries))
            )
            self._remember(self.active)
            if self.on_active_changed is not None:
                try:
                    self.on_active_changed(self.entries[self.active][0])
                except Exception:
                    pass

    def _surviving_opener(self, opener: int | None, openers: dict[int, int | None]) -> int | None:
        while opener is not None and opener not in self.entries:
            opener = openers.get(opener)
        return opener

    def _remember(self, number: int) -> None:
        if number in self.recent:
            self.recent.remove(number)
        self.recent.append(number)

    def reattach(self, initial, pages, deadline) -> Tabs:
        """Match live tabs by CDP target identity and preserve session-local numbering."""
        if self.identities.get(self.active) not in pages:
            raise E2EError("BROWSER_CONNECTION_FAILED", "active browser tab is unavailable after CDP reconnect")
        replacement = Tabs(
            initial,
            own_initial=self.own_initial,
            on_active_changed=self.on_active_changed,
            identify=self.identify,
        )
        replacement.lifetime = self.lifetime
        replacement.entries.clear()
        for number, (previous, opener) in self.entries.items():
            page = pages.get(self.identities.get(number))
            if page is None:
                continue
            deadline.remaining()
            if size := previous.viewport_size:
                page.set_viewport_size(size)
            replacement.entries[number] = page, opener
            replacement.identities[number] = self.identities[number]
            replacement._watch_pending_navigation(page)
        openers = {number: opener for number, (_, opener) in self.entries.items()}
        for number, (page, opener) in replacement.entries.items():
            replacement.entries[number] = page, replacement._surviving_opener(opener, openers)
        replacement.active, replacement.next_id = self.active, self.next_id
        replacement._app_tabs = self._app_tabs.intersection(replacement.entries)
        replacement.recent = [number for number in self.recent if number in replacement.entries]
        return replacement

    @property
    def page(self):
        entry = self.entries.get(self.active)
        if entry is None or entry[0].is_closed():
            self.refresh()
        return self.entries.get(self.active, (self.initial, None))[0]

    def fingerprint(self) -> str:
        """Bind each session-local tab number to its opener and full URL."""
        self.refresh()
        return digest(
            [self.active, [(number, opener, page.url) for number, (page, opener) in self.entries.items()]]
        )

    def wait_for_fingerprint(self, expected: str, timeout: float) -> bool:
        end = time.monotonic() + min(0.75, timeout)
        while self.fingerprint() != expected:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return False
            self.page.wait_for_timeout(min(25, remaining * 1000))
        return True

    def summary(self) -> dict[str, Any]:
        self.refresh()
        # Preserve the active tab and cap the metadata sent to the model.
        numbers = list(self.entries)[-20:]
        if self.active in self.entries and self.active not in numbers:
            numbers[0] = self.active
        tabs = []
        for number in numbers:
            page = self.entries[number][0]
            raw_url = page.url or self._pending_urls.get(page, "")
            tabs.append(dict(tab=number, url=self._display_url(raw_url)))
        return {"active_tab": self.active, "tabs": tabs, "tab_count": len(self.entries)}

    @staticmethod
    def _display_url(url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"}:
            return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))[:512]
        return "about:blank" if url == "about:blank" else f"{parts.scheme}:" if parts.scheme else ""

    def _get(self, number: int):
        self.refresh()
        if number not in self.entries:
            raise E2EError("LOCATOR_NOT_FOUND", "tab is no longer open in this session")
        return self.entries[number][0]

    def switch(self, number: int) -> None:
        self._get(number).bring_to_front()
        self.active = number
        self._remember(number)

    def close(self, number: int) -> None:
        page = self._get(number)
        if len(self.entries) <= 1:
            raise E2EError("POLICY_DENIED", "the last open tab cannot be closed")
        if page is self.initial and not self.own_initial:
            raise E2EError("POLICY_DENIED", "the caller owns the initial page")
        was_active = self.active == number
        page.close()
        self.refresh()
        if was_active and self.entries:
            self.page.bring_to_front()

    def close_owned_pages(self) -> None:
        self.refresh()
        for page, _ in reversed(tuple(self.entries.values())):
            if not page.is_closed():
                page.close()

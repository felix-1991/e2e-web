"""Download, popup adoption, and video recording session APIs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import tempfile
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from ._utils import digest, normalize
from .browser import BrowserEngine
from .errors import E2EError, StepTimeout
from .types import DownloadedFile, VideoSegment, VisionMode
from .video import ProviderVideo, VideoRecorder

if TYPE_CHECKING:
    from .session import WebSession


class SessionMediaMixin:
    """Download capture, independent popup sessions, and video recording for ``WebSession``."""

    def wait_for_download(
        self,
        trigger: Callable[[], Any],
        *,
        timeout: float | None = None,
        directory: str | Path | None = None,
        remote_dir: str | None = None,
        remote_read: Callable[[str, str], bytes] | None = None,
    ) -> DownloadedFile:
        """Run the trigger and save one completed download."""
        return self.wait_for_downloads(
            trigger, count=1, timeout=timeout, directory=directory, remote_dir=remote_dir, remote_read=remote_read,
        )[0]

    def wait_for_downloads(
        self,
        trigger: Callable[[], Any],
        *,
        count: int,
        timeout: float | None = None,
        directory: str | Path | None = None,
        remote_dir: str | None = None,
        remote_read: Callable[[str, str], bytes] | None = None,
    ) -> list[DownloadedFile]:
        """Save the first completed downloads in start order."""
        if remote_dir is None and remote_read is None:
            remote_dir, remote_read = self._remote_download
        if (remote_dir is None) != (remote_read is None) or (
            remote_dir is not None
            and (not isinstance(remote_dir, str) or not remote_dir.strip() or not callable(remote_read))
        ):
            raise E2EError("INVALID_ARGUMENT", "remote downloads require a directory and a remote_read callable")
        if directory is not None:
            target_dir = Path(directory).expanduser().resolve()
        elif self.artifacts_dir is not None:
            target_dir = self.artifacts_dir / "downloads"
        else:
            target_dir = Path(tempfile.mkdtemp(prefix="e2e-web-downloads-")).resolve()
        return self._with_browser_trigger(
            "wait_for_downloads",
            timeout,
            lambda engine, left: engine.wait_for_downloads(
                trigger, count=count, directory=target_dir, timeout=left, remote_dir=remote_dir, remote_read=remote_read,
            ),
        )

    def open_popup(
        self,
        instruction: str,
        params: dict | None = None,
        *,
        name: str,
        timeout: float | None = None,
        vision: VisionMode | None = None,
    ) -> WebSession:
        """Execute one action, then own a session on the resulting Playwright popup."""
        page = self.page
        if not isinstance(self.engine, BrowserEngine):
            raise E2EError("INVALID_ARGUMENT", "open_popup requires a Playwright session")
        if not isinstance(name, str) or not normalize(name):
            raise E2EError("INVALID_ARGUMENT", "popup session name must be nonempty text")
        deadline = self._deadline(self._operation_timeout(timeout))
        popup = None

        def close_popup() -> None:
            if popup is not None and not popup.is_closed():
                popup.close()

        try:
            with page.expect_popup(timeout=deadline.remaining() * 1000) as event:
                try:
                    self.agent.act_once(instruction, params, timeout=deadline.remaining(), vision=vision)
                except BaseException:
                    if event.is_done():
                        try:
                            popup = event.value
                        except Exception:
                            pass
                    raise
            popup = event.value
            popup.wait_for_load_state("domcontentloaded", timeout=deadline.remaining() * 1000)
            deadline.remaining()
            self._ensure_open()
            return self._adopt_popup_session(page, popup, name=name, close_popup=close_popup)
        except BaseException as exc:
            if popup is not None:
                try:
                    close_popup()
                except Exception:
                    pass
            if isinstance(exc, PlaywrightTimeout):
                raise StepTimeout("STEP_TIMEOUT", "popup did not open and load within the action timeout") from None
            raise

    def _adopt_popup_session(self, page: Any, popup: Any, *, name: str, close_popup: Callable[[], None]) -> WebSession:
        from .session import WebSession

        transferred = {popup}
        for candidate in page.context.pages:
            if candidate is not popup and candidate.opener() in transferred:
                transferred.add(candidate)
        ancestor: Any = self
        while ancestor is not None:
            ancestor.engine._tabs.exclude(transferred)
            for candidate in transferred:
                ancestor.engine.detach_page(candidate)
            ancestor = ancestor._popup_parent

        def release_popup() -> None:
            try:
                try:
                    child.engine._tabs.close_owned_pages()
                finally:
                    close_popup()
            finally:
                self._popups.remove(child)

        child = WebSession(
            BrowserEngine(
                popup,
                observation=self.engine.observation,
                upload_roots=self.engine.upload_roots,
                test_id_attribute=self.engine.test_id_attribute,
                media=self.engine._media,
            ),
            name=name,
            app_identity=self._identity["app"],
            project=self._identity["project"],
            executor=self.executor,
            judge=self.judge,
            agent=replace(self.config, vision=self._vision),
            cache=replace(self._cache_config, mode=self._mode, store=self._store),
            tools=tuple(self.tools.values()),
            cancellation=self.cancellation,
            secrets=tuple(self._ledger.secrets.values()),
            on_step=self._on_step,
            cleanup=release_popup,
            artifacts_dir=self.artifacts_dir / "popups" / digest(name) if self.artifacts_dir else None,
        )
        child._ledger, child._lock = self._ledger, self._lock
        child.engine._tabs.excluded.difference_update(transferred)
        child._popup_parent = self
        child.engine.masked_vision = self.engine.masked_vision
        self._popups.append(child)
        return child

    def start_video(
        self,
        directory: str | Path | None = None,
        *,
        name: str | None = None,
        retain_on_failure: bool = False,
        size: tuple[int, int] | None = None,
        quality: int | None = None,
        timeout: float | None = None,
    ) -> None:
        """Record the active tab with a new segment whenever the active page changes."""
        if type(retain_on_failure) is not bool:
            raise E2EError("INVALID_ARGUMENT", "retain_on_failure must be a bool")
        if self._ledger.has_secrets:
            raise E2EError("POLICY_DENIED", "video is unavailable while secrets are registered")
        if directory is None and self.artifacts_dir is None:
            raise E2EError("INVALID_ARGUMENT", "video requires a directory or artifacts_dir")
        root = Path(directory).resolve() if directory is not None else self.artifacts_dir / "video"

        def start(engine: BrowserEngine, left: float) -> None:
            if engine._video is not None:
                raise E2EError("INVALID_ARGUMENT", "this session already started a recording")
            recorder = VideoRecorder(
                root / uuid4().hex,
                retain_on_failure=retain_on_failure,
                size=size,
                quality=quality,
                name=name,
            )
            recorder.follow(engine.page, end=time.monotonic() + left)
            engine._video = recorder

        self._deterministic("start_video", start, timeout=timeout)

    start_recording = start_video

    def attach_provider_video(
        self,
        stop_recording: Callable[[float], Path | str | VideoSegment],
        *,
        retain_on_failure: bool = False,
    ) -> None:
        """Attach a provider-managed whole-session video recorder to this session."""
        if not callable(stop_recording):
            raise E2EError("INVALID_ARGUMENT", "stop_recording must be callable")
        if self._ledger.has_secrets:
            raise E2EError("POLICY_DENIED", "video is unavailable while secrets are registered")
        engine = self._require_browser("attach_provider_video")
        if engine._video is not None:
            raise E2EError("INVALID_ARGUMENT", "this session already started a recording")
        engine._video = ProviderVideo(stop_recording, retain_on_failure=retain_on_failure)

    def stop_video(self, *, timeout: float | None = None) -> tuple[VideoSegment, ...]:
        """Finalize the current recording and return the surviving segments."""
        def stop(engine: BrowserEngine, left: float) -> tuple[VideoSegment, ...]:
            return () if engine._video is None else engine._video.stop(end=time.monotonic() + left)

        return self._deterministic("stop_video", stop, timeout=timeout)

    stop_recording = stop_video

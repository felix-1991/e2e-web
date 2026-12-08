"""Optional Playwright screencasts and provider-managed recordings."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import time
from typing import Any, Callable

from playwright.sync_api import Error as PlaywrightError

from .browser import _bounded_playwright
from .errors import E2EError
from .types import VideoSegment

_MIN_DIMENSION = 1
_MAX_DIMENSION = 4096
_STEM_CLEAN = re.compile(r"[^A-Za-z0-9._-]+")


def _normalize_recording_stem(name: str | None) -> str:
    if name is None:
        return "video"
    if not isinstance(name, str) or not name.strip():
        raise E2EError("INVALID_ARGUMENT", "recording name must be a non-empty string")
    cleaned = _STEM_CLEAN.sub("-", name.strip()).strip("-.")
    if not cleaned:
        raise E2EError("INVALID_ARGUMENT", "recording name must contain letters or digits")
    return cleaned[:80]


def _infer_video_media_type(url: str) -> str:
    lower = url.split("?", 1)[0].split("#", 1)[0].lower()
    if lower.endswith(".webm"):
        return "video/webm"
    if lower.endswith(".mp4"):
        return "video/mp4"
    return "text/html"


def validate_screencast_options(
    size: tuple[int, int] | None = None,
    quality: int | None = None,
) -> tuple[dict[str, int] | None, int | None]:
    """Validate optional screencast size (width, height) and quality (0..100)."""
    normalized_size: dict[str, int] | None = None
    if size is not None:
        if (
            not isinstance(size, tuple)
            or len(size) != 2
            or any(type(dim) is not int or dim < _MIN_DIMENSION or dim > _MAX_DIMENSION for dim in size)
        ):
            raise E2EError(
                "INVALID_ARGUMENT",
                f"video_size must be a (width, height) tuple of ints in {_MIN_DIMENSION}..{_MAX_DIMENSION}",
            )
        normalized_size = {"width": size[0], "height": size[1]}
    if quality is not None:
        if type(quality) is not int or quality < 0 or quality > 100:
            raise E2EError("INVALID_ARGUMENT", "video_quality must be an int between 0 and 100")
    return normalized_size, quality


@dataclass
class _OpenSegment:
    page: Any
    cast: Any
    path: Path
    started_at: str
    framed: bool = False


class VideoRecorder:
    """Page-level Playwright screencast recorder, one segment per active tab."""

    def __init__(
        self,
        directory: Path,
        *,
        retain_on_failure: bool,
        size: tuple[int, int] | None = None,
        quality: int | None = None,
        name: str | None = None,
    ):
        self.directory = directory
        self.retain_on_failure = retain_on_failure
        self._size, self._quality = validate_screencast_options(size, quality)
        self._stem = _normalize_recording_stem(name)
        self.armed = True
        self._current: _OpenSegment | None = None
        self._next_part = 1
        self.segments: list[VideoSegment] = []
        self._lost_segment_error: E2EError | None = None

    @staticmethod
    def _measure_viewport(page: Any, *, end: float) -> dict[str, int] | None:
        size = getattr(page, "viewport_size", None)
        if size is not None:
            return size
        try:
            measured = _bounded_playwright(
                page,
                "evaluate",
                "() => ({ width: Math.max(1, Math.round(window.innerWidth || 0)), "
                "height: Math.max(1, Math.round(window.innerHeight || 0)) })",
                None,
                end=min(end, time.monotonic() + 1.0),
            )
            if isinstance(measured, dict) and measured.get("width", 0) > 0 and measured.get("height", 0) > 0:
                return {"width": int(measured["width"]), "height": int(measured["height"])}
        except Exception:
            pass
        return None

    def follow(self, page: Any, *, end: float | None = None) -> None:
        """Start a new screencast segment whenever the active page changes."""
        if not self.armed or (self._current is not None and self._current.page is page):
            return
        end = end if end is not None else time.monotonic() + 5
        self.pause(end=end)
        cast = getattr(page, "screencast", None)
        if cast is None:
            raise E2EError("UNSUPPORTED_CAPABILITY", "video requires a Playwright version with Page.screencast")
        self.directory.mkdir(parents=True, exist_ok=True)
        segment = _OpenSegment(
            page=page,
            cast=cast,
            path=self.directory / f"{self._next_part:03d}-{self._stem}.webm",
            started_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        )
        effective_size = self._size if self._size is not None else self._measure_viewport(page, end=end)
        self._next_part += 1
        _bounded_playwright(
            cast,
            "start",
            lambda _: setattr(segment, "framed", True),
            segment.path,
            effective_size,
            self._quality,
            None,
            end=end,
        )
        self._current = segment

    def pause(self, *, end: float | None = None) -> None:
        """Flush and finalize the currently open segment, if any."""
        segment = self._current
        if segment is None:
            return
        end = end if end is not None else time.monotonic() + 5
        self._wait_for_first_frame(segment, end=end)
        try:
            _bounded_playwright(segment.cast, "stop", end=end)
        except PlaywrightError:
            if not segment.page.is_closed() and not (segment.path.is_file() and segment.path.stat().st_size > 0):
                if self._lost_segment_error is None:
                    self._lost_segment_error = E2EError("ACTION_FAILED", "video segment could not be finalized")
        finally:
            self._current = None
        self._collect_segment_file(segment)

    @staticmethod
    def _wait_for_first_frame(segment: _OpenSegment, *, end: float) -> None:
        frame_end = min(end - 0.05, time.monotonic() + 1)
        while not segment.framed and not segment.page.is_closed():
            remaining = frame_end - time.monotonic()
            if remaining <= 0:
                break
            segment.page.wait_for_timeout(min(50, remaining * 1000))

    def _collect_segment_file(self, segment: _OpenSegment) -> None:
        if segment.path.is_file() and segment.path.stat().st_size > 0:
            self.segments.append(VideoSegment(segment.path, segment.started_at))
        elif segment.path.exists():
            segment.path.unlink()

    def stop(self, *, end: float | None = None) -> tuple[VideoSegment, ...]:
        """Disarm recording, flush the active segment, and return all saved segments."""
        self.armed = False
        self.pause(end=end)
        if self._lost_segment_error is not None:
            error = self._lost_segment_error
            self._lost_segment_error = None
            raise error
        return tuple(self.segments)

    def close(self, *, failed: bool) -> None:
        """Finalize recording and drop files on success when retain_on_failure is set."""
        self.stop()
        if self.retain_on_failure and not failed:
            for segment in self.segments:
                if segment.path is not None:
                    segment.path.unlink(missing_ok=True)


class ProviderVideo:
    """Adapter for whole-session recordings managed by a remote browser provider."""

    def __init__(
        self,
        stop_recording: Callable[[float], Path | str | VideoSegment],
        *,
        retain_on_failure: bool = False,
        started_at: str | None = None,
    ):
        self._stop_recording = stop_recording
        self.retain_on_failure = retain_on_failure
        self.started_at = started_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.armed = True
        self._stopped = False
        self.segments: list[VideoSegment] = []

    def follow(self, page: Any, *, end: float | None = None) -> None:
        """Provider recordings cover the whole remote browser regardless of tab switches."""
        return None

    def pause(self, *, end: float | None = None) -> None:
        return None

    def stop(self, *, end: float | None = None) -> tuple[VideoSegment, ...]:
        """Stop the provider recording once and normalize the returned file or link artifact."""
        if self._stopped:
            return tuple(self.segments)
        self.armed = False
        timeout = max(0.1, (end - time.monotonic()) if end is not None else 10.0)
        artifact = self._stop_recording(timeout)
        self._stopped = True
        if isinstance(artifact, VideoSegment):
            segment = artifact
        elif isinstance(artifact, Path):
            segment = VideoSegment(path=artifact, started_at=self.started_at)
        elif isinstance(artifact, str) and artifact.startswith(("http://", "https://")):
            segment = VideoSegment(
                path=None,
                started_at=self.started_at,
                url=artifact,
            )
        elif isinstance(artifact, dict) and isinstance(artifact.get("url"), str) and artifact["url"].startswith(("http://", "https://")):
            media_type = artifact.get("media_type") or artifact.get("mediaType") or _infer_video_media_type(artifact["url"])
            if not isinstance(media_type, str) or not media_type.strip():
                raise E2EError("ACTION_FAILED", "provider video media_type must be a non-empty string")
            segment = VideoSegment(
                path=None,
                started_at=self.started_at,
                url=artifact["url"],
                media_type=media_type,
            )
        elif isinstance(artifact, str) and artifact:
            segment = VideoSegment(path=Path(artifact), started_at=self.started_at)
        else:
            raise E2EError("ACTION_FAILED", "provider video stop returned an unsupported artifact")
        self.segments = [segment]
        return tuple(self.segments)

    def close(self, *, failed: bool) -> None:
        with suppress(Exception):
            self.stop()
        if self.retain_on_failure and not failed:
            for segment in self.segments:
                if segment.path is not None:
                    segment.path.unlink(missing_ok=True)

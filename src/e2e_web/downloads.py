"""Download collection, filename sanitization, remote transfer, and batch rollback."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Thread
import time
from typing import Any, Callable
import uuid

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from .errors import E2EError, StepTimeout
from .types import DownloadedFile

_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(name: str) -> str:
    """Restrict a suggested download filename to safe local path characters."""
    cleaned = _FILENAME_UNSAFE.sub("_", name or "").strip("._")[:64]
    return cleaned or "artifact"


def configure_remote_downloads(
    page: Any,
    remote_dir: str,
    cached_cdp: tuple[Any, Any] | None,
) -> tuple[Any, Any]:
    """Configure Chromium's remote download directory over CDP and return the cached session."""
    browser = page.context.browser
    if browser is None:
        raise E2EError("INVALID_STATE", "page has no browser for remote download directory")
    page_cdp = page.context.new_cdp_session(page)
    try:
        ctx_id = page_cdp.send("Target.getTargetInfo").get("targetInfo", {}).get("browserContextId")
    finally:
        with suppress(Exception):
            page_cdp.detach()

    if cached_cdp is not None and cached_cdp[0] is not browser:
        with suppress(Exception):
            cached_cdp[1].detach()
        cached_cdp = None
    if cached_cdp is None:
        cached_cdp = (browser, browser.new_browser_cdp_session())

    params: dict[str, Any] = {
        "behavior": "allowAndName",
        "downloadPath": remote_dir,
        "eventsEnabled": True,
    }
    if ctx_id:
        params["browserContextId"] = ctx_id
    cached_cdp[1].send("Browser.setDownloadBehavior", params)
    return cached_cdp


def read_remote_download(
    reader: Callable[[str, str], bytes],
    remote_path: str,
    suggested: str,
    *,
    remaining_seconds: float,
) -> bytes:
    """Run a caller-provided remote download reader in a daemon thread with deadline enforcement."""
    result: Queue[tuple[bool, Any]] = Queue(maxsize=1)

    def _worker() -> None:
        try:
            result.put((True, reader(remote_path, suggested)))
        except Exception as exc:
            result.put((False, exc))

    Thread(target=_worker, daemon=True).start()
    try:
        ok, data = result.get(timeout=remaining_seconds)
    except Empty:
        raise StepTimeout("STEP_TIMEOUT", "remote download read timed out") from None
    if not ok:
        if isinstance(data, E2EError):
            raise data
        raise E2EError("ACTION_FAILED", f"remote download read failed: {data}") from None
    if not isinstance(data, (bytes, bytearray)):
        raise E2EError("INVALID_ARGUMENT", "remote_read must return bytes")
    return bytes(data)


def _save_single_download(
    engine: Any,
    download: Any,
    *,
    directory: Path,
    end: float,
    remote_dir: str | None,
    remote_read: Callable[[str, str], bytes] | None,
    bounded_call: Callable[..., Any],
) -> DownloadedFile:
    engine._remaining_ms(end)
    suggested = download.suggested_filename or "download"
    temporary = directory / f".{uuid.uuid4().hex}.download"
    try:
        failure = bounded_call(download, "failure", end=end)
        if failure is not None:
            raise E2EError("ACTION_FAILED", f"download failed: {failure}")
        if remote_dir is not None and remote_read is not None:
            basename = Path(bounded_call(download, "path", end=end)).name
            remote_path = f"{remote_dir.rstrip('/')}/{basename}"
            data = read_remote_download(
                remote_read,
                remote_path,
                suggested,
                remaining_seconds=engine._remaining_ms(end) / 1000,
            )
            temporary.write_bytes(data)
        else:
            bounded_call(download, "save_as", temporary, end=end)

        while True:
            engine._remaining_ms(end)
            engine._download_counter += 1
            filename = f"{engine._download_counter:03d}-{sanitize_filename(suggested)}"
            destination = directory / filename
            try:
                destination.open("xb").close()
            except FileExistsError:
                continue
            saved = DownloadedFile(f"downloads/{filename}", destination, suggested)
            temporary.replace(destination)
            return saved
    finally:
        temporary.unlink(missing_ok=True)


def _rollback_downloads(
    saved_files: list[DownloadedFile],
    started: list[Any],
    *,
    bounded_call: Callable[..., Any],
) -> None:
    for item in saved_files:
        with suppress(OSError):
            item.absolute_path.unlink(missing_ok=True)
    cleanup_end = time.monotonic() + 0.1
    for download in started:
        with suppress(Exception):
            bounded_call(download, "cancel", end=cleanup_end)


def _wait_for_started_downloads(
    page: Any,
    started: list[Any],
    *,
    count: int,
    timeout: float,
    end: float,
    trigger_ms: int,
) -> None:
    while len(started) < count:
        remaining = end - time.monotonic()
        if remaining <= 0:
            label = "no download" if count == 1 else f"{len(started)} of {count} downloads"
            raise E2EError(
                "ACTION_FAILED",
                f"{label} started within {int(timeout * 1000)}ms; trigger returned after {trigger_ms}ms",
            )
        page.wait_for_timeout(min(50, max(1, remaining * 1000)))


def collect_downloads(
    engine: Any,
    trigger: Callable[[], Any],
    *,
    count: int,
    directory: Path,
    timeout: float,
    remote_dir: str | None,
    remote_read: Callable[[str, str], bytes] | None,
    bounded_call: Callable[..., Any],
) -> list[DownloadedFile]:
    """Run `trigger()` and atomically collect the first `count` completed downloads."""
    if not callable(trigger):
        raise E2EError("INVALID_ARGUMENT", "download trigger must be callable")
    if type(count) is not int or count < 1:
        raise E2EError("INVALID_ARGUMENT", "count must be a positive integer")
    end = time.monotonic() + timeout
    page = engine.page
    if remote_dir is not None and remote_read is not None:
        engine._remote_download_cdp = configure_remote_downloads(page, remote_dir, engine._remote_download_cdp)

    started: list[Any] = []
    saved_files: list[DownloadedFile] = []
    finished = False
    in_trigger = False

    def on_download(download: Any) -> None:
        if len(started) < count:
            started.append(download)

    page.on("download", on_download)
    try:
        trigger_start = time.monotonic()
        in_trigger = True
        trigger()
        in_trigger = False
        trigger_ms = int((time.monotonic() - trigger_start) * 1000)
        _wait_for_started_downloads(page, started, count=count, timeout=timeout, end=end, trigger_ms=trigger_ms)
        directory.mkdir(parents=True, exist_ok=True)
        for download in started:
            saved_files.append(
                _save_single_download(
                    engine, download, directory=directory, end=end,
                    remote_dir=remote_dir, remote_read=remote_read, bounded_call=bounded_call,
                )
            )
        engine.throw_pending_error()
        engine._remaining_ms(end)
        finished = True
        return saved_files
    except E2EError:
        raise
    except PlaywrightTimeout:
        if in_trigger:
            raise
        raise StepTimeout("STEP_TIMEOUT", "download did not finish within timeout") from None
    except Exception as exc:
        if in_trigger:
            raise
        raise engine.translate(exc) from None
    finally:
        with suppress(Exception):
            page.remove_listener("download", on_download)
        if not finished:
            _rollback_downloads(saved_files, started, bounded_call=bounded_call)

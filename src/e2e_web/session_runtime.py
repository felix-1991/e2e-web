"""Session bootstrap helpers, CDP read recovery, cache settlement, and close teardown."""

from __future__ import annotations

from collections.abc import Callable
import os
import time
from typing import Any

from jsonschema import Draft202012Validator

from ._utils import Deadline, digest
from .browser import BrowserEngine
from .cache import FileCacheStore, holds_same_flow
from .errors import E2EError
from .tools import RESERVED_TOOL_NAMES, tool_applies_to
from .types import AgentConfig, CacheConfig, Engine, Tool


def resolve_session_cache(cache_config: CacheConfig) -> tuple[str, Any]:
    """Resolve effective cache mode and store from ``CacheConfig`` and CI environment."""
    ci = os.getenv("CI", "").lower() not in {"", "0", "false"}
    mode = cache_config.mode or ("read-only" if ci else "read-write")
    if mode not in {"off", "read-only", "read-write"}:
        raise E2EError("INVALID_ARGUMENT", "invalid cache mode")
    if type(cache_config.attempt) is not int or cache_config.attempt < 0:
        raise E2EError("INVALID_ARGUMENT", "cache attempt must be a non-negative integer")
    if cache_config.strict:
        if mode == "off":
            raise E2EError("INVALID_ARGUMENT", "strict cache cannot be off")
        mode = "read-only"
    store = cache_config.store or FileCacheStore(cache_config.directory, writable=mode == "read-write")
    return mode, store


def build_session_identity(
    *,
    project: str,
    name: str,
    app_identity: str,
    engine: Engine,
    config: AgentConfig,
    ledger: Any,
) -> dict[str, Any]:
    """Build the cache-isolation identity dictionary for one ``WebSession``."""
    identity: dict[str, Any] = {
        "project": project,
        "test": name,
        "app": app_identity,
        "engine": engine.name,
        "agent": config.name,
        "context": digest(ledger.redact(config.context)),
        "policy": 27 if isinstance(engine, BrowserEngine) else 9,
    }
    if isinstance(engine, BrowserEngine) and engine.test_id_attribute != "data-testid":
        identity["test_id_attribute"] = engine.test_id_attribute
    if isinstance(engine, BrowserEngine) and engine.browser_type != "chromium":
        identity["browser"] = engine.browser_type
    return identity


def validate_session_tools(tools: tuple[Tool, ...], *, platform: str = "web") -> dict[str, Tool]:
    """Validate unique tool names and JSON schemas, keeping tools applicable to ``platform``."""
    mapped = {tool.name: tool for tool in tools}
    if len(mapped) != len(tools):
        raise E2EError("INVALID_ARGUMENT", "tool names must be unique")
    for tool in tools:
        if tool.name in RESERVED_TOOL_NAMES:
            raise E2EError("INVALID_ARGUMENT", f"tool name {tool.name!r} is reserved by the agent harness")
        Draft202012Validator.check_schema(tool.schema)
    return {name: tool for name, tool in mapped.items() if tool_applies_to(tool, platform)}


def read_browser_with_recovery(session: Any, deadline: Deadline, read: Callable[[float], Any]) -> Any:
    """Retry an idempotent read after CDP recovery or an active tab closing."""
    engine = session.engine if isinstance(session.engine, BrowserEngine) else None
    recovered = session._recover_browser(deadline)
    followed_tab = False
    while True:
        page = engine.page if engine is not None else None
        try:
            result = read(deadline.remaining())
        except Exception:
            if engine is not None:
                engine.throw_pending_error()
            if not session._browser_disconnected():
                if not followed_tab and _active_tab_closed(engine, page):
                    followed_tab = True
                    continue
                raise
        else:
            if not session._browser_disconnected():
                if not followed_tab and _active_tab_closed(engine, page):
                    followed_tab = True
                    continue
                return result
        if recovered:
            raise E2EError("BROWSER_CONNECTION_FAILED", "CDP disconnected again during a browser read") from None
        recovered = session._recover_browser(deadline)


def _active_tab_closed(engine: BrowserEngine | None, previous: Any) -> bool:
    return engine is not None and previous.is_closed() and engine.page is not previous


def pause_session(session: Any) -> None:
    """Let the host hold a root screen between SDK operations."""
    session._ensure_open()
    owner = session._budget_owner()
    if owner._on_pause is None:
        return
    if (owner._pausing or owner._poll_depth or session._lock.locked()
            or session._trigger_end is not None or owner._trigger_end is not None):
        raise E2EError("INVALID_ARGUMENT", "screen.pause cannot run within an active operation or pause")
    session._deadline(session.config.timeout).remaining()
    previous_end = owner._end
    started = time.monotonic()
    owner._pausing = True
    owner._end = None
    try:
        owner._on_pause(session)
    finally:
        owner._end = None if previous_end is None else previous_end + time.monotonic() - started
        owner._pausing = False
    session._deadline(session.config.timeout).remaining()


def settle_pending_cache(session: Any) -> None:
    """Commit confirmed trace recordings and evict unconfirmed entries at session close."""
    for pending in session._pending:
        row = pending["row"]
        row.cache["write"] = "read-only"
        if session._interrupted or session._mode != "read-write" or not session._store.writable:
            continue
        try:
            if not pending["confirmed"]:
                if pending.get("no_verdict"):
                    row.cache["write"] = "skipped-transient"
                else:
                    session._store.delete(pending["key"])
                    row.cache["write"] = "evicted" if pending["replayed"] else "unconfirmed"
            elif pending["replayed"]:
                row.cache["write"] = "kept"
            elif holds_same_flow(session._store.read(pending["key"]), pending["entry"]):
                row.cache["write"] = "no-change"
            else:
                session._store.write(pending["key"], pending["entry"])
                row.cache["write"] = "saved"
        except Exception:
            row.cache["write"] = "storage-error"


def close_session(session: Any) -> None:
    """Settle cache, flush artifacts, close owned popups/video/browser, and surface errors."""
    if session._closed:
        return
    session._ensure_open()
    if session._lock.locked():
        raise E2EError("CONCURRENT_OPERATION", "cannot close during an active step")
    session._closed = True
    latched_error: Exception | None = None
    if isinstance(session.engine, BrowserEngine):
        try:
            session.engine.throw_pending_error()
        except Exception as exc:
            latched_error = exc
    errors = _teardown_session_resources(session)
    soft_error = session._soft_failures.close()
    if errors:
        raise E2EError("CLEANUP_FAILED", "; ".join(errors))
    if latched_error is not None:
        raise latched_error
    if soft_error is not None and not session._context_failed and not session._interrupted:
        raise soft_error


def _teardown_session_resources(session: Any) -> list[str]:
    errors: list[str] = []
    try:
        for popup in reversed(tuple(session._popups)):
            popup._interrupted |= session._interrupted
            try:
                popup.close()
            except Exception:
                errors.append("popup session cleanup failed")
        settle_pending_cache(session)
        try:
            session._write_step_artifacts()
        except OSError:
            errors.append("could not write step artifacts")
    finally:
        if isinstance(session.engine, BrowserEngine):
            if session.engine._video is not None:
                try:
                    failed = session._context_failed or any(row.status == "failed" for row in session.steps)
                    session.engine._video.close(failed=failed)
                except Exception:
                    errors.append("browser video cleanup failed")
            try:
                session.engine.detach_events()
            except Exception:
                errors.append("page listener cleanup failed")
        if session._cleanup:
            try:
                session._cleanup()
            except Exception:
                errors.append("browser cleanup failed")
    return errors

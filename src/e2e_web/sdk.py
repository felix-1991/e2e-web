"""Browser lifetime helpers; no discovery, scheduler or test runner."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, suppress
from pathlib import Path
import threading
from typing import Any, Literal

from .browser import BrowserEngine
from .cdp import restore_cdp_binding
from .doctor import DoctorCheck, run_web_doctor
from .errors import E2EError
from .protected_app import normalize_base_url
from .sdk_cdp import (
    acquire_provider_lease,
    attach_session_hooks,
    connect_initial_cdp,
    connect_over_cdp,
    effective_reconnect_endpoint,
    launch_local_browser,
    open_persistent_context,
)
from .sdk_config import (
    UNSET_VIEWPORT,
    build_context_options,
    prepare_launch_options,
    prepare_session_config,
    validate_host_options,
    validate_persistent_constraints,
    validate_test_id_attribute,
)
from .sdk_connection import (
    acquire_session_context,
    build_session_engine,
    cleanup_failed_session_init,
    make_release_context_handler,
)
from .semantics import SELECTOR_ENGINES
from .session_state import SessionState, merge_state_secrets
from .session import WebSession
from .types import BrowserLease, ObservationConfig, Secret


class Web:
    """A browser host reusable across isolated sessions in any test framework."""

    def __init__(
        self,
        *,
        headless: bool | None = None,
        executable_path: str | None = None,
        browser_type: str = "chromium",
        cdp_url: str | Callable[[float], Any] | None = None,
        cdp_headers: dict[str, str] | None = None,
        test_id_attribute: str = "data-testid",
        chromium_sandbox: bool | None = None,
        launch_options: dict[str, Any] | None = None,
        launch_timeout: float | None = None,
        connect_timeout: float | None = None,
        provider: Callable[[], AbstractContextManager[str | tuple[str, Mapping[str, str]] | BrowserLease]] | None = None,
        provider_scope: Literal["host", "session"] = "host",
        reconnect_endpoint: str | Callable[[float], Any] | None = None,
    ):
        self._test_id_attribute = validate_host_options(
            browser_type=browser_type,
            test_id_attribute=test_id_attribute,
            chromium_sandbox=chromium_sandbox,
            launch_timeout=launch_timeout,
            connect_timeout=connect_timeout,
            cdp_url=cdp_url,
            cdp_headers=cdp_headers,
            provider=provider,
            provider_scope=provider_scope,
            reconnect_endpoint=reconnect_endpoint,
        )
        self._cdp_headers = dict(cdp_headers or {})
        self._provider = provider
        self._provider_scope = provider_scope
        self._reconnect_endpoint = reconnect_endpoint
        self._launch_timeout = launch_timeout
        self._connect_timeout = connect_timeout
        self._lease = ExitStack()
        self._host_lease: BrowserLease | None = None
        self._host_lease_headers: dict[str, str] = dict(self._cdp_headers)
        options = prepare_launch_options(
            browser_type=browser_type,
            cdp_url=cdp_url,
            provider=provider,
            headless=headless,
            executable_path=executable_path,
            chromium_sandbox=chromium_sandbox,
            launch_options=launch_options,
            launch_timeout=launch_timeout,
        )
        self._options = dict(browser_type=browser_type, cdp_url=cdp_url, launch_options=options)
        self._playwright = None
        self._browser = None
        self._sessions: list[WebSession] = []
        self._used_cdp_contexts: set[str] = set()
        self._owner = threading.get_ident()
        self._closed = False

    def __enter__(self) -> Web:
        self._start()
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if exc is not None:
            for session in self._sessions:
                session._context_failed = True
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    session._interrupted = True
        try:
            self.close()
        except Exception:
            if exc is None:
                raise
        return False

    def _reset_disconnected_browser(self) -> None:
        with suppress(Exception):
            self._browser.close()
        self._browser = None
        self._host_lease = None
        self._lease.close()
        try:
            self._playwright.stop()
        finally:
            self._playwright = None

    def _start(self) -> None:
        """Lazily acquire a browser, keeping Playwright on the calling thread."""
        if self._closed:
            raise E2EError("SESSION_CLOSED", "browser host is closed")
        if threading.get_ident() != self._owner:
            raise E2EError("CONCURRENT_OPERATION", "browser host belongs to another thread")
        if self._browser is not None:
            if self._browser.is_connected() or (self._reconnect_endpoint is not None and self._sessions):
                return
            if self._sessions:
                raise E2EError("BROWSER_CONNECTION_FAILED", "close disconnected sessions before starting a new session")
            self._reset_disconnected_browser()
        if self._playwright is not None:
            return
        self._boot_playwright()

    def _boot_playwright(self) -> None:
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            for name, source in SELECTOR_ENGINES.items():
                self._playwright.selectors.register(name, script=source, content_script=False)
            self._playwright.selectors.set_test_id_attribute(self._test_id_attribute)
            if self._provider is not None:
                if self._provider_scope == "host":
                    self._browser, self._host_lease, self._host_lease_headers = self._acquire_provider(self._lease)
            elif self._options["cdp_url"] is not None:
                if self._options["browser_type"] != "chromium":
                    raise E2EError("INVALID_ARGUMENT", "CDP requires chromium")
                self._browser = self._connect_initial_cdp(self._options["cdp_url"])
            else:
                self._browser = self._launch_local(getattr(self._playwright, self._options["browser_type"]))
        except BaseException:
            try:
                self._playwright.stop()
            finally:
                self._playwright = None
                self._lease.close()
            raise

    def _connect_initial_cdp(self, target: str | Callable[[float], Any]):
        return connect_initial_cdp(self, target)

    def _acquire_provider(self, resources: ExitStack) -> tuple[Any, BrowserLease | None, dict[str, str]]:
        return acquire_provider_lease(self, resources)

    def _launch_local(self, driver):
        return launch_local_browser(self, driver)

    def _connect_cdp(self, endpoint: str, timeout: float | None = None, headers: Mapping[str, str] | None = None):
        return connect_over_cdp(self, endpoint, timeout=timeout, headers=headers)

    def _restore_cdp(
        self,
        deadline,
        recorded_context: str,
        recorded_target: tuple[str | None, str | None],
        *,
        reconnect_endpoint: str | Callable[[float], Any] | None = None,
        default_headers: Mapping[str, str] | None = None,
    ):
        return restore_cdp_binding(
            connect_cdp=self._connect_cdp,
            selector_engines=SELECTOR_ENGINES,
            reconnect_endpoint=self._reconnect_endpoint if reconnect_endpoint is None else reconnect_endpoint,
            default_headers=self._host_lease_headers if default_headers is None else default_headers,
            deadline=deadline,
            recorded_context=recorded_context,
            recorded_target=recorded_target,
        )

    _validate_persistent_constraints = staticmethod(validate_persistent_constraints)
    _build_context_options = staticmethod(build_context_options)
    _cleanup_failed_session_init = staticmethod(cleanup_failed_session_init)

    def _open_persistent_context(self, browser: Any, *, track_host_reuse: bool) -> tuple[Any, str, list[Any]]:
        return open_persistent_context(self, browser, track_host_reuse=track_host_reuse)

    def _acquire_session_context(self, cfg: dict[str, Any], lease_stack: ExitStack, state: dict[str, Any]) -> dict[str, Any]:
        return acquire_session_context(self, cfg, lease_stack, state)

    def _effective_reconnect_endpoint(self, session_lease: BrowserLease | None):
        return effective_reconnect_endpoint(self, session_lease)

    def _attach_session_hooks(
        self,
        session: WebSession,
        *,
        cfg: dict[str, Any],
        acquired: dict[str, Any],
        state_box: dict[str, Any],
        engine: BrowserEngine,
    ) -> None:
        attach_session_hooks(self, session, cfg=cfg, acquired=acquired, state_box=state_box, engine=engine)

    def _build_session_engine(
        self,
        *,
        cfg: dict[str, Any],
        acquired: dict[str, Any],
        observation: ObservationConfig | None,
        upload_roots: tuple[str | Path, ...] | None,
    ) -> BrowserEngine:
        return build_session_engine(self, cfg=cfg, acquired=acquired, observation=observation, upload_roots=upload_roots)

    def _make_release_context(
        self,
        *,
        state_box: dict[str, Any],
        persistent: bool,
        engine: BrowserEngine,
        lease_stack: ExitStack,
        session_ref: list[WebSession],
    ) -> Callable[[], None]:
        return make_release_context_handler(
            self, state_box=state_box, persistent=persistent, engine=engine,
            lease_stack=lease_stack, session_ref=session_ref,
        )

    def _start_session_video(
        self,
        session: WebSession,
        *,
        video: str,
        video_dir: str | Path | None,
        video_size: tuple[int, int] | None,
        video_quality: int | None,
    ) -> None:
        if video == "off":
            return
        try:
            session.start_video(
                directory=video_dir,
                retain_on_failure=(video == "retain-on-failure"),
                size=video_size,
                quality=video_quality,
            )
        except BaseException:
            with suppress(Exception):
                session.close()
            raise

    def session(
        self,
        *,
        name: str,
        app_identity: str,
        base_url: str | None = None,
        context_options: dict[str, Any] | None = None,
        storage_state: Mapping[str, Any] | SessionState | None = None,
        init_scripts: str | Path | Mapping[str, Any] | Sequence[str | Path | Mapping[str, Any]] = (),
        observation: ObservationConfig | None = None,
        upload_roots: tuple[str | Path, ...] | None = None,
        headers: Mapping[str, str | Secret] | None = None,
        basic_auth: tuple[str, str | Secret] | None = None,
        credential_origins: Sequence[str] = (),
        user_agent: str | None = None,
        locale: str | None = None,
        timezone_id: str | None = None,
        color_scheme: str | None = None,
        reduced_motion: str | None = None,
        permissions: Sequence[str] | Mapping[str, str] = (),
        viewport: Any = UNSET_VIEWPORT,
        video: Literal["off", "on", "retain-on-failure"] = "off",
        video_size: tuple[int, int] | None = None,
        video_quality: int | None = None,
        video_dir: str | Path | None = None,
        remote_dir: str | None = None,
        remote_read: Callable[[str, str], bytes] | None = None,
        **options,
    ) -> WebSession:
        """Create an isolated session, or bind the dedicated context for persistent CDP."""
        if isinstance(storage_state, SessionState):
            storage_state, saved_secrets = storage_state._restore(app_identity)
            options["secrets"] = merge_state_secrets(saved_secrets, options.get("secrets", ()))
        cfg = prepare_session_config(
            browser_type=self._options["browser_type"], test_id_attribute=self._test_id_attribute,
            provider_scope=self._provider_scope, reconnect_endpoint=self._reconnect_endpoint,
            host_lease=self._host_lease, has_active_sessions=bool(self._sessions),
            base_url=base_url, context_options=context_options, storage_state=storage_state,
            init_scripts=init_scripts, headers=headers, basic_auth=basic_auth,
            credential_origins=credential_origins, user_agent=user_agent, locale=locale,
            timezone_id=timezone_id, color_scheme=color_scheme, reduced_motion=reduced_motion,
            permissions=permissions, viewport=viewport, video=video, video_size=video_size, video_quality=video_quality,
        )
        self._start()
        return self._open_session(
            cfg, name=name, app_identity=app_identity, observation=observation, upload_roots=upload_roots,
            video=video, video_dir=video_dir, video_size=video_size, video_quality=video_quality,
            remote_dir=remote_dir, remote_read=remote_read, options=options,
        )

    def _open_session(
        self,
        cfg: dict[str, Any],
        *,
        name: str,
        app_identity: str,
        observation: ObservationConfig | None,
        upload_roots: tuple[str | Path, ...] | None,
        video: str,
        video_dir: str | Path | None,
        video_size: tuple[int, int] | None,
        video_quality: int | None,
        remote_dir: str | None,
        remote_read: Callable[[str, str], bytes] | None,
        options: dict[str, Any],
    ) -> WebSession:
        lease_stack = ExitStack()
        init_state: dict[str, Any] = {"persistent": cfg["host_persistent"], "context": None, "page": None, "unroute": None}
        try:
            acquired = self._acquire_session_context(cfg, lease_stack, init_state)
            engine = self._build_session_engine(cfg=cfg, acquired=acquired, observation=observation, upload_roots=upload_roots)
            state_box: dict[str, Any] = {
                "browser": acquired["browser"], "context": acquired["context"], "unroute": init_state["unroute"],
            }
            session_ref: list[WebSession] = []
            release_context = self._make_release_context(
                state_box=state_box, persistent=acquired["persistent"], engine=engine,
                lease_stack=lease_stack, session_ref=session_ref,
            )
            session = WebSession(
                engine, name=name, app_identity=app_identity, cleanup=release_context,
                remote_dir=remote_dir, remote_read=remote_read, **options,
            )
            session_ref.append(session)
            self._attach_session_hooks(session, cfg=cfg, acquired=acquired, state_box=state_box, engine=engine)
            self._sessions.append(session)
            self._start_session_video(
                session, video=video, video_dir=video_dir, video_size=video_size, video_quality=video_quality,
            )
            return session
        except BaseException:
            self._cleanup_failed_session_init(init_state, lease_stack)
            raise

    def doctor(
        self,
        *,
        init_scripts: str | Path | Mapping[str, Any] | Sequence[str | Path | Mapping[str, Any]] = (),
        is_installed: Callable[[str], bool | None] | None = None,
    ) -> tuple[DoctorCheck, ...]:
        """Run pre-flight checks for init scripts and browser binary availability."""
        launch_options = self._options["launch_options"]
        return run_web_doctor(
            browser_type=self._options["browser_type"],
            cdp_url=self._options["cdp_url"],
            provider=self._provider,
            init_scripts=init_scripts,
            headless=bool(launch_options.get("headless", True)),
            executable_path=launch_options.get("executable_path"),
            is_installed=is_installed,
        )

    @staticmethod
    def attach(
        page: Any,
        *,
        name: str,
        app_identity: str,
        base_url: str | None = None,
        test_id_attribute: str = "data-testid",
        observation: ObservationConfig | None = None,
        upload_roots: tuple[str | Path, ...] | None = None,
        **options,
    ) -> WebSession:
        """Borrow a synchronous Page; session.close never closes caller resources."""
        validate_test_id_attribute(test_id_attribute)
        if not callable(getattr(page, "get_by_role", None)):
            raise E2EError("INVALID_ARGUMENT", "attach requires a synchronous Playwright Page")
        import inspect

        if inspect.iscoroutinefunction(getattr(page, "goto", None)):
            raise E2EError("INVALID_ARGUMENT", "native async Page is not supported by the synchronous SDK")
        engine = BrowserEngine(
            page,
            base_url=normalize_base_url(base_url),
            observation=observation,
            test_id_attribute=test_id_attribute,
            upload_roots=(tuple(Path(p) for p in upload_roots) if upload_roots is not None else None),
        )
        try:
            return WebSession(engine, name=name, app_identity=app_identity, **options)
        except BaseException:
            engine.detach_events()
            raise

    def close(self) -> None:
        """Close owned sessions and browser, releasing every resource even on errors."""
        if self._closed:
            return
        if threading.get_ident() != self._owner:
            raise E2EError("CONCURRENT_OPERATION", "close host on its creating thread")
        if any(s._lock.locked() for s in self._sessions):
            raise E2EError("CONCURRENT_OPERATION", "finish active session operations before closing host")
        self._closed = True
        errors = []
        try:
            for session in tuple(self._sessions):
                try:
                    session.close()
                except Exception:
                    errors.append("session cleanup failed")
        finally:
            try:
                if self._browser:
                    self._browser.close()
            except Exception:
                errors.append("browser cleanup failed")
            finally:
                try:
                    if self._playwright:
                        self._playwright.stop()
                finally:
                    self._lease.close()
        if errors:
            raise E2EError("CLEANUP_FAILED", "; ".join(errors))

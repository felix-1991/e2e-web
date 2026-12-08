"""Pre-flight environment diagnostics matching upstream `e2e doctor` web checks."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Literal

from .protected_app import read_init_script

DoctorStatus = Literal["pass", "warn", "fail", "skip"]


@dataclass(frozen=True)
class DoctorCheck:
    """One pre-flight diagnostic check reported by ``Web.doctor()``."""

    id: str
    status: DoctorStatus
    message: str


def _headless_shell_installed(executable: Path) -> bool:
    """Check whether Playwright's chromium headless shell sits beside the full build."""
    marker = f"{os.sep}chromium-"
    text = str(executable)
    idx = text.rfind(marker)
    if idx == -1:
        return False
    browsers_root = Path(text[:idx])
    revision = text[idx + len(marker) :].split(os.sep, 1)[0]
    if not revision:
        return False
    shell_root = browsers_root / f"chromium_headless_shell-{revision}"
    if not (shell_root / "INSTALLATION_COMPLETE").is_file():
        return False
    binary = "chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell"
    return any(entry.is_dir() and (entry / binary).is_file() for entry in shell_root.iterdir())


def _is_local_browser_installed(
    browser_type: str,
    *,
    headless: bool,
    executable_path: str | None,
    env: Mapping[str, str] | None = None,
) -> bool | None:
    if executable_path:
        return Path(executable_path).is_file()
    if env is not None and env.get("PLAYWRIGHT_BROWSERS_PATH") != os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return None
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            exe = Path(getattr(pw, browser_type).executable_path)
    except Exception:
        return False
    if not headless or browser_type != "chromium":
        return exe.is_file()
    return _headless_shell_installed(exe)


def _check_init_scripts(
    init_scripts: str | Path | Mapping[str, Any] | Sequence[str | Path | Mapping[str, Any]],
) -> list[DoctorCheck]:
    if not init_scripts:
        return []
    scripts = (
        (init_scripts,)
        if isinstance(init_scripts, (str, Path, Mapping))
        else tuple(init_scripts)
    )
    if not scripts:
        return []
    for script in scripts:
        try:
            read_init_script(script)
        except Exception as exc:
            return [DoctorCheck("init-scripts", "fail", str(exc))]
    noun = "script reads" if len(scripts) == 1 else "scripts read"
    return [DoctorCheck("init-scripts", "pass", f"{len(scripts)} {noun}")]


def run_web_doctor(
    *,
    browser_type: str,
    cdp_url: Any = None,
    provider: Any = None,
    init_scripts: str | Path | Mapping[str, Any] | Sequence[str | Path | Mapping[str, Any]] = (),
    headless: bool = True,
    executable_path: str | None = None,
    env: Mapping[str, str] | None = None,
    is_installed: Callable[[str], bool | None] | None = None,
) -> tuple[DoctorCheck, ...]:
    """Run pre-flight checks for init scripts and local browser binary availability."""
    checks = _check_init_scripts(init_scripts)
    if provider is not None:
        checks.append(DoctorCheck("browser", "skip", "browsers come from the configured provider"))
        return tuple(checks)
    if cdp_url is not None:
        checks.append(DoctorCheck("browser", "skip", "the browser is attached over CDP"))
        return tuple(checks)
    installed = (
        is_installed(browser_type)
        if is_installed is not None
        else _is_local_browser_installed(
            browser_type,
            headless=headless,
            executable_path=executable_path,
            env=env,
        )
    )
    if installed is True:
        checks.append(DoctorCheck("browser", "pass", f"{browser_type} is installed"))
    elif installed is False:
        checks.append(
            DoctorCheck(
                "browser",
                "warn",
                f"{browser_type} is not installed; run 'playwright install {browser_type}'",
            )
        )
    return tuple(checks)

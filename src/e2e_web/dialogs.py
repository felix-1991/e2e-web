"""Native browser dialog routing, handler stacking (LIFO), and error latching."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from typing import Any

from .errors import E2EError


class DialogRegistration:
    """Identity-tracked dialog handler entry so duplicate registrations unsubscribe independently."""

    __slots__ = ("handler",)

    def __init__(self, handler: Any) -> None:
        self.handler = handler


class DialogProxy:
    """Wrap a Playwright Dialog to verify that a user callback explicitly accepts or dismisses it."""

    def __init__(self, dialog: Any) -> None:
        self._dialog = dialog
        self.decided = False
        self.answered = False
        self.action = "handled"

    @property
    def type(self) -> str:
        return self._dialog.type

    @property
    def message(self) -> str:
        return self._dialog.message

    @property
    def default_value(self) -> str:
        return getattr(self._dialog, "default_value", "")

    @property
    def page(self) -> Any:
        return getattr(self._dialog, "page", None)

    def accept(self, prompt_text: str | None = None) -> None:
        self.decided = True
        self.action = "accept"
        if prompt_text is None:
            self._dialog.accept()
        else:
            self._dialog.accept(prompt_text)
        self.answered = True

    def dismiss(self) -> None:
        self.decided = True
        self.action = "dismiss"
        self._dialog.dismiss()
        self.answered = True


def register_dialog_handler(
    handlers: list[DialogRegistration],
    handler: Any,
) -> Callable[[], None]:
    """Validate and push a LIFO dialog handler, returning an idempotent unsubscribe callback."""
    if not (handler in ("accept", "dismiss") or callable(handler)):
        raise E2EError("INVALID_ARGUMENT", "dialog handler must be 'accept', 'dismiss', or callable")
    entry = DialogRegistration(handler)
    handlers.append(entry)
    active = True

    def unsubscribe() -> None:
        nonlocal active
        if not active:
            return
        active = False
        with suppress(ValueError):
            handlers.remove(entry)

    return unsubscribe


def _handle_shortcut_dialog(
    dialog: Any,
    handler: str,
    record: dict[str, Any],
    latch_error: Callable[[Exception], None],
) -> None:
    try:
        if handler == "accept":
            dialog.accept()
        else:
            dialog.dismiss()
        record["action"] = handler
    except Exception as exc:
        record["action"] = "unanswered"
        latch_error(E2EError("ACTION_FAILED", f"dialog handler failed: {exc}"))


def _handle_callable_dialog(
    dialog: Any,
    handler: Callable[[DialogProxy], Any],
    record: dict[str, Any],
    *,
    redact: Callable[[str], str],
    latch_error: Callable[[Exception], None],
) -> None:
    proxy = DialogProxy(dialog)
    try:
        handler(proxy)
        record["action"] = proxy.action
        if not proxy.decided:
            record["action"] = "unanswered"
            with suppress(Exception):
                dialog.dismiss()
            message = redact(dialog.message or "")[:200]
            latch_error(
                E2EError(
                    "ACTION_FAILED",
                    f"dialog handler returned without calling accept or dismiss for {dialog.type} dialog: {message}",
                )
            )
    except Exception as exc:
        record["action"] = "unanswered"
        latch_error(
            exc if isinstance(exc, E2EError) else E2EError("ACTION_FAILED", f"dialog handler failed: {exc}")
        )
        if not proxy.answered:
            with suppress(Exception):
                dialog.dismiss()


def dispatch_dialog(
    dialog: Any,
    *,
    handlers: list[DialogRegistration],
    policy: dict[str, Any],
    records: list[dict[str, Any]],
    redact: Callable[[str], str],
    latch_error: Callable[[Exception], None],
) -> None:
    """Route a browser native dialog to the newest registered handler or default agent policy."""
    message = redact(dialog.message or "")[:512]
    if handlers:
        handler = handlers[-1].handler
        record: dict[str, Any] = {"type": dialog.type, "message": message, "action": "handled"}
        if handler in ("accept", "dismiss"):
            _handle_shortcut_dialog(dialog, handler, record, latch_error)
        else:
            _handle_callable_dialog(dialog, handler, record, redact=redact, latch_error=latch_error)
    else:
        action = policy["action"]
        record = {"type": dialog.type, "message": message, "action": action}
        try:
            if action == "accept":
                dialog.accept(policy.get("text") if dialog.type == "prompt" else None)
            else:
                dialog.dismiss()
        except Exception:
            record["action"] = "unanswered"
    records.append(record)
    del records[:-5]

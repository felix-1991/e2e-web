"""Wait for tracked locator states with the assertion reader and poll history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .errors import AssertionFailed, E2EError
from .locator_expectations import LocatorMatch
from .poll_samples import SampleHistory, run_poll_loop

if TYPE_CHECKING:
    from .web_locator import WebLocator

_STATES = {
    "visible": ("to_be_visible", "visible", True),
    "hidden": ("to_be_visible", "visible", False),
    "attached": ("to_be_attached", "attached", True),
    "detached": ("to_be_attached", "attached", False),
}


def wait_for_locator(locator: WebLocator, state: str, *, timeout: float | None) -> None:
    if not isinstance(state, str) or state not in _STATES:
        allowed = ", ".join(sorted(_STATES))
        raise E2EError("INVALID_ARGUMENT", f"wait_for state must be one of {allowed}")
    matcher, flag, enabled = _STATES[state]
    condition = LocatorMatch.create(matcher, (), ignore_case=None, state_flags={flag: enabled})
    session = locator._session
    engine = session._require_browser("locator.wait_for")
    budget = session._operation_timeout(timeout, default=session.config.action_timeout)

    with session._step("locator.wait_for", f"Wait for locator to be {state}", budget) as (_, deadline):
        history = SampleHistory(f"wait_for({state})", redact=session._ledger.redact_cut)
        status = "failed"
        try:
            run_poll_loop(
                session,
                step_label="wait_for",
                expected_label=state,
                deadline=deadline,
                interval=None,
                negated=False,
                sample=lambda current: session._read_browser(
                    current, lambda left: locator._sample(condition, engine, left),
                ),
                history=history,
            )
            status = "passed"
        except AssertionFailed:
            raise E2EError(
                "LOCATOR_NOT_FOUND",
                f"locator did not become {state}",
                details={"state": state, "samples": history.detail()},
            ) from None
        finally:
            history.emit(session, status)
    session._confirm()

"""Shared act state, cached entry loading, and start-state matching for Agent replay."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._utils import digest, template
from .actions import VISUAL_OPS
from .agent_support import STALE_REASONS
from .browser import BrowserEngine
from .cache import opens_with_navigate, origin, replay_fields, route, same_route, valid_entry
from .errors import ReplayStale
from .samples import SAMPLE_PREFIX


@dataclass
class ActState:
    """Mutable state shared across cached replay, live execution, and trace recording."""

    instruction: str
    params: dict[str, Any]
    slots: dict[str, str]
    allowed_secrets: set[str]
    param_strings: set[str]
    single_action: bool
    vision: Any
    actions_limit: int
    model_limit: int
    step_timeout: float
    key: str
    provenance: dict[str, Any]
    redacted_provenance: dict[str, Any]
    key_context: dict[str, Any]
    row: Any
    deadline: Any
    before: dict[str, Any]
    browser: BrowserEngine | None
    start_position: Any
    start_frames: Any
    replayable_tab: bool
    complete_start: bool
    start_origin: str | None
    tab_states: list[str]
    track_tabs: bool
    cacheable: bool
    prefix_view: dict[str, Any]
    history: list[dict[str, Any]] = field(default_factory=list)
    recorded: list[dict[str, Any]] = field(default_factory=list)
    action_origins: list[str | None] = field(default_factory=list)
    action_routes: list[str | None] = field(default_factory=list)
    replay_events: dict[str, list[Any]] = field(default_factory=dict)
    settle_budget: float = 0.35
    last_op: str | None = None
    last_key: str | None = None
    keep_recording: bool = False
    consumed_replay: bool = False
    replayed_prefix: int = 0
    prefix_arrivals: list[dict[str, Any]] = field(default_factory=list)
    end_mismatch_heal: dict[str, Any] | None = None
    handoff_repaired: bool = False
    gap_recorded: bool = False
    gap_view: dict[str, Any] | None = None
    otp_gap_view: dict[str, Any] | None = None
    after_action: dict[str, Any] | None = None
    last_action_at: float | None = None
    summary: str = "action completed"

    def upload_is_bound(self, action: dict[str, Any]) -> bool:
        return self.browser is not None and all(
            path.startswith(SAMPLE_PREFIX) or path in self.param_strings for path in action["value"]
        )

    def action_route_identity(self, session: Any, url: str) -> str:
        safe_route = session._ledger.redact(route(url))
        return digest(template(safe_route, self.slots))


def check_rekeyed_strict_entry(session: Any, state: ActState) -> None:
    if not (session._cache_config.strict and hasattr(session._store, "entries")):
        return
    for old_key, old in session._store.entries():
        if (
            old_key != state.key
            and valid_entry(old, old_key, allow_legacy=True)
            and old["provenance"] == state.redacted_provenance
        ):
            earlier = replay_fields(old).get("keyedBy")
            changes = (
                sorted(
                    field_name
                    for field_name in earlier.keys() | state.key_context.keys()
                    if earlier.get(field_name) != state.key_context.get(field_name)
                )
                if earlier
                else []
            )
            detail = f" ({', '.join(changes)})" if changes else ""
            raise ReplayStale(
                "REPLAY_STALE",
                f"same step was recorded under a different context or cache policy{detail}; re-record it",
            )


def load_cached_entry(agent: Any, state: ActState) -> dict[str, Any] | None:
    """Read, validate, and expand template slots for a cached entry if replayable."""
    s = agent._s
    if s._mode == "off":
        return None
    if s._cache_config.attempt and not s._cache_config.strict:
        state.row.cache["reason"] = "retry"
        return None
    if not state.replayable_tab:
        return None
    store_error = False
    try:
        entry = replay_fields(s._store.read(state.key))
    except Exception:
        entry = None
        store_error = True
    if entry is not None and (not valid_entry(entry, state.key) or (state.browser and "action_routes" not in entry)):
        reason = "truncated-entry" if isinstance(entry, dict) and entry.get("truncated") is True else "invalid-entry"
        state.row.cache["reason"] = reason
        if s._cache_config.strict and reason in STALE_REASONS:
            raise ReplayStale("REPLAY_STALE", f"recording cannot be used ({reason})")
        entry = None
    if entry is None:
        if not store_error:
            check_rekeyed_strict_entry(s, state)
        return None
    if not state.complete_start:
        if s._cache_config.strict:
            raise ReplayStale("REPLAY_STALE", "starting observation is incomplete")
        state.row.cache["reason"] = "incomplete-observation"
        return None
    expanded = dict(entry)
    try:
        for field_name in ("start", "end", "appeared", "gone", "end_anchors", "gone_anchors", "actions"):
            if field_name in expanded:
                expanded[field_name] = template(expanded[field_name], state.slots, expand=True, strict=True)
    except ValueError:
        if s._cache_config.strict:
            raise ReplayStale("REPLAY_STALE", "recording contains an unresolved unique template slot") from None
        return None
    return expanded


def replay_start_matches(agent: Any, state: ActState, entry: dict[str, Any]) -> tuple[bool, bool, bool]:
    s = agent._s
    tabs = entry.get("tab_states")
    start_tab_matches = (
        bool(state.tab_states and state.tab_states[0] == tabs[0])
        if tabs
        else state.before.get("active_tab", 1) == 1
    )
    pixel_step = any(action["op"] in VISUAL_OPS for action in entry["actions"])
    if pixel_step and (not state.vision or not state.browser or not s._vision_allowed()):
        if s._cache_config.strict:
            raise ReplayStale(
                "REPLAY_STALE",
                "coordinate replay requires enabled vision and secure-field masking when secrets are registered",
            )
        start_tab_matches = False
    moved_first = opens_with_navigate(entry["actions"])
    source_independent = moved_first and (
        entry["start_origin"] == origin("about:blank") or entry["start_origin"] == entry.get("app_origin")
    )
    ok = (
        start_tab_matches
        and (source_independent or s._same_origin(entry["start_origin"], entry.get("app_origin"), state.start_origin))
        and (moved_first or same_route(state.before["url"], entry["start"]))
    )
    return ok, moved_first, source_independent

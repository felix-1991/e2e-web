"""Verified action recordings; this is not the Node trace-1 wire format."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit

from ._utils import canonical, digest
from .cache_anchors import (
    ALERT_ROLES,
    ANNOUNCEMENT_ROLES,
    COUNT_TEXT,
    VOLATILE_TEXT,
    StructuredDelta,
    StructuredMismatch,
    complete_view,
    delta,
    delta_evidenced as _delta_evidenced,
    describe_mismatch as _describe_mismatch,
    describe_structured_delta,
    end_baseline as _end_baseline,
    input_targets,
    lines,
    matches_end as _matches_end,
    only_fills,
    project_node_anchor,
    structured_delta_evidenced,
    structured_delta_mismatch,
)
from .cache_validation import GAP_REASONS, HASH, MAX_ANCHORS, MAX_BYTES, SCHEMA, replay_fields, valid_entry

PARAM = ":id"
_MINTED_SEGMENT = (
    re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I),
    re.compile(r"^[0-9a-f]{8,}$", re.I),
    re.compile(r"^\d+$"),
    re.compile(r"^(?=(?:[^\d]*\d){2})(?=.*[A-Za-z])[A-Za-z0-9_-]{12,}$"),
    re.compile(r"^[A-Za-z]+-\d{2,}$"),
    re.compile(r"\s"),
)
_MINTED_VALUE = _MINTED_SEGMENT + (
    re.compile(r"^(?=(?:[^\d]*\d){2})(?=.*[A-Za-z])[\w.~+/=:-]{12,}$"),
    re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"),
)
_FLOW_METADATA = frozenset({"summary", "end_wait_ms", "provenance", "keyedBy"})


def _minted(value: str, patterns=_MINTED_SEGMENT) -> bool:
    return value != "" and any(pattern.search(value) for pattern in patterns)


def _decode(segment: str) -> str:
    try:
        return unquote(segment)
    except Exception:
        return segment


def _decode_query(part: str) -> str:
    try:
        return unquote_plus(part)
    except Exception:
        return part


def route(url: str) -> str:
    """Compare the route separately from the hashed origin; minted values read as ``:id``."""
    parsed = urlsplit(url)
    if parsed.scheme and parsed.scheme not in {"http", "https"}:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.netloc else f"{parsed.scheme}:{parsed.path}"
    path, search, fragment = parsed.path, parsed.query, parsed.fragment
    if fragment.startswith("/"):
        path = fragment.split("?", 1)[0]
        search = "&".join(p for p in (search, fragment.partition("?")[2]) if p)
        fragment = ""

    def part(raw: str, *, query: bool = False) -> str:
        decoded = _decode_query(raw) if query else _decode(raw)
        if _minted(decoded, _MINTED_VALUE if query else _MINTED_SEGMENT):
            return PARAM
        separators = "%&=+#" if query else "%/?#"
        return "".join(f"%{ord(char):02X}" if char in separators else char for char in decoded)

    segments = [part(raw) for raw in path.split("/") if raw]
    terms = sorted(
        f"{part(k, query=True)}={part(v, query=True)}"
        for k, _, v in (term.partition("=") for term in search.split("&") if term)
    )
    return "/" + "/".join(segments) + ("?" + "&".join(terms) if terms else "")


def same_route(recorded: str, live: str) -> bool:
    """Whether two locations name the same screen."""
    return route(recorded) == route(live)


def origin(url: str) -> str:
    """Bind recordings to scheme, hostname and effective port without storing them."""
    parsed = urlsplit(url)
    default_ports = {"http": 80, "https": 443}
    port = parsed.port
    return digest([parsed.scheme, parsed.hostname, default_ports.get(parsed.scheme) if port is None else port])


def same_origin(
    recorded: str | None,
    recorded_app: str | None,
    live: str | None,
    live_app: str | None,
) -> bool:
    """Whether two origins are the same app, even on another deployment."""
    if recorded is None or live is None:
        return recorded == live
    if recorded_app and live_app and recorded == recorded_app:
        return live == live_app
    return recorded == live


def app_relative(url: str, app_origin: str) -> str:
    """A navigation on the app's own origin as a path, so it follows the app."""
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path.startswith("//")
        or origin(url) != app_origin
    ):
        return url
    without_fragment, has_fragment, fragment = url.partition("#")
    _, has_query, query = without_fragment.partition("?")
    return (parsed.path or "/") + has_query + query + has_fragment + fragment


def opens_with_navigate(actions: list[dict]) -> bool:
    """A recording that starts by navigating is not bound to the page it was recorded on."""
    first = next((action for action in actions if action["op"] not in {"tool", "resize_viewport"}), None)
    if not first or first["op"] != "navigate":
        return False
    url = first["url"]
    return url.startswith("/") or bool(urlsplit(url).scheme)


def _strip_gap_reasons(actions: Any) -> Any:
    if not isinstance(actions, list):
        return actions
    return [{"op": "gap"} if isinstance(item, dict) and item.get("op") == "gap" else item for item in actions]


def holds_same_flow(existing: Any, candidate: dict[str, Any]) -> bool:
    """Whether two cache entries record the same flow, ignoring volatile metadata."""
    if not isinstance(existing, dict):
        return False
    left = {key: value for key, value in existing.items() if key not in _FLOW_METADATA}
    right = {key: value for key, value in candidate.items() if key not in _FLOW_METADATA}
    if "actions" in left:
        left["actions"] = _strip_gap_reasons(left["actions"])
    if "actions" in right:
        right["actions"] = _strip_gap_reasons(right["actions"])
    return left == right


def end_baseline(screens: list[dict], end_route: str, before: dict) -> dict:
    return _end_baseline(screens, end_route, before, route_fn=route)


def delta_evidenced(baseline: dict, final: dict, targets=(), *, recorded=None, allow_echo: bool = False) -> bool:
    return _delta_evidenced(baseline, final, targets, recorded=recorded, allow_echo=allow_echo, route_fn=route)


def matches_end(entry: dict, before: dict, after: dict) -> bool:
    return _matches_end(entry, before, after, route_fn=route)


def describe_mismatch(entry: dict, before: dict, after: dict) -> str:
    return _describe_mismatch(entry, before, after, route_fn=route)


class FileCacheStore:
    """Atomic local cache, replaceable with an implementation of CacheStore."""

    def __init__(self, directory: str | Path, *, writable: bool = True):
        self.directory, self.writable = Path(directory).expanduser().resolve(), writable
        self._entries_cache: tuple[tuple[tuple[str, int], ...], list[tuple[str, dict[str, Any] | None]]] | None = None

    def _path(self, key: str) -> Path:
        if not HASH.fullmatch(key):
            raise ValueError("cache key must be a SHA-256 digest")
        return self.directory / f"{key}.json"

    def read(self, key: str) -> dict[str, Any] | None:
        try:
            with self._path(key).open("rb") as stream:
                wire = stream.read(MAX_BYTES + 1)
            if len(wire) > MAX_BYTES:
                return {"invalid": True}
            return json.loads(wire)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            return {"invalid": True}

    def write(self, key: str, entry: dict[str, Any]) -> None:
        if not self.writable:
            return
        wire = canonical(entry).encode()
        if len(wire) > MAX_BYTES:
            raise ValueError("cache entry exceeds 1 MiB")
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".trace-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(wire)
            os.replace(temporary, self._path(key))
            self._entries_cache = None
        finally:
            Path(temporary).unlink(missing_ok=True)

    def delete(self, key: str) -> None:
        if self.writable:
            self._path(key).unlink(missing_ok=True)
            self._entries_cache = None

    def entries(self):
        if not self.directory.exists():
            return ()
        files = sorted(
            (path for path in self.directory.glob("*.json") if HASH.fullmatch(path.stem)),
            key=lambda p: p.name,
        )
        fingerprint = []
        for path in files:
            try:
                fingerprint.append((path.stem, path.stat().st_mtime_ns))
            except OSError:
                continue
        stamp = tuple(fingerprint)
        if self._entries_cache is not None and self._entries_cache[0] == stamp:
            return tuple(self._entries_cache[1])
        loaded = [(stem, self.read(stem)) for stem, _ in stamp]
        self._entries_cache = (stamp, loaded)
        return tuple(loaded)


__all__ = [
    "ALERT_ROLES",
    "ANNOUNCEMENT_ROLES",
    "COUNT_TEXT",
    "GAP_REASONS",
    "HASH",
    "MAX_ANCHORS",
    "MAX_BYTES",
    "PARAM",
    "SCHEMA",
    "VOLATILE_TEXT",
    "FileCacheStore",
    "StructuredDelta",
    "StructuredMismatch",
    "app_relative",
    "complete_view",
    "delta",
    "delta_evidenced",
    "describe_mismatch",
    "describe_structured_delta",
    "end_baseline",
    "holds_same_flow",
    "input_targets",
    "lines",
    "matches_end",
    "only_fills",
    "opens_with_navigate",
    "origin",
    "project_node_anchor",
    "replay_fields",
    "route",
    "same_origin",
    "same_route",
    "structured_delta_evidenced",
    "structured_delta_mismatch",
    "valid_entry",
]

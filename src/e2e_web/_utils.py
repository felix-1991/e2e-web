"""JSON, redaction, timeout and input-template implementation helpers."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from typing import Any
from urllib.parse import quote, quote_plus

from ._redact import MIN_SECRET_LENGTH, Redactor
from .errors import E2EError, StepTimeout
from .types import Cancellation, Secret, Unique


def collect_param_refs(value: Any, allowed_secrets: set[str], param_strings: set[str]) -> None:
    if isinstance(value, Secret):
        allowed_secrets.add(value.name)
    elif isinstance(value, Unique):
        param_strings.add(value.value)
    elif isinstance(value, dict):
        for child in value.values():
            collect_param_refs(child, allowed_secrets, param_strings)
    elif isinstance(value, (list, tuple)):
        for child in value:
            collect_param_refs(child, allowed_secrets, param_strings)
    elif isinstance(value, str):
        param_strings.add(value)


def canonical(value: Any) -> str:
    """Encode only finite JSON values, with stable object ordering."""
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise E2EError("INVALID_ARGUMENT", "expected finite JSON data") from exc


def digest(value: Any) -> str:
    """Hash canonical JSON for identity and observation comparisons."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def normalize(value: str) -> str:
    """Normalize instruction identity without changing internal whitespace."""
    return unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n")).strip()


def positive(value: float, label: str) -> float:
    """Require finite positive durations and configuration limits."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise E2EError("INVALID_ARGUMENT", f"{label} must be finite and positive")
    return value


_CONTROL_SEQUENCE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)|"
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)


def clean_diagnostic(text: str) -> str:
    """Strip terminal control sequences while preserving tabs and newlines."""
    return _CONTROL_SEQUENCE.sub("", text)


def truncate_utf8(text: str, limit: int) -> str:
    """Cut at a character boundary instead of splitting a multi-byte sequence."""
    encoded = text.encode()
    if len(encoded) <= limit:
        return text
    return encoded[:max(0, limit)].decode("utf-8", "ignore")


# Headroom reserved for the instruction, the prompt markup and a repair section.
INSTRUCTION_RESERVE = 4096
MIN_OBSERVATION_BYTES = 1024
IMAGE_TILE_PX = 28


def image_patch_tokens(width: int, height: int) -> int:
    """Conservative token bound for one image, as tile-based vision encoders bill it."""
    return max(1, -(-max(1, width) // IMAGE_TILE_PX)) * max(1, -(-max(1, height) // IMAGE_TILE_PX))


def png_size(header: bytes) -> tuple[int, int]:
    """The pixel size of a PNG, from its fixed-layout header."""
    if len(header) < 24 or not header.startswith(b"\x89PNG\r\n\x1a\n") or header[12:16] != b"IHDR":
        raise E2EError("INVALID_ARGUMENT", "input budgeting requires a PNG screenshot")
    return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")


def trim_observation(view: dict, budget: int) -> dict:
    """Trim one observation to a byte budget, keeping the node ids a reference needs.

    A clipped view is marked truncated, so nothing can read an absence out of it.
    """
    if len(canonical(view).encode()) <= budget:
        return view
    trimmed = dict(view, truncated=True, tree="")
    trimmed["frames"] = [frame for frame in view.get("frames") or () if frame.get("tree") == "<frame unavailable>"]
    trimmed["nodes"] = []
    if len(canonical(trimmed).encode()) > budget:
        raise E2EError("STEP_BUDGET_EXHAUSTED", "request metadata exceeds the model input budget")
    kept = []
    for node in view.get("nodes") or ():
        kept.append(node)
        if len(canonical(dict(trimmed, nodes=kept)).encode()) > budget:
            kept.pop()
            break
    trimmed["nodes"] = kept
    tree = view.get("tree") or ""
    room = budget - len(canonical(trimmed).encode()) - 16
    if tree and room > 32:
        prefix = truncate_utf8(tree, room)
        while len(canonical(prefix).encode()) - 2 > room:
            prefix = prefix[:len(prefix) // 2]
        trimmed["tree"] = prefix
    return trimmed


def bound_output(value: Any, *, max_lines: int, max_bytes: int) -> Any:
    """Keep one tool result a receipt, so it cannot multiply by every later turn."""
    text = value if isinstance(value, str) else canonical(value)
    lines = text.splitlines()
    size = len(text.encode())
    if len(lines) <= max_lines and size <= max_bytes:
        return value
    notice = f"\n[tool output truncated: showing a bounded part of {len(lines)} line(s), {size} byte(s)]"
    body = truncate_utf8("\n".join(lines[:max_lines]), max_bytes - len(notice.encode()))
    if isinstance(value, str):
        return body + notice

    # JSON escapes in the preview are escaped again inside its string wrapper.
    # Measure the actual envelope before choosing how much of the preview fits.
    low, high = 0, len(body)
    while low < high:
        end = (low + high + 1) // 2
        preview = {"truncated": True, "text": body[:end] + notice}
        if len(canonical(preview).encode()) <= max_bytes:
            low = end
        else:
            high = end - 1
    return {"truncated": True, "text": body[:low] + notice}


class Deadline:
    """One remaining budget for observations, model calls and actions."""

    def __init__(self, seconds: float, cancellation: Cancellation, session_end: float | None = None):
        self.end = min(time.monotonic() + positive(seconds, "timeout"), session_end or float("inf"))
        self.cancellation = cancellation

    def remaining(self) -> float:
        """Fail before an operation starts if its deadline or cancellation fired."""
        self.check_cancelled()
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            raise StepTimeout("STEP_TIMEOUT", "operation deadline elapsed")
        return remaining

    def check_cancelled(self) -> None:
        if self.cancellation.event.is_set():
            raise E2EError("CANCELLED", "session cancelled")


class Ledger:
    """Keep secret values outside executor requests and persistent SDK artifacts."""

    def __init__(self):
        self.secrets: dict[str, Secret] = {}
        self._redactions: dict[str, str] = {}
        self._retired_secrets: list[tuple[str, str]] = []
        self._compiled = None

    def register(self, secret: Secret) -> None:
        """Register a secret; rotating a secret's value retains prior values for redaction."""
        if not all(isinstance(part, str) and part for part in (secret.name, secret.value, secret.purpose)):
            raise E2EError("INVALID_ARGUMENT", "secret name, value and purpose must be nonempty text")
        if len(secret.value) < MIN_SECRET_LENGTH:
            raise E2EError("INVALID_ARGUMENT", f"secret values must have at least {MIN_SECRET_LENGTH} characters")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", secret.name):
            raise E2EError("INVALID_ARGUMENT", "secret name must contain letters, digits, dots, underscores or hyphens")
        previous = self.secrets.get(secret.name)
        if previous is not None and previous.value != secret.value:
            self._retired_secrets.append((previous.value, f"<secret:{previous.name}>"))
        self.secrets[secret.name] = secret
        self._compiled = None

    def register_redaction(self, value: str, label: str = "credential") -> None:
        """Register derived sensitive values (e.g. Basic auth tokens) for redaction."""
        if isinstance(value, str) and value and value not in self._redactions:
            self._redactions[value] = f"<secret:{label}>"
            self._compiled = None

    @property
    def has_secrets(self) -> bool:
        return bool(self.secrets or self._redactions)

    def redact(self, value: Any, *, cut=False, fragments=False) -> Any:
        """Redact strings recursively, including dictionary keys."""
        if isinstance(value, str):
            if not self.has_secrets:
                return value
            if self._compiled is None:
                pairs = [(secret.value, f"<secret:{secret.name}>") for secret in self.secrets.values()]
                pairs.extend(self._retired_secrets)
                self._compiled = Redactor(pairs + list(self._redactions.items()))
            return self._compiled.redact(value, cut=cut, fragments=fragments)
        if isinstance(value, dict):
            return {self.redact(k): self.redact(v, cut=cut, fragments=fragments) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.redact(v, cut=cut, fragments=fragments) for v in value]
        return value

    def redact_cut(self, value: Any) -> Any:
        return self.redact(value, cut=True, fragments=False)

    def redact_fragments(self, value: Any) -> Any:
        return self.redact(value, fragments=True)

    def project(self, params: dict[str, Any]) -> tuple[dict, dict[str, str]]:
        """Project secrets to handles and Unique values to separately tracked slots."""
        staged = Ledger()
        staged.secrets.update(self.secrets)
        staged._redactions.update(self._redactions)
        staged._retired_secrets.extend(self._retired_secrets)
        collected = _collect_projected_params(params, staged, seen=set(), depth=0)
        unique: dict[str, str] = {}
        result = _finalize_projected_params(collected, staged, unique, "")
        if len(canonical(result).encode()) > 65536:
            raise E2EError("INVALID_ARGUMENT", "params exceed 64 KiB")
        if self.secrets != staged.secrets or len(self._retired_secrets) != len(staged._retired_secrets):
            self.secrets.update(staged.secrets)
            self._retired_secrets = list(staged._retired_secrets)
            self._compiled = None
        return result, unique


def _collect_projected_params(value: Any, staged: Ledger, *, seen: set[int], depth: int) -> Any:
    if depth > 32:
        raise E2EError("INVALID_ARGUMENT", "params exceed 32 levels")
    if isinstance(value, Secret):
        staged.register(value)
        return {"kind": "secret", "name": value.name, "purpose": value.purpose}
    if isinstance(value, Unique):
        if not isinstance(value.value, str) or not value.value.strip() or "{{e2e_unique:" in value.value:
            raise E2EError("INVALID_ARGUMENT", "unique input must be nonempty and cannot contain template markers")
        return value
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise E2EError("INVALID_ARGUMENT", "params keys must be strings")
        return _walk_container(value, seen, lambda: {k: _collect_projected_params(v, staged, seen=seen, depth=depth + 1) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return _walk_container(value, seen, lambda: [_collect_projected_params(v, staged, seen=seen, depth=depth + 1) for v in value])
    return value


def _walk_container(container: Any, seen: set[int], build: Any) -> Any:
    obj_id = id(container)
    if obj_id in seen:
        raise E2EError("INVALID_ARGUMENT", "params contain a cycle")
    seen.add(obj_id)
    try:
        return build()
    finally:
        seen.remove(obj_id)


def _finalize_projected_params(value: Any, staged: Ledger, unique: dict[str, str], path: str) -> Any:
    if isinstance(value, Unique):
        redacted_val = staged.redact(value.value)
        unique[digest(path)[:16]] = redacted_val
        return redacted_val
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = staged.redact(raw_key)
            if key in out:
                raise E2EError("INVALID_ARGUMENT", "params keys collide after secret redaction")
            escaped = key.replace("~", "~0").replace("/", "~1")
            out[key] = _finalize_projected_params(item, staged, unique, f"{path}/{escaped}")
        return out
    if isinstance(value, list):
        return [_finalize_projected_params(item, staged, unique, f"{path}/{i}") for i, item in enumerate(value)]
    return staged.redact(value)


def _leaf_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _leaf_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _leaf_strings(child)


def _param_literals(value: Any, *, strings=True):
    """Yield caller-supplied string, numeric, and boolean param leaves."""
    if isinstance(value, str):
        if strings:
            yield value
    elif isinstance(value, bool):
        yield "true" if value else "false"
        yield str(value)
    elif isinstance(value, (int, float)):
        yield str(value)
    elif isinstance(value, dict):
        for child in value.values():
            yield from _param_literals(child, strings=strings)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _param_literals(child, strings=strings)


_MARKER = re.compile(r"\{\{e2e_unique:([^}|]+)(?:\|([a-z]+))?\}\}")


def has_template_marker(value: Any) -> bool:
    """Whether any string in a JSON structure already contains a template marker prefix."""
    if isinstance(value, str):
        return "{{e2e_unique:" in value
    if isinstance(value, dict):
        return any(has_template_marker(v) for v in value.values())
    if isinstance(value, list):
        return any(has_template_marker(v) for v in value)
    return False


def _slug(value: str) -> str:
    """The lower-case path segment an app derives from a display name."""
    parts: list[str] = []
    dash = False
    for char in value.lower():
        if unicodedata.category(char)[0] in "LN":
            parts.append(char)
            dash = False
        elif not dash:
            parts.append("-")
            dash = True
    return "".join(parts).strip("-")


def _encoded(encoding: str, value: str) -> str:
    """One spelling a recorded screen or URL gives a run-unique value."""
    if encoding == "":
        return value
    if encoding == "uri":
        return quote(value, safe="-_.!~*'()")
    if encoding == "form":
        return quote_plus(value, safe="-_.*").replace("~", "%7E")
    if encoding == "slug":
        return _slug(value)
    if encoding == "flat":
        return " ".join(value.split())
    raise ValueError(f"unknown template encoding {encoding}")


def _spellings(value: str) -> list[tuple[str, str]]:
    """Every distinct way a recording can spell one value, longest first."""
    found = {"": value}
    for encoding in ("uri", "form", "slug", "flat"):
        try:
            text = _encoded(encoding, value)
        except ValueError:
            continue
        if text and text != value:
            found.setdefault(encoding, text)
    return sorted(found.items(), key=lambda pair: len(pair[1]), reverse=True)


def _marker(slot: str, encoding: str = "") -> str:
    return f"{{{{e2e_unique:{slot}{'|' + encoding if encoding else ''}}}}}"


def templates_collide(params: dict, slots: dict[str, str]) -> bool:
    """Whether substituting one run's unique values could rewrite another value.

    Two unique values that read into each other, or a literal that already contains
    one (or an encoded spelling of one), would make the key and the recording
    ambiguous between two different calls.
    """
    if not slots:
        return False
    values = list(slots.values())
    if any(a in b or b in a for i, a in enumerate(values) for b in values[i + 1:]):
        return True
    owners: dict[str, str] = {}
    for slot, value in slots.items():
        for spelling in _spellings(value):
            text = spelling[1]
            owner = owners.get(text)
            if owner is not None and owner != slot:
                return True
            owners[text] = slot
    marked = set(owners)
    # Remove the projected value at each actual Unique leaf. Any overlap
    # between different encoded slots or an ordinary leaf remains ambiguous.
    seen = set()
    for text in _leaf_strings(params):
        if text in values and text not in seen:
            seen.add(text)
            continue
        if any(unique in spelling for _, spelling in _spellings(text) for unique in marked):
            return True
    for text in _param_literals(params, strings=False):
        if any(unique in text for unique in marked):
            return True
    return any(a in b or b in a for a, slot in owners.items() for b, other in owners.items() if slot != other)


def template(value: Any, slots: dict[str, str], *, expand: bool = False,
             strict: bool = False, skip_keys: frozenset[str] | tuple[str, ...] = ()) -> Any:
    """Substitute per-run unique strings recursively in JSON string values.

    A recorded value may be spelled as given, URI-encoded, form-encoded, as a
    slug, or collapsed onto one line. Each spelling gets its own marker so a
    replay can rebuild the spelling the app used.
    """
    if isinstance(value, str):
        if expand:
            def replace(match: re.Match) -> str:
                slot, encoding = match.group(1), match.group(2) or ""
                actual = slots.get(slot)
                if actual is None:
                    if strict:
                        raise ValueError(f"unresolved template slot {slot!r}")
                    return match.group(0)
                try:
                    return _encoded(encoding, actual)
                except ValueError:
                    if strict:
                        raise
                    return match.group(0)
            expanded = _MARKER.sub(replace, value)
            if strict and "{{e2e_unique:" in expanded:
                raise ValueError("unresolved template marker remained after expansion")
            return expanded
        # Replace only literal segments, globally longest spelling first so a
        # marker written for an earlier spelling is never matched by a later one.
        replacements = sorted(
            ((slot, encoding, spelling)
             for slot, actual in slots.items()
             for encoding, spelling in _spellings(actual)
             if spelling),
            key=lambda item: len(item[2]),
            reverse=True,
        )
        segments: list[tuple[bool, str]] = [(True, value)]
        for slot, encoding, spelling in replacements:
            marker = _marker(slot, encoding)
            following: list[tuple[bool, str]] = []
            for literal, part in segments:
                if not literal or spelling not in part:
                    following.append((literal, part))
                    continue
                pieces = part.split(spelling)
                for index, piece in enumerate(pieces):
                    if piece:
                        following.append((True, piece))
                    if index < len(pieces) - 1:
                        following.append((False, marker))
            segments = following
        return "".join(part for _, part in segments)
    if isinstance(value, dict):
        return {k: (v if k in skip_keys else template(v, slots, expand=expand, strict=strict, skip_keys=skip_keys))
                for k, v in value.items()}
    if isinstance(value, list):
        return [template(v, slots, expand=expand, strict=strict, skip_keys=skip_keys) for v in value]
    return value

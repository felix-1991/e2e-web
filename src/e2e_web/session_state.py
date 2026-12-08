"""App-bound browser storage state with authenticated, optional encrypted export."""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import json
import math
import secrets
import time
from typing import Any

from ._utils import Ledger, digest
from .errors import E2EError
from .storage_state import unwrap_storage_state
from .types import Secret

_FORMAT = "e2e-web-session-state-1"
_METADATA = ("format", "app", "expires_at")


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _cipher(key: bytes) -> Any:
    if not isinstance(key, bytes) or len(key) != 32:
        raise E2EError("INVALID_ARGUMENT", "session state key must be 32 bytes")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise E2EError("UNSUPPORTED_CAPABILITY", "encrypted state requires e2e-web[state]") from None
    return AESGCM(key)


def merge_state_secrets(saved: Iterable[Secret], current: Iterable[Secret]) -> tuple[Secret, ...]:
    ledger = Ledger()
    for group in (saved, current):
        for secret in group:
            ledger.register(secret)
    return tuple(ledger.secrets.values())


@dataclass(frozen=True)
class SessionState:
    """A storage snapshot bound to the app identity of the capturing WebSession."""

    _app: str = field(repr=False)
    _storage: bytes = field(repr=False)
    _secrets: tuple[Secret, ...] = field(repr=False)
    expires_at: float | None = None

    @classmethod
    def _capture(
        cls,
        app_identity: str,
        storage: Mapping[str, Any],
        registered: Iterable[Secret],
        expires_at: float | None,
    ) -> SessionState:
        data = unwrap_storage_state(storage)
        return cls(digest(app_identity), _json_bytes(data), tuple(registered), expires_at)

    def _check_expiration(self) -> None:
        if self.expires_at is not None and self.expires_at <= time.time():
            raise E2EError("SESSION_EXPIRED", "saved browser state has expired")

    def _restore(self, app_identity: str) -> tuple[dict[str, Any], tuple[Secret, ...]]:
        if self._app != digest(app_identity):
            raise E2EError("SESSION_MISMATCH", "saved browser state belongs to another app")
        self._check_expiration()
        return json.loads(self._storage), self._secrets

    def export(self, *, key: bytes) -> bytes:
        """Export this snapshot using AES-256-GCM and a caller-supplied key."""
        self._check_expiration()
        cipher = _cipher(key)
        metadata = {"format": _FORMAT, "app": self._app, "expires_at": self.expires_at}
        body = {
            "storage": json.loads(self._storage),
            "secrets": [
                {"name": item.name, "value": item.value, "purpose": item.purpose} for item in self._secrets
            ],
        }
        nonce = secrets.token_bytes(12)
        encrypted = cipher.encrypt(nonce, _json_bytes(body), _json_bytes(metadata))
        return _json_bytes({
            **metadata,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(encrypted).decode("ascii"),
        })

    @classmethod
    def from_bytes(cls, data: bytes, *, key: bytes) -> SessionState:
        """Authenticate and import state previously returned by `export()`."""
        if not isinstance(data, bytes):
            raise E2EError("INVALID_ARGUMENT", "encrypted session state must be bytes")
        cipher = _cipher(key)
        from cryptography.exceptions import InvalidTag

        try:
            metadata, nonce, encrypted = _read_document(data)
            body = json.loads(cipher.decrypt(nonce, encrypted, _json_bytes(metadata)))
            storage = unwrap_storage_state(body["storage"])
            if not isinstance(body["secrets"], list):
                raise ValueError("invalid session state secrets")
            restored = merge_state_secrets((Secret(**entry) for entry in body["secrets"]), ())
        except (InvalidTag, E2EError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
            raise E2EError("SESSION_INVALID", "encrypted browser state is invalid or could not be authenticated") from None
        result = cls(metadata["app"], _json_bytes(storage), restored, metadata["expires_at"])
        result._check_expiration()
        return result


def _read_document(data: bytes) -> tuple[dict[str, Any], bytes, bytes]:
    document = json.loads(data)
    if not isinstance(document, dict) or set(document) != {*_METADATA, "nonce", "ciphertext"}:
        raise ValueError("invalid session state document")
    if document["format"] != _FORMAT or not isinstance(document["app"], str):
        raise ValueError("invalid session state identity")
    expiry = document["expires_at"]
    if expiry is not None and (type(expiry) not in {float, int} or not math.isfinite(expiry)):
        raise ValueError("invalid session state expiration")
    nonce = base64.b64decode(document["nonce"], validate=True)
    if len(nonce) != 12:
        raise ValueError("invalid session state nonce")
    metadata = {key: document[key] for key in _METADATA}
    return metadata, nonce, base64.b64decode(document["ciphertext"], validate=True)

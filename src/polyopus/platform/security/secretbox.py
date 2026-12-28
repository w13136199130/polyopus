"""Authenticated encryption keyring for stored credentials (P0-05 / LV1-03).

Ciphertexts are bound to a key id, key version and purpose:

    v3:<kid>:<version>:<base64url(nonce + AES-GCM tag+data)>

Per-purpose AES-256 keys are derived from the configured master key(s) with
HKDF-SHA256, so a provider key cannot decrypt connector/channel/MFA/backup
ciphertexts. Old v2 (purpose-less) and legacy XOR+HMAC envelopes remain
readable for backward compatibility; ``decrypt_migrate`` returns a fresh v3
token when a ciphertext was created with an older key/purpose.

Keyring configuration comes from Settings (``secret_key`` active master,
optional ``secret_key_id``/``secret_key_version`` and ``secret_keyring`` JSON
map of previous keys). ``configure_from_settings`` is called by settings/app
startup; explicit ``Keyring`` objects may also be passed to every helper.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_V2_PREFIX = "v2:"
_V3_PREFIX = "v3:"
_KEY_LABEL = b"polyopus-secretbox-v2:"
_FILE_MAGIC = b"POLYBOX1"
_KID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
PURPOSES = frozenset({
    "default", "provider", "connector", "channel", "mfa", "storage",
    "settings", "backup", "secret", "plugin", "migration",
})



@dataclass(frozen=True)
class KeyEntry:
    kid: str
    secret: str
    version: int = 1

    def __post_init__(self) -> None:
        if not _KID_RE.match(self.kid):
            raise ValueError(f"invalid key id: {self.kid!r}")
        if self.version < 1:
            raise ValueError("key version must be >= 1")


class Keyring:
    """Active encryption key plus previous keys kept for decrypt/migration."""

    def __init__(
        self,
        active: KeyEntry,
        previous: tuple[KeyEntry, ...] = (),
    ) -> None:
        self.active = active
        seen: set[str] = {active.kid}
        entries: list[KeyEntry] = [active]
        for entry in previous:
            if entry.kid in seen:
                continue
            seen.add(entry.kid)
            entries.append(entry)
        self.entries: tuple[KeyEntry, ...] = tuple(entries)

    @classmethod
    def single(
        cls, secret: str, *, kid: str = "", version: int = 1,
    ) -> Keyring:
        return cls(KeyEntry(
            kid=kid or default_kid(secret), secret=secret, version=version,
        ))

    @classmethod
    def from_settings(cls, settings: Any) -> Keyring:
        active_secret = str(getattr(settings, "secret_key", "") or "")
        if not active_secret:
            raise ValueError("secret_key is empty")
        active_kid = str(
            getattr(settings, "secret_key_id", "") or default_kid(active_secret)
        )
        raw_version = getattr(settings, "secret_key_version", 1)
        try:
            active_version = max(1, int(raw_version or 1))
        except (TypeError, ValueError):
            active_version = 1
        active = KeyEntry(active_kid, active_secret, active_version)
        previous = _parse_previous(
            str(getattr(settings, "secret_keyring", "") or ""),
            exclude_kid=active.kid,
        )
        return cls(active, previous)

    def by_kid(self, kid: str) -> KeyEntry | None:
        for entry in self.entries:
            if entry.kid == kid:
                return entry
        return None

    def encrypt(self, plaintext: str, *, purpose: str = "default") -> str:
        entry = self.active
        nonce = os.urandom(12)
        aad = _aad(entry.kid, entry.version, purpose)
        cipher = AESGCM(_derive(entry, purpose)).encrypt(
            nonce, plaintext.encode("utf-8"), aad,
        )
        payload = base64.urlsafe_b64encode(nonce + cipher).decode("ascii")
        return f"{_V3_PREFIX}{entry.kid}:{entry.version}:{payload}"

    def decrypt(self, token: str, *, purpose: str = "default") -> str:
        if token.startswith(_V3_PREFIX):
            return self._decrypt_v3(token, purpose)
        if token.startswith(_V2_PREFIX):
            return self._decrypt_v2(token)
        return self._decrypt_legacy_token(token)

    def decrypt_migrate(
        self, token: str, *, purpose: str = "default",
    ) -> tuple[str, str | None]:
        plaintext = self.decrypt(token, purpose=purpose)
        active = self.active
        if token.startswith(_V3_PREFIX):
            parts = token.split(":", 3)
            if (
                len(parts) == 4
                and parts[1] == active.kid
                and parts[2] == str(active.version)
            ):
                return plaintext, None
        return plaintext, self.encrypt(plaintext, purpose=purpose)

    def encrypt_bytes(
        self, data: bytes, *, purpose: str = "backup",
    ) -> bytes:
        entry = self.active
        nonce = os.urandom(12)
        aad = _aad(entry.kid, entry.version, purpose)
        cipher = AESGCM(_derive(entry, purpose)).encrypt(nonce, data, aad)
        kid = entry.kid.encode("utf-8")
        header = (
            _FILE_MAGIC
            + bytes([len(kid)])
            + kid
            + entry.version.to_bytes(4, "big")
        )
        return header + nonce + cipher

    def decrypt_bytes(
        self, blob: bytes, *, purpose: str = "backup",
    ) -> bytes:
        if not blob.startswith(_FILE_MAGIC):
            raise ValueError("bad encrypted envelope")
        pos = len(_FILE_MAGIC)
        if len(blob) < pos + 1:
            raise ValueError("bad encrypted envelope")
        kid_len = blob[pos]
        pos += 1
        if len(blob) < pos + kid_len + 4 + 12 + 16:
            raise ValueError("bad encrypted envelope")
        kid = blob[pos:pos + kid_len].decode("ascii", errors="strict")
        pos += kid_len
        version = int.from_bytes(blob[pos:pos + 4], "big")
        pos += 4
        nonce = blob[pos:pos + 12]
        pos += 12
        cipher = blob[pos:]
        entry = self.by_kid(kid)
        if entry is None or entry.version != version:
            raise ValueError("unknown key id/version")
        aad = _aad(kid, version, purpose)
        try:
            return AESGCM(_derive(entry, purpose, version=version)).decrypt(
                nonce, cipher, aad,
            )
        except Exception as exc:  # noqa: BLE001 - cryptography InvalidTag
            raise ValueError("secret tag mismatch") from exc

    def _decrypt_v3(self, token: str, purpose: str) -> str:
        parts = token.split(":", 3)
        if len(parts) != 4:
            raise ValueError("bad secret envelope")
        kid, raw_version, payload = parts[1], parts[2], parts[3]
        try:
            version = int(raw_version)
        except ValueError as exc:
            raise ValueError("bad secret envelope") from exc
        entry = self.by_kid(kid)
        if entry is None or entry.version != version:
            raise ValueError("unknown key id/version")
        try:
            data = base64.urlsafe_b64decode(payload.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise ValueError("bad secret envelope") from exc
        if len(data) < 12 + 16:
            raise ValueError("bad secret envelope")
        nonce, cipher = data[:12], data[12:]
        try:
            plain = AESGCM(
                _derive(entry, purpose, version=version)
            ).decrypt(nonce, cipher, _aad(kid, version, purpose))
        except Exception as exc:  # noqa: BLE001 - cryptography InvalidTag
            raise ValueError("secret tag mismatch") from exc
        return plain.decode("utf-8")

    def _decrypt_v2(self, token: str) -> str:
        last: Exception | None = None
        for entry in self.entries:
            try:
                return _decrypt_v2_with(token, entry.secret)
            except ValueError as exc:
                last = exc
        raise ValueError("secret tag mismatch") from last

    def _decrypt_legacy_token(self, token: str) -> str:
        last: Exception | None = None
        for entry in self.entries:
            try:
                return _decrypt_legacy(token, entry.secret)
            except Exception as exc:  # noqa: BLE001 - try next key
                last = exc
        raise ValueError("bad secret envelope") from last


type SecretKey = str | Keyring


def default_kid(secret: str) -> str:
    return "k_" + hashlib.sha256(secret.encode("utf-8")).hexdigest()[:10]


def _parse_previous(raw: str, *, exclude_kid: str = "") -> tuple[KeyEntry, ...]:
    text = raw.strip()
    if not text:
        return ()
    try:
        data = json.loads(text)
    except ValueError:
        entries: list[KeyEntry] = []
        for item in text.split(","):
            item = item.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError("secret_keyring must be JSON or kid=secret") from None
            kid, secret = item.split("=", 1)
            entries.append(KeyEntry(kid.strip(), secret.strip(), 1))
        return tuple(e for e in entries if e.kid != exclude_kid and e.secret)
    entries = []
    if isinstance(data, dict):
        for kid, value in data.items():
            if isinstance(value, str):
                entry = KeyEntry(str(kid), value, 1)
            elif isinstance(value, dict):
                entry = KeyEntry(
                    str(kid),
                    str(value.get("secret") or value.get("key") or ""),
                    int(value.get("version") or 1),
                )
            else:
                raise ValueError("invalid secret_keyring entry")
            if entry.kid != exclude_kid and entry.secret:
                entries.append(entry)
        return tuple(entries)
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("invalid secret_keyring entry")
            kid = str(item.get("id") or item.get("kid") or "")
            secret = str(item.get("secret") or item.get("key") or "")
            if not kid or not secret:
                continue
            entry = KeyEntry(kid, secret, int(item.get("version") or 1))
            if entry.kid != exclude_kid:
                entries.append(entry)
        return tuple(entries)
    raise ValueError("invalid secret_keyring")


def _entry_version(entry: KeyEntry, version: int | None) -> int:
    resolved = entry.version if version is None else version
    if resolved < 1:
        raise ValueError("key version must be >= 1")
    return resolved


def _derive(entry: KeyEntry, purpose: str, *, version: int | None = None) -> bytes:
    if purpose not in PURPOSES:
        raise ValueError(f"unknown secret purpose: {purpose!r}")
    ver = _entry_version(entry, version)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"polyopus-secretbox-keyring-v3",
        info=f"{entry.kid}:{ver}:{purpose}".encode(),
    )
    return hkdf.derive(entry.secret.encode("utf-8"))


def _aad(kid: str, version: int, purpose: str) -> bytes:
    if purpose not in PURPOSES:
        raise ValueError(f"unknown secret purpose: {purpose!r}")
    return f"v3:{kid}:{version}:{purpose}".encode()


def _legacy_key(secret_key: str) -> bytes:
    return hashlib.sha256(secret_key.encode()).digest()


def _v2_key(secret_key: str) -> bytes:
    return hashlib.sha256(_KEY_LABEL + secret_key.encode()).digest()


def _legacy_stream(key: bytes, nonce: bytes, length: int) -> bytes:
    output = bytearray()
    counter = 0
    while len(output) < length:
        output.extend(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(output[:length])


def _decrypt_v2_with(token: str, secret_key: str) -> str:
    try:
        data = base64.urlsafe_b64decode(token[len(_V2_PREFIX):].encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("bad secret envelope") from exc
    if len(data) < 12 + 16:
        raise ValueError("bad secret envelope")
    nonce, cipher = data[:12], data[12:]
    try:
        plain = AESGCM(_v2_key(secret_key)).decrypt(nonce, cipher, None)
    except Exception as exc:  # noqa: BLE001 - cryptography InvalidTag
        raise ValueError("secret tag mismatch") from exc
    return plain.decode("utf-8")


def _decrypt_legacy(token: str, secret_key: str) -> str:
    data = base64.urlsafe_b64decode(token.encode("ascii"))
    if len(data) < 48:
        raise ValueError("bad secret envelope")
    key = _legacy_key(secret_key)
    nonce, tag, cipher = data[:16], data[16:48], data[48:]
    expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("secret tag mismatch")
    raw = bytes(
        a ^ b for a, b in zip(cipher, _legacy_stream(key, nonce, len(cipher)), strict=True)
    )
    return raw.decode()


_CONFIGURED: dict[str, Keyring] = {}


def configure_from_settings(settings: Any) -> Keyring:
    """Register the active Settings keyring for legacy ``str`` callers."""
    keyring = Keyring.from_settings(settings)
    _CONFIGURED[keyring.active.secret] = keyring
    return keyring


def clear_configured_keyrings() -> None:
    """Test helper: drop process-wide configured keyrings."""
    _CONFIGURED.clear()


def resolve_keyring(secret_key: SecretKey) -> Keyring:
    if isinstance(secret_key, Keyring):
        return secret_key
    configured = _CONFIGURED.get(secret_key)
    if configured is not None:
        return configured
    return Keyring.single(secret_key)


def is_sealed(token: str) -> bool:
    return token.startswith((_V2_PREFIX, _V3_PREFIX))


def encrypt(
    plaintext: str, secret_key: SecretKey, *, purpose: str = "default",
) -> str:
    return resolve_keyring(secret_key).encrypt(plaintext, purpose=purpose)


def decrypt(
    token: str, secret_key: SecretKey, *, purpose: str = "default",
) -> str:
    return resolve_keyring(secret_key).decrypt(token, purpose=purpose)


def decrypt_migrate(
    token: str, secret_key: SecretKey, *, purpose: str = "default",
) -> tuple[str, str | None]:
    return resolve_keyring(secret_key).decrypt_migrate(token, purpose=purpose)


def encrypt_bytes(
    data: bytes, secret_key: SecretKey, *, purpose: str = "backup",
) -> bytes:
    return resolve_keyring(secret_key).encrypt_bytes(data, purpose=purpose)


def decrypt_bytes(
    blob: bytes, secret_key: SecretKey, *, purpose: str = "backup",
) -> bytes:
    return resolve_keyring(secret_key).decrypt_bytes(blob, purpose=purpose)


__all__ = [
    "KeyEntry",
    "Keyring",
    "PURPOSES",
    "SecretKey",
    "clear_configured_keyrings",
    "configure_from_settings",
    "decrypt",
    "decrypt_bytes",
    "decrypt_migrate",
    "default_kid",
    "encrypt",
    "encrypt_bytes",
    "is_sealed",
    "resolve_keyring",
]

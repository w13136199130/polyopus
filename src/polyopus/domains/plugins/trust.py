"""Ed25519 plugin manifest signing and public-key trust (P2-07).

Signatures cover the canonical manifest JSON plus the signer id. The instance
secret derives a deterministic *local* Ed25519 keypair so built-in marketplace
and example packages can be signed on-device; external publishers sign with
their own Ed25519 private key and the server trusts only configured public
keys (``POLY_PLUGIN_TRUSTED_KEYS`` JSON map ``signer -> base64/hex pubkey``).

Unsigned, malformed, tampered or untrusted-signer manifests are rejected.
Server-managed metadata (``source``, ``packagePath``) is excluded from the
signed payload because it is added/changed when ZIP packages are unpacked.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from polyopus.platform.errors import AppError

SIGNATURE_ALGORITHM = "ed25519"
SIGNATURE_PREFIX = f"{SIGNATURE_ALGORITHM}:"
_MESSAGE_PREFIX = "polyopus-plugin-manifest-v1:"
_KEY_LABEL = b"polyopus-plugin-signing-ed25519-v1:"
_UNSIGNED_METADATA = frozenset({"source", "packagePath"})
_SIGNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _canonical(manifest: Mapping[str, Any]) -> str:
    signed = {
        str(key): value for key, value in manifest.items()
        if str(key) not in _UNSIGNED_METADATA
    }
    return json.dumps(
        signed, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def _message(manifest: Mapping[str, Any], signer: str) -> bytes:
    return f"{_MESSAGE_PREFIX}{signer}:{_canonical(manifest)}".encode()


def _check_signer(signer: str) -> str:
    clean = (signer or "").strip()
    if not _SIGNER_RE.match(clean):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "signer", "reason": "invalid_signer"},
        )
    return clean


def _seed_from_material(material: str) -> bytes:
    """Accept a base64/hex 32-byte Ed25519 seed, else derive from a secret."""
    clean = material.strip()
    try:
        raw = base64.b64decode(clean, validate=True)
        if len(raw) == 32:
            return raw
    except (ValueError, binascii.Error):
        pass
    try:
        raw = bytes.fromhex(clean)
        if len(raw) == 32:
            return raw
    except ValueError:
        pass
    return hashlib.sha256(_KEY_LABEL + material.encode("utf-8")).digest()


def _private_from_material(material: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(_seed_from_material(material))


def _public_b64(public: Ed25519PublicKey) -> str:
    raw = public.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def public_key_for_material(material: str) -> str:
    """Public key (base64) matching ``sign_manifest(..., material)``."""
    return _public_b64(_private_from_material(material).public_key())


def local_public_key(secret_key: str) -> str:
    return public_key_for_material(secret_key)


def generate_signing_keypair() -> tuple[str, str]:
    """Return ``(private_key_b64, public_key_b64)`` for an external signer."""
    private = Ed25519PrivateKey.generate()
    seed = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return (
        base64.b64encode(seed).decode("ascii"),
        _public_b64(private.public_key()),
    )


def _decode_public_key(value: str) -> bytes:
    clean = value.strip()
    try:
        raw = base64.b64decode(clean, validate=True)
        if len(raw) == 32:
            return raw
    except (ValueError, binascii.Error):
        pass
    try:
        raw = bytes.fromhex(clean)
        if len(raw) == 32:
            return raw
    except ValueError as exc:
        raise ValueError("invalid public key") from exc
    raise ValueError("invalid public key")


def normalize_public_key(value: str) -> str:
    raw = _decode_public_key(value)
    return base64.b64encode(raw).decode("ascii")


def parse_trusted_keys(
    raw: str | Mapping[str, str] | None,
) -> dict[str, str]:
    """Parse trusted public keys from a mapping, JSON object or ``name=key`` list."""
    out: dict[str, str] = {}
    if raw is None:
        return out
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return out
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "pluginTrustedKeys", "reason": "invalid_json"},
                ) from exc
            if not isinstance(parsed, dict):
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "pluginTrustedKeys", "reason": "must_be_object"},
                )
            items: list[tuple[object, object]] = list(parsed.items())
        else:
            items = []
            for chunk in re.split(r"[,\n;]+", text):
                if not chunk.strip():
                    continue
                if "=" not in chunk:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"field": "pluginTrustedKeys", "reason": "invalid_entry"},
                    )
                name, key = chunk.split("=", 1)
                items.append((name.strip(), key.strip()))
    elif isinstance(raw, Mapping):
        items = list(raw.items())
    else:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "pluginTrustedKeys", "reason": "invalid"},
        )
    for name_raw, key_raw in items:
        name = str(name_raw).strip()
        if not _SIGNER_RE.match(name):
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "pluginTrustedKeys",
                    "reason": "invalid_signer",
                    "signer": name[:64],
                },
            )
        if name == "local":
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "pluginTrustedKeys",
                    "reason": "reserved_signer",
                    "signer": name,
                },
            )
        try:
            out[name] = normalize_public_key(str(key_raw))
        except ValueError as exc:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "pluginTrustedKeys",
                    "reason": "invalid_public_key",
                    "signer": name,
                },
            ) from exc
    return out


def trusted_public_keys(
    secret_key: str,
    configured: str | Mapping[str, str] | None = None,
) -> dict[str, str]:
    keys = {"local": local_public_key(secret_key)}
    keys.update(parse_trusted_keys(configured))
    return keys


def sign_manifest(
    manifest: Mapping[str, Any], signing_key: str, signer: str = "local",
) -> str:
    clean_signer = _check_signer(signer)
    private = _private_from_material(signing_key)
    signature = private.sign(_message(manifest, clean_signer))
    return base64.b64encode(signature).decode("ascii")


def _invalid(reason: str, signer: str, **extra: Any) -> AppError:
    return AppError(
        "PLUGIN_SIGNATURE_INVALID",
        details={"reason": reason, "signer": signer, **extra},
    )


def _raw_signature(signature: str | None) -> str:
    value = (signature or "").strip()
    if value.startswith(SIGNATURE_PREFIX):
        return value[len(SIGNATURE_PREFIX):]
    return value


def store_signature(signature: str) -> str:
    """Persist signatures with an algorithm prefix for legacy detection."""
    raw = _raw_signature(signature)
    if not raw:
        raise _invalid("unsigned", "local")
    return f"{SIGNATURE_PREFIX}{raw}"


def split_stored_signature(stored: str | None) -> tuple[str, str] | None:
    value = (stored or "").strip()
    if not value.startswith(SIGNATURE_PREFIX):
        return None
    raw = value[len(SIGNATURE_PREFIX):]
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(decoded) != 64:
        return None
    return SIGNATURE_ALGORITHM, raw


def is_trusted_stored_signature(stored: str | None) -> bool:
    """Structural check for stored envelopes (old HMAC hex fails closed)."""
    return split_stored_signature(stored) is not None


def verify_manifest_signature(
    manifest: Mapping[str, Any],
    signature: str | None,
    signer: str,
    trusted_keys: Mapping[str, str],
) -> None:
    clean_signer = (signer or "").strip()
    if not clean_signer:
        raise _invalid("unsigned", clean_signer)
    if not signature or not _raw_signature(signature):
        raise _invalid("unsigned", clean_signer)
    if clean_signer not in trusted_keys:
        raise _invalid(
            "untrusted_signer", clean_signer,
            trusted=sorted(trusted_keys),
        )
    raw_sig = _raw_signature(signature)
    try:
        sig_bytes = base64.b64decode(raw_sig, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise _invalid("malformed_signature", clean_signer) from exc
    if len(sig_bytes) != 64:
        raise _invalid("malformed_signature", clean_signer)
    try:
        pub_bytes = _decode_public_key(trusted_keys[clean_signer])
        public = Ed25519PublicKey.from_public_bytes(pub_bytes)
    except (ValueError, TypeError) as exc:
        raise _invalid("trusted_key_invalid", clean_signer) from exc
    try:
        public.verify(sig_bytes, _message(manifest, clean_signer))
    except InvalidSignature as exc:
        raise _invalid("bad_signature", clean_signer) from exc


__all__ = [
    "SIGNATURE_ALGORITHM",
    "SIGNATURE_PREFIX",
    "generate_signing_keypair",
    "is_trusted_stored_signature",
    "local_public_key",
    "normalize_public_key",
    "parse_trusted_keys",
    "public_key_for_material",
    "sign_manifest",
    "split_stored_signature",
    "store_signature",
    "trusted_public_keys",
    "verify_manifest_signature",
]

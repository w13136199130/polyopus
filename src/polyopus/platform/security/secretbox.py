"""Authenticated encryption for stored credentials (AES-256-GCM, P0-05).

New ciphertexts carry a ``v2:`` prefix (12-byte nonce + AES-GCM tag+data,
base64url encoded, domain-separated from session token signing). Legacy
XOR+HMAC envelopes written by older builds still decrypt transparently so an
upgrade does not lose stored credentials.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_V2_PREFIX = "v2:"
_KEY_LABEL = b"polyopus-secretbox-v2:"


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


def encrypt(plaintext: str, secret_key: str) -> str:
    nonce = os.urandom(12)
    cipher = AESGCM(_v2_key(secret_key)).encrypt(
        nonce, plaintext.encode("utf-8"), None
    )
    return _V2_PREFIX + base64.urlsafe_b64encode(nonce + cipher).decode("ascii")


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


def decrypt(token: str, secret_key: str) -> str:
    if token.startswith(_V2_PREFIX):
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
    return _decrypt_legacy(token, secret_key)

"""Feishu/Lark channel adapter: verification, parsing, delivery and cards."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import sqlite3
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from polyopus.domains.channels import cards as cardkit
from polyopus.domains.channels import transport
from polyopus.domains.channels.adapters.base import (
    ChannelAdapter,
    ChannelDelivery,
    InboundEvent,
    InboundMessage,
)
from polyopus.platform.errors import AppError
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.channels")

# Feishu event callbacks older than this are rejected (replay window).
EVENT_MAX_AGE_SECONDS = 600


def _event_token(body: dict[str, Any]) -> str:
    return str(
        body.get("token")
        or (body.get("header") or {}).get("token")
        or ""
    )


def _decrypt_event(body: dict[str, Any], encrypt_key: str) -> dict[str, Any]:
    """Feishu encrypt-key callback: AES-256-CBC, SHA256(key) as key."""
    raw = str(body.get("encrypt") or "")
    try:
        blob = base64.b64decode(raw.encode("ascii"))
        if len(blob) <= 16 or len(blob) % 16 != 0:
            raise ValueError("bad ciphertext")
        key = hashlib.sha256(encrypt_key.encode()).digest()
        iv, data = blob[:16], blob[16:]
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(data) + decryptor.finalize()
        pad = padded[-1]
        if not 1 <= pad <= 16 or padded[-pad:] != bytes([pad]) * pad:
            raise ValueError("bad padding")
        value = json.loads(padded[:-pad].decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AppError("UNAUTHORIZED", details={"reason": "encrypt"}) from exc
    if not isinstance(value, dict):
        raise AppError("UNAUTHORIZED", details={"reason": "encrypt"})
    return value


def _clean_text(text: str) -> str:
    """Strip Feishu mention placeholders (`@_user_1`) before building titles."""
    return re.sub(r"\s+", " ", re.sub(r"@_user_\d+", " ", text)).strip()


def _stale_event(header: dict[str, Any], *, now: int | None = None) -> bool:
    """True when Feishu's create_time is outside the replay window."""
    raw = header.get("create_time")
    try:
        created_ms = int(str(raw))
    except (TypeError, ValueError):
        return False
    if created_ms <= 0:
        return False
    ts = created_ms // 1000
    return ts < (now if now is not None else transport._now()) - EVENT_MAX_AGE_SECONDS


def _mention_values(mentions: list[Any]) -> tuple[str, ...]:
    values: list[str] = []
    for item in mentions:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            values.append(name)
        identity = item.get("id") if isinstance(item.get("id"), dict) else {}
        for key in ("open_id", "user_id", "union_id"):
            value = str((identity or {}).get(key) or "").strip()
            if value:
                values.append(value)
    return tuple(values)


class FeishuAdapter(ChannelAdapter):
    kind = "feishu"
    display_name = "飞书"
    source_kind = "channel_feishu"

    def capabilities(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "displayName": self.display_name,
            "sourceKind": self.source_kind,
            "implemented": True,
            "supportsEventVerification": True,
            "supportsReplies": True,
            "supportsCards": True,
            "supportsCardUpdate": True,
            "supportsTyping": False,
            "credentialFields": [
                "appId", "appSecret", "verificationToken", "encryptKey",
            ],
            "webhookPathTemplate": "/api/v1/channels/feishu/{channelId}/events",
            "eventReplayWindowSeconds": EVENT_MAX_AGE_SECONDS,
        }

    def source_name(self, display_name: str) -> str:
        return f"飞书 · {display_name}"

    def validate_create(
        self, *, app_id: str, app_secret: str, verification_token: str,
    ) -> None:
        if not app_id.strip() or not app_secret.strip():
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "appId/appSecret", "reason": "required"},
            )
        if not verification_token.strip():
            from polyopus.config import is_dev_env, load_settings

            if not is_dev_env(load_settings().env):
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "verificationToken", "reason": "required"},
                )

    def build_config(
        self, *, app_id: str, source_id: str, approvers: list[str],
    ) -> dict[str, Any]:
        return {
            "app_id": app_id,
            "source_id": source_id,
            "approvers": approvers,
        }

    def build_credentials(
        self, *, app_secret: str, verification_token: str, encrypt_key: str,
    ) -> dict[str, str]:
        return {
            "app_secret": app_secret,
            "verification_token": verification_token,
            "encrypt_key": encrypt_key,
        }

    def parse_event(
        self, row: sqlite3.Row, body: dict[str, Any],
    ) -> InboundEvent:
        tlog.log(
            logger, 20, "channel.event_in",
            channel_id=str(row["channel_id"]),
            keys=",".join(sorted(body.keys()))[:120],
            encrypted="encrypt" in body,
        )
        creds = transport._decrypt(str(row["credential_ref"] or ""))
        encrypt_key = str(creds.get("encrypt_key") or "")
        if "encrypt" in body:
            if not encrypt_key:
                tlog.log(
                    logger, 30, "channel.decrypt_failed",
                    channel_id=str(row["channel_id"]), reason="no_key",
                )
                raise AppError("UNAUTHORIZED", details={"reason": "encrypt"})
            try:
                body = _decrypt_event(body, encrypt_key)
            except AppError:
                tlog.log(
                    logger, 30, "channel.decrypt_failed",
                    channel_id=str(row["channel_id"]), reason="bad_ciphertext",
                )
                raise
        expected = str(creds.get("verification_token") or "")
        token = _event_token(body)
        if expected:
            if not hmac.compare_digest(token, expected):
                tlog.log(
                    logger, 30, "channel.token_mismatch",
                    channel_id=str(row["channel_id"]), has_token=bool(token),
                )
                raise AppError("UNAUTHORIZED")
        else:
            from polyopus.config import is_dev_env, load_settings

            if not is_dev_env(load_settings().env):
                tlog.log(
                    logger, 30, "channel.token_missing",
                    channel_id=str(row["channel_id"]),
                )
                raise AppError("UNAUTHORIZED", details={"reason": "token_required"})
        if body.get("type") == "url_verification":
            tlog.log(
                logger, 20, "channel.challenge_ok",
                channel_id=str(row["channel_id"]),
            )
            return InboundEvent(
                kind="challenge", body=body,
                challenge=str(body.get("challenge") or ""),
            )

        header = body.get("header") or {}
        event_type = str(header.get("event_type") or body.get("type") or "")
        if event_type == "card.action.trigger" and _stale_event(header):
            tlog.log(
                logger, 30, "channel.stale_event",
                channel_id=str(row["channel_id"]), event_type=event_type,
                create_time=str(header.get("create_time") or ""),
            )
            raise AppError("UNAUTHORIZED", details={"reason": "stale_event"})
        if event_type == "card.action.trigger":
            return InboundEvent(
                kind="card_action", body=body, event_type=event_type,
                card_event=body.get("event") or {},
            )
        if event_type != "im.message.receive_v1":
            return InboundEvent(
                kind="ignored", body=body, event_type=event_type,
                ignored="unsupported_event",
            )
        event = body.get("event") or {}
        message = event.get("message") or {}
        if str(message.get("message_type") or "") != "text":
            return InboundEvent(
                kind="ignored", body=body, event_type=event_type,
                ignored="unsupported_message",
            )
        chat_id = str(message.get("chat_id") or "")
        external_id = str(message.get("message_id") or "")
        actor = str(
            ((event.get("sender") or {}).get("sender_id") or {}).get("open_id")
            or "unknown"
        )
        try:
            content = json.loads(str(message.get("content") or "{}"))
        except ValueError:
            content = {}
        text = _clean_text(str(content.get("text") or ""))
        if not text or not chat_id or not external_id:
            return InboundEvent(
                kind="ignored", body=body, event_type=event_type,
                ignored="empty_message",
            )
        chat_type = str(message.get("chat_type") or "p2p")
        mentions = message.get("mentions") or []
        addressed = chat_type == "p2p" or bool(mentions)
        return InboundEvent(
            kind="message", body=body, event_type=event_type,
            message=InboundMessage(
                external_id=external_id, chat_id=chat_id, actor=actor,
                text=text, chat_type=chat_type, addressed=addressed,
                mentions=_mention_values(mentions if isinstance(mentions, list) else []),
            ),
        )

    def send(
        self, row: sqlite3.Row, *, chat_id: str, text: str = "",
        card: dict[str, Any] | None = None,
    ) -> ChannelDelivery:
        ok, message_id, error = transport._deliver(
            row, chat_id=chat_id, text=text, card=card,
        )
        return ChannelDelivery(ok=ok, message_id=message_id, error=error)

    def update_card(
        self, row: sqlite3.Row, *, message_id: str, card: dict[str, Any],
    ) -> ChannelDelivery:
        ok, error = transport._update_card(row, message_id=message_id, card=card)
        return ChannelDelivery(ok=ok, message_id=message_id, error=error)

    def probe(self, row: sqlite3.Row) -> ChannelDelivery:
        try:
            token = transport._tenant_token(row)
            return ChannelDelivery(
                ok=bool(token),
                error=None if token else "empty tenant_access_token",
            )
        except AppError as exc:
            return ChannelDelivery(ok=False, error=str(exc))

    def approval_card(self, **kwargs: Any) -> dict[str, Any]:
        return cardkit.approval_card(**kwargs)

    def closed_card(self, **kwargs: Any) -> dict[str, Any]:
        return cardkit.closed_card(**kwargs)

    def result_card(self, **kwargs: Any) -> dict[str, Any]:
        return cardkit.result_card(**kwargs)


__all__ = [
    "EVENT_MAX_AGE_SECONDS",
    "FeishuAdapter",
    "_clean_text",
    "_decrypt_event",
    "_event_token",
    "_stale_event",
]

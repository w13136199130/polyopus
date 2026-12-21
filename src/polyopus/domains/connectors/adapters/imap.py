"""IMAP connector adapter: credential login + read-only mailbox tools."""

from __future__ import annotations

import email
import email.policy
import imaplib
import re
import time
from typing import Any

from polyopus.domains.connectors.adapters import http as http_client
from polyopus.domains.connectors.adapters.base import (
    AdapterDiscovery,
    ConnectorAdapter,
    ConnectorToolSpec,
)
from polyopus.platform.errors import AppError

TOOLS: tuple[ConnectorToolSpec, ...] = (
    ConnectorToolSpec(
        name="folders",
        description="列出 IMAP 邮箱文件夹",
        input_schema={
            "type": "object",
            "properties": {
                "mailbox": {
                    "type": "string",
                    "description": "可选；用于校验指定邮箱可访问",
                },
            },
            "additionalProperties": False,
        },
    ),
    ConnectorToolSpec(
        name="fetch_latest",
        description="读取指定邮箱最近邮件（默认 INBOX，最多 20 封）",
        input_schema={
            "type": "object",
            "properties": {
                "mailbox": {"type": "string", "description": "邮箱文件夹，默认 INBOX"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                "unreadOnly": {"type": "boolean"},
                "unread_only": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    ),
)


class _RetryableImapError(RuntimeError):
    pass


def _as_bool(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", ""}
    return bool(value)


def _decode(raw: Any) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def _clean_mailbox(value: Any) -> str:
    mailbox = str(value or "INBOX").strip() or "INBOX"
    if (
        len(mailbox) > 200
        or "\r" in mailbox
        or "\n" in mailbox
        or mailbox.startswith('"')
    ):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "mailbox", "reason": "invalid"},
        )
    return mailbox


def _message_bytes(data: Any) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, list):
        for item in data:
            if isinstance(item, tuple):
                for part in item:
                    if isinstance(part, bytes) and len(part) > 20:
                        return part
            elif isinstance(item, bytes) and len(item) > 20:
                return item
    return b""


def _parse_message(raw: bytes, msg_id: str) -> dict[str, Any]:
    if not raw:
        return {
            "id": msg_id, "from": "", "to": "", "subject": "",
            "date": "", "snippet": "",
        }
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body = ""
    try:
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() != "text/plain":
                    continue
                try:
                    body = str(part.get_content())
                except Exception:  # noqa: BLE001 - malformed MIME
                    payload = part.get_payload(decode=True)
                    body = (
                        payload.decode("utf-8", errors="replace")
                        if isinstance(payload, bytes) else str(payload or "")
                    )
                if body:
                    break
        else:
            try:
                body = str(msg.get_content())
            except Exception:  # noqa: BLE001 - malformed MIME
                payload = msg.get_payload(decode=True)
                body = (
                    payload.decode("utf-8", errors="replace")
                    if isinstance(payload, bytes) else str(payload or "")
                )
    except Exception:  # noqa: BLE001 - best effort preview
        body = ""
    snippet = re.sub(r"\s+", " ", body).strip()[:240]
    return {
        "id": msg_id,
        "from": str(msg.get("From") or "")[:200],
        "to": str(msg.get("To") or "")[:200],
        "subject": str(msg.get("Subject") or "")[:300],
        "date": str(msg.get("Date") or "")[:80],
        "snippet": snippet,
    }


class ImapAdapter(ConnectorAdapter):
    kind = "imap"
    auth_kind = "imap"
    category = "mail"
    note = "使用邮箱授权码/密码连接 IMAP，可读取文件夹与最近邮件"
    probe_mode = "remote_probe"
    default_rate_limit = 30

    def validate_config(self, config: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        if not str(config.get("host") or "").strip():
            errors.append("host required")
        if not str(config.get("username") or "").strip():
            errors.append("username required")
        if not str(config.get("password") or "").strip():
            errors.append("password required")
        raw_port = config.get("port", 993)
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            errors.append("port must be an integer")
        else:
            if port < 1 or port > 65535:
                errors.append("port out of range")
        if not _as_bool(config.get("tls", config.get("ssl")), default=True):
            if not http_client.allow_private(config):
                errors.append("tls required unless allowPrivateNetwork is true")
        return errors

    def _open_once(self, config: dict[str, Any]) -> Any:
        host = str(config.get("host") or "").strip()
        username = str(config.get("username") or "").strip()
        password = str(config.get("password") or "").strip()
        port = int(config.get("port", 993))
        use_tls = _as_bool(config.get("tls", config.get("ssl")), default=True)
        timeout = http_client.timeout_seconds(config)
        try:
            conn = (
                imaplib.IMAP4_SSL(host, port, timeout=timeout)
                if use_tls
                else imaplib.IMAP4(host, port, timeout=timeout)
            )
        except OSError as exc:
            raise _RetryableImapError(str(exc)) from exc
        except imaplib.IMAP4.error as exc:
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message=f"IMAP 登录失败: {str(exc)[:160]}",
                details={"reason": "imap_connect_failed"},
            ) from exc
        try:
            typ, data = conn.login(username, password)
        except imaplib.IMAP4.error as exc:
            self._safe_logout(conn)
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="IMAP 登录失败，请检查邮箱与授权码",
                details={
                    "reason": "imap_login_failed",
                    "providerMessage": str(exc)[:160],
                },
            ) from exc
        if str(typ).upper() != "OK":
            self._safe_logout(conn)
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="IMAP 登录失败，请检查邮箱与授权码",
                details={
                    "reason": "imap_login_failed",
                    "providerMessage": _decode(data)[:160],
                },
            )
        return conn

    def _open(self, config: dict[str, Any]) -> Any:
        max_retries, base = http_client.retry_settings(config)
        attempts = 1 + max_retries
        for attempt in range(1, attempts + 1):
            try:
                return self._open_once(config)
            except _RetryableImapError as exc:
                if attempt >= attempts:
                    raise AppError(
                        "CONNECTOR_EXECUTION_FAILED",
                        message=f"IMAP 连接失败: {str(exc)[:160]}",
                        details={
                            "reason": "imap_network_error",
                            "attempts": attempt,
                            "retryable": True,
                            "providerMessage": str(exc)[:160],
                        },
                    ) from exc
                delay = base * (2 ** (attempt - 1))
                if delay:
                    time.sleep(min(delay, 5.0))
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            details={"reason": "imap_network_error"},
        )

    @staticmethod
    def _safe_logout(conn: Any) -> None:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001 - best effort cleanup
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def discover(self, config: dict[str, Any]) -> AdapterDiscovery:
        started = time.monotonic()
        conn = self._open(config)
        try:
            typ, _data = conn.list()
            if str(typ).upper() != "OK":
                raise AppError(
                    "CONNECTOR_EXECUTION_FAILED",
                    message="IMAP 无法读取邮箱列表",
                    details={"reason": "imap_list_failed"},
                )
        except imaplib.IMAP4.error as exc:
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                message=f"IMAP 探测失败: {str(exc)[:160]}",
                details={"reason": "imap_probe_failed"},
            ) from exc
        finally:
            self._safe_logout(conn)
        return AdapterDiscovery(
            tools=TOOLS,
            account=str(config.get("username") or ""),
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def _folders(self, config: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        conn = self._open(config)
        try:
            mailbox = (
                _clean_mailbox(arguments.get("mailbox"))
                if arguments.get("mailbox") else None
            )
            typ, rows = conn.list()
            if str(typ).upper() != "OK":
                raise AppError(
                    "CONNECTOR_EXECUTION_FAILED",
                    details={"reason": "imap_list_failed"},
                )
            names: list[str] = []
            for row in rows or []:
                text = _decode(row)
                match = re.search(r'"?([^"]+)"?\s*$', text)
                if match:
                    name = match.group(1).strip()
                else:
                    name = text.split()[-1] if text.split() else ""
                if name and name not in names:
                    names.append(name)
            accessible = True
            if mailbox:
                typ, _ = conn.select(mailbox, readonly=True)
                accessible = str(typ).upper() == "OK"
            return {
                "folders": names,
                "count": len(names),
                "mailbox": mailbox,
                "accessible": accessible,
            }
        except imaplib.IMAP4.error as exc:
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                message=f"IMAP 文件夹读取失败: {str(exc)[:160]}",
                details={"reason": "imap_command_failed"},
            ) from exc
        finally:
            self._safe_logout(conn)

    def _fetch_latest(
        self, config: dict[str, Any], arguments: dict[str, Any],
    ) -> dict[str, Any]:
        mailbox = _clean_mailbox(arguments.get("mailbox"))
        raw_limit = arguments.get("limit", 5)
        try:
            limit = max(1, min(int(raw_limit), 20))
        except (TypeError, ValueError) as exc:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "limit", "reason": "invalid"},
            ) from exc
        unread_only = _as_bool(
            arguments.get("unreadOnly", arguments.get("unread_only")),
            default=False,
        )
        conn = self._open(config)
        try:
            typ, _ = conn.select(mailbox, readonly=True)
            if str(typ).upper() != "OK":
                raise AppError(
                    "CONNECTOR_EXECUTION_FAILED",
                    details={"reason": "imap_select_failed", "mailbox": mailbox},
                )
            typ, data = conn.search(
                None, "UNSEEN" if unread_only else "ALL",
            )
            if str(typ).upper() != "OK":
                raise AppError(
                    "CONNECTOR_EXECUTION_FAILED",
                    details={"reason": "imap_search_failed"},
                )
            ids = _decode((data or [b""])[0] if data else b"").split()
            selected = ids[-limit:]
            messages: list[dict[str, Any]] = []
            for msg_id in selected:
                typ, fetched = conn.fetch(msg_id, "(BODY.PEEK[])")
                if str(typ).upper() != "OK":
                    continue
                messages.append(_parse_message(_message_bytes(fetched), msg_id))
            messages.reverse()
            return {
                "mailbox": mailbox,
                "unreadOnly": unread_only,
                "count": len(messages),
                "totalMatched": len(ids),
                "messages": messages,
            }
        except imaplib.IMAP4.error as exc:
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                message=f"IMAP 邮件读取失败: {str(exc)[:160]}",
                details={"reason": "imap_command_failed"},
            ) from exc
        finally:
            self._safe_logout(conn)

    def call_tool(
        self, config: dict[str, Any], tool_name: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if tool_name == "folders":
            return self._folders(config, arguments)
        if tool_name == "fetch_latest":
            return self._fetch_latest(config, arguments)
        raise AppError("NOT_FOUND", details={"tool": tool_name})


__all__ = ["ImapAdapter", "TOOLS"]

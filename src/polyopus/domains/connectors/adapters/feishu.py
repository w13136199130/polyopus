"""Feishu (Lark) connector adapter: OAuth2 user token + message/user tools."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from polyopus.domains.connectors.adapters.base import (
    AdapterDiscovery,
    ConnectorAdapter,
    ConnectorToolSpec,
)
from polyopus.platform.errors import AppError

TOOLS: tuple[ConnectorToolSpec, ...] = (
    ConnectorToolSpec(
        name="user.info",
        description="读取当前飞书授权用户信息（姓名/open_id/union_id）",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ConnectorToolSpec(
        name="message.send",
        description="以机器人身份向飞书用户/群发送文本消息",
        input_schema={
            "type": "object",
            "required": ["receiveId", "text"],
            "properties": {
                "receiveId": {
                    "type": "string", "description": "接收者 ID（open_id/chat_id 等）",
                },
                "text": {"type": "string", "description": "消息文本"},
                "receiveIdType": {
                    "type": "string",
                    "enum": ["open_id", "user_id", "union_id", "email", "chat_id"],
                },
                "receive_id": {"type": "string"},
                "receive_id_type": {"type": "string"},
            },
            "additionalProperties": False,
        },
    ),
)


def _arg(arguments: dict[str, Any], camel: str, snake: str) -> str:
    value = arguments.get(camel, arguments.get(snake))
    return value.strip() if isinstance(value, str) else ""


class FeishuAdapter(ConnectorAdapter):
    kind = "feishu"
    auth_kind = "oauth"
    category = "im"
    note = "OAuth2 授权后可读取飞书用户信息并发送文本消息"
    probe_mode = "remote_probe"
    default_rate_limit = 60
    default_scopes = (
        "offline_access", "contact:user.base:readonly", "im:message:send_as_bot",
    )
    allowed_scopes = (
        "offline_access", "contact:user.base:readonly", "im:message:send_as_bot",
        "im:message", "docx:document:readonly", "bitable:app:readonly",
    )
    default_authorize_url = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
    default_token_url = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
    default_revoke_url = "https://open.feishu.cn/open-apis/authen/v1/revoke"
    default_api_base = "https://open.feishu.cn/open-apis"
    token_request_format = "json"

    def client_id(self, config: dict[str, Any]) -> str:
        return str(
            config.get("app_id") or config.get("appId")
            or config.get("client_id") or config.get("clientId") or ""
        ).strip()

    def client_secret(self, config: dict[str, Any]) -> str:
        return str(
            config.get("app_secret") or config.get("appSecret")
            or config.get("client_secret") or config.get("clientSecret") or ""
        ).strip()

    def validate_config(self, config: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        if not self.client_id(config):
            errors.append("app_id required")
        if not self.client_secret(config):
            errors.append("app_secret required")
        return errors

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        token = str(config.get("access_token") or "").strip()
        if not token:
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="飞书连接器尚未授权",
                details={"reason": "authorization_required", "kind": self.kind},
            )
        return {"Authorization": f"Bearer {token}"}

    def _api(
        self, config: dict[str, Any], method: str, path: str, *,
        action: str, query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = self.api_base(config).rstrip("/") + path
        if query:
            url += "?" + urllib.parse.urlencode(
                {k: v for k, v in query.items() if v is not None},
            )
        payload = self.request_json(
            config, method, url,
            action=action,
            headers=self._headers(config),
            json_body=body,
        )
        if not isinstance(payload, dict):
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                details={"reason": "invalid_provider_response"},
            )
        return payload

    def discover(self, config: dict[str, Any]) -> AdapterDiscovery:
        payload = self._api(
            config, "GET", "/authen/v1/user_info", action="probe",
        )
        raw_data = payload.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
        account = str(
            data.get("name") or data.get("en_name")
            or data.get("open_id") or "feishu"
        )
        return AdapterDiscovery(tools=TOOLS, account=account)

    def call_tool(
        self, config: dict[str, Any], tool_name: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if tool_name == "user.info":
            payload = self._api(
                config, "GET", "/authen/v1/user_info", action="user.info",
            )
            raw_data = payload.get("data")
            data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
            return {
                "name": data.get("name"),
                "enName": data.get("en_name"),
                "openId": data.get("open_id"),
                "unionId": data.get("union_id"),
                "userId": data.get("user_id"),
                "email": data.get("email"),
            }
        if tool_name == "message.send":
            receive_id = _arg(arguments, "receiveId", "receive_id")
            text = _arg(arguments, "text", "text")
            if not receive_id or not text:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={
                        "fields": {
                            "receiveId": "required" if not receive_id else None,
                            "text": "required" if not text else None,
                        },
                    },
                )
            receive_type = (
                _arg(arguments, "receiveIdType", "receive_id_type") or "open_id"
            )
            if receive_type not in {
                "open_id", "user_id", "union_id", "email", "chat_id",
            }:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "receiveIdType", "reason": "invalid"},
                )
            payload = self._api(
                config, "POST", "/im/v1/messages", action="message.send",
                query={"receive_id_type": receive_type},
                body={
                    "receive_id": receive_id,
                    "msg_type": "text",
                    "content": json.dumps(
                        {"text": text[:4000]}, ensure_ascii=False,
                    ),
                },
            )
            raw_data = payload.get("data")
            msg_data: dict[str, Any] = (
                raw_data if isinstance(raw_data, dict) else {}
            )
            return {
                "messageId": msg_data.get("message_id"),
                "chatId": msg_data.get("chat_id"),
                "createTime": msg_data.get("create_time"),
                "receiveIdType": receive_type,
            }
        raise AppError("NOT_FOUND", details={"tool": tool_name})


__all__ = ["FeishuAdapter", "TOOLS"]

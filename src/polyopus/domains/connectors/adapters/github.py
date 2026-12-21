"""GitHub connector adapter: OAuth2 + read-only tools (D-07)."""

from __future__ import annotations

import urllib.parse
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
        name="user.get",
        description="读取当前 GitHub 授权用户信息（login/name/email）",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ConnectorToolSpec(
        name="repo.get",
        description="读取 GitHub 仓库元信息（描述/默认分支/可见性/星标）",
        input_schema={
            "type": "object",
            "required": ["owner", "repo"],
            "properties": {
                "owner": {"type": "string", "description": "仓库 owner"},
                "repo": {"type": "string", "description": "仓库名称"},
            },
            "additionalProperties": False,
        },
    ),
    ConnectorToolSpec(
        name="issue.list",
        description="列出 GitHub 仓库 Issue（状态与数量可配）",
        input_schema={
            "type": "object",
            "required": ["owner", "repo"],
            "properties": {
                "owner": {"type": "string"},
                "repo": {"type": "string"},
                "state": {"type": "string", "enum": ["open", "closed", "all"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            "additionalProperties": False,
        },
    ),
)


def _required(args: dict[str, Any], key: str, *, max_len: int = 200) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": key, "reason": "required"},
        )
    clean = value.strip()
    if len(clean) > max_len or "/" in clean or "\\" in clean or ".." in clean:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": key, "reason": "invalid"},
        )
    return clean


def _segment(value: str) -> str:
    return urllib.parse.quote(value, safe="")


class GitHubAdapter(ConnectorAdapter):
    kind = "github"
    auth_kind = "oauth"
    category = "dev"
    note = "OAuth2 授权后可调用 GitHub 用户/仓库/Issue 读取工具（scope 最小化）"
    probe_mode = "remote_probe"
    default_rate_limit = 60
    default_scopes = ("read:user",)
    allowed_scopes = (
        "read:user", "user:email", "public_repo", "repo", "read:org",
        "notifications",
    )
    default_authorize_url = "https://github.com/login/oauth/authorize"
    default_token_url = "https://github.com/login/oauth/access_token"
    default_api_base = "https://api.github.com"
    token_request_format = "form"

    def validate_config(self, config: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        if not self.client_id(config):
            errors.append("client_id required")
        if not self.client_secret(config):
            errors.append("client_secret required")
        return errors

    def _headers(self, config: dict[str, Any], *, action: str) -> dict[str, str]:
        token = str(config.get("access_token") or "").strip()
        if not token:
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="GitHub 连接器尚未授权",
                details={"reason": "authorization_required", "kind": self.kind},
            )
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"PolyOpus-Connector/{action}",
        }

    def _api(
        self, config: dict[str, Any], method: str, path: str, *,
        action: str, query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        retry: bool = True,
    ) -> Any:
        url = self.api_base(config).rstrip("/") + path
        if query:
            url += "?" + urllib.parse.urlencode(
                {k: v for k, v in query.items() if v is not None},
            )
        return self.request_json(
            config, method, url,
            action=action,
            headers=self._headers(config, action=action),
            json_body=body,
            retry=retry,
        )

    def discover(self, config: dict[str, Any]) -> AdapterDiscovery:
        payload = self._api(config, "GET", "/user", action="probe")
        if not isinstance(payload, dict):
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                details={"reason": "invalid_provider_response"},
            )
        account = str(payload.get("login") or payload.get("name") or "github")
        return AdapterDiscovery(
            tools=TOOLS,
            account=account,
            latency_ms=0,
        )

    def call_tool(
        self, config: dict[str, Any], tool_name: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if tool_name == "user.get":
            payload = self._api(config, "GET", "/user", action="user.get")
            return {
                "id": payload.get("id"),
                "login": payload.get("login"),
                "name": payload.get("name"),
                "email": payload.get("email"),
                "avatarUrl": payload.get("avatar_url"),
                "htmlUrl": payload.get("html_url"),
            }
        if tool_name == "repo.get":
            owner = _required(arguments, "owner")
            repo = _required(arguments, "repo")
            payload = self._api(
                config, "GET", f"/repos/{_segment(owner)}/{_segment(repo)}",
                action="repo.get",
            )
            return {
                "fullName": payload.get("full_name"),
                "description": payload.get("description"),
                "private": bool(payload.get("private")),
                "defaultBranch": payload.get("default_branch"),
                "htmlUrl": payload.get("html_url"),
                "stars": payload.get("stargazers_count"),
                "openIssues": payload.get("open_issues_count"),
            }
        if tool_name == "issue.list":
            owner = _required(arguments, "owner")
            repo = _required(arguments, "repo")
            state = str(arguments.get("state") or "open").strip().lower()
            if state not in ("open", "closed", "all"):
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "state", "reason": "invalid"},
                )
            raw_limit = arguments.get("limit", 10)
            try:
                limit = max(1, min(int(raw_limit), 30))
            except (TypeError, ValueError) as exc:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "limit", "reason": "invalid"},
                ) from exc
            payload = self._api(
                config, "GET",
                f"/repos/{_segment(owner)}/{_segment(repo)}/issues",
                action="issue.list",
                query={"state": state, "per_page": limit},
            )
            if not isinstance(payload, list):
                payload = []
            items = [
                {
                    "number": item.get("number"),
                    "title": item.get("title"),
                    "state": item.get("state"),
                    "htmlUrl": item.get("html_url"),
                    "author": (
                        item.get("user") or {}
                    ).get("login") if isinstance(item.get("user"), dict) else None,
                    "createdAt": item.get("created_at"),
                }
                for item in payload[:limit]
                if isinstance(item, dict)
            ]
            return {"items": items, "count": len(items), "state": state}
        raise AppError("NOT_FOUND", details={"tool": tool_name})

    def revoke_token(
        self, config: dict[str, Any], token: str,
    ) -> dict[str, Any]:
        if not token:
            return {"revoked": False, "remote": False}
        url = str(
            config.get("revoke_url") or config.get("revokeUrl") or ""
        ).strip()
        if not url:
            client_id = self.client_id(config)
            if not client_id:
                return {"revoked": False, "remote": False}
            url = (
                self.api_base(config).rstrip("/")
                + f"/applications/{_segment(client_id)}/token"
            )
        result = http_client.request(
            "DELETE", url,
            headers={
                "Accept": "application/json",
                "Authorization": http_client.basic_auth(
                    self.client_id(config), self.client_secret(config),
                ),
            },
            json_body={"access_token": token},
            timeout=http_client.timeout_seconds(config),
            allow_private=http_client.allow_private(config),
            purpose="oauth",
            retry=False,
        )
        http_client.ensure_ok(
            result, provider=self.kind, action="revoke_token", oauth=True,
        )
        return {"revoked": True, "remote": True, "statusCode": result.status}


__all__ = ["TOOLS", "GitHubAdapter"]

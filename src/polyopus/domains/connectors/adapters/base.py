"""Connector adapter contract for native connectors (D-07).

Adapters are pure configuration + network clients: no DB access, no secret
storage. ``connectors.service`` owns state and ``connectors.tokens`` handles
encrypted token refresh; adapters receive a plaintext config dict in memory.
"""

from __future__ import annotations

import hashlib
import time
import urllib.parse
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from polyopus.domains.connectors.adapters import http as http_client
from polyopus.platform.errors import AppError


@dataclass(frozen=True)
class ConnectorToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class AdapterDiscovery:
    tools: tuple[ConnectorToolSpec, ...]
    account: str = ""
    latency_ms: int = 0


def _scalar(
    config: dict[str, Any], *keys: str, default: str = "",
) -> str:
    for key in keys:
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _scope_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = value.replace(",", " ").split()
    elif isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        return []
    out: list[str] = []
    for item in raw:
        token = item.strip()
        if token and token not in out:
            out.append(token)
    return out


class ConnectorAdapter(ABC):
    kind: str
    auth_kind: str
    category: str
    capability: str = "connector_tools"
    note: str = ""
    probe_mode: str = "remote_probe"
    default_rate_limit: int = 60
    default_scopes: tuple[str, ...] = ()
    allowed_scopes: tuple[str, ...] = ()
    default_authorize_url: str = ""
    default_token_url: str = ""
    default_revoke_url: str = ""
    token_request_format: str = "form"  # form | json

    @abstractmethod
    def validate_config(self, config: dict[str, Any]) -> list[str]:
        """Return local configuration problems (no network I/O)."""

    @abstractmethod
    def discover(self, config: dict[str, Any]) -> AdapterDiscovery:
        """Verify credentials remotely and return the adapter's tools."""

    @abstractmethod
    def call_tool(
        self, config: dict[str, Any], tool_name: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute one tool with real provider I/O."""

    # ---- shared config helpers -------------------------------------------
    def client_id(self, config: dict[str, Any]) -> str:
        return _scalar(config, "client_id", "clientId", "app_id", "appId")

    def client_secret(self, config: dict[str, Any]) -> str:
        return _scalar(
            config, "client_secret", "clientSecret", "app_secret", "appSecret",
        )

    def api_base(self, config: dict[str, Any]) -> str:
        return _scalar(
            config, "api_base_url", "apiBaseUrl", "base_url", "baseUrl",
            default="",
        ) or getattr(self, "default_api_base", "")

    def authorize_url(self, config: dict[str, Any]) -> str:
        return _scalar(
            config, "authorize_url", "authorizeUrl",
            default="",
        ) or self.default_authorize_url

    def token_url(self, config: dict[str, Any]) -> str:
        return _scalar(
            config, "token_url", "tokenUrl", default="",
        ) or self.default_token_url

    def revoke_url(self, config: dict[str, Any]) -> str:
        return _scalar(
            config, "revoke_url", "revokeUrl", default="",
        ) or self.default_revoke_url

    def rate_limit(self, config: dict[str, Any]) -> int:
        raw = config.get(
            "rateLimitPerMinute", config.get("rate_limit_per_minute"),
        )
        try:
            value = int(raw) if raw is not None else self.default_rate_limit
        except (TypeError, ValueError):
            value = self.default_rate_limit
        return max(0, min(value, 6000))

    def resolve_scopes(
        self, config: dict[str, Any], requested: list[str] | None = None,
    ) -> list[str]:
        """Pick requested/config/default scopes, rejecting broadened scopes."""
        if requested is not None:
            raw = list(requested)
        else:
            configured = config.get("scopes", config.get("scope"))
            raw = _scope_list(configured) if configured else list(
                self.default_scopes
            )
        allowed = set(self.allowed_scopes or self.default_scopes)
        invalid = [scope for scope in raw if allowed and scope not in allowed]
        if invalid:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "scopes",
                    "reason": "scope_not_allowed",
                    "invalid": invalid,
                    "allowed": sorted(allowed),
                },
            )
        return raw

    def build_authorize_url(
        self,
        config: dict[str, Any],
        *,
        state: str,
        redirect_uri: str,
        code_challenge: str,
        scopes: list[str],
    ) -> str:
        url = self.authorize_url(config)
        http_client.validate_target_url(
            url,
            allow_private=http_client.allow_private(config),
            purpose="oauth",
        )
        parsed = urllib.parse.urlsplit(url)
        existing = dict(urllib.parse.parse_qsl(parsed.query))
        params = {
            **existing,
            "client_id": self.client_id(config),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            **self.extra_authorize_params(config),
        }
        return urllib.parse.urlunsplit((
            parsed.scheme, parsed.netloc, parsed.path,
            urllib.parse.urlencode(params), parsed.fragment,
        ))

    def extra_authorize_params(self, config: dict[str, Any]) -> dict[str, str]:
        return {}

    # ---- OAuth token operations ------------------------------------------
    def _token_request(
        self,
        config: dict[str, Any],
        data: dict[str, Any],
        *,
        action: str,
        auth: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        url = self.token_url(config)
        allow_private = http_client.allow_private(config)
        max_retries, base = http_client.retry_settings(config)
        payload = {
            "client_id": self.client_id(config),
            "client_secret": self.client_secret(config),
            **{k: v for k, v in data.items() if v is not None},
        }
        auth_headers = (
            {"Authorization": http_client.basic_auth(*auth)} if auth else {}
        )
        result = http_client.request(
            "POST", url,
            headers={"Accept": "application/json", **auth_headers},
            form_body=payload if self.token_request_format == "form" else None,
            json_body=payload if self.token_request_format == "json" else None,
            timeout=http_client.timeout_seconds(config),
            allow_private=allow_private,
            purpose="oauth",
            retry=True,
            max_retries=max_retries,
            retry_base_seconds=base,
        )
        body = http_client.ensure_ok(
            result, provider=self.kind, action=action, oauth=True,
        )
        return self._normalize_tokens(body, result)

    def _normalize_tokens(
        self, body: Any, result: http_client.HttpResponse,
    ) -> dict[str, Any]:
        raw: Any = body
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            data = body["data"]
            if "access_token" in data or "refresh_token" in data:
                raw = {**body, **data}
        if not isinstance(raw, dict):
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                details={
                    "reason": "oauth_invalid_response",
                    "provider": self.kind,
                    "statusCode": result.status,
                },
            )
        access = str(
            raw.get("access_token") or raw.get("accessToken") or ""
        ).strip()
        if not access:
            code = raw.get("error") or raw.get("code")
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                details={
                    "reason": "oauth_missing_access_token",
                    "provider": self.kind,
                    "providerError": str(code)[:80] if code else None,
                },
            )
        refresh = str(
            raw.get("refresh_token") or raw.get("refreshToken") or ""
        ).strip()
        token_type = str(
            raw.get("token_type") or raw.get("tokenType") or "Bearer"
        ).strip() or "Bearer"
        scopes = _scope_list(
            raw.get("scope")
            or raw.get("scopes")
            or result.headers.get("x-oauth-scopes", ""),
        )
        expires_raw = raw.get(
            "expires_in", raw.get("expiresIn"),
        )
        expires_at: int | None = None
        if expires_raw is not None:
            try:
                expires_at = int(time.time()) + max(1, int(float(expires_raw)))
            except (TypeError, ValueError):
                expires_at = None
        return {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": token_type,
            "scope": " ".join(scopes),
            "expires_at": expires_at,
            "obtained_at": int(time.time()),
            "provider": self.kind,
        }

    def exchange_code(
        self,
        config: dict[str, Any],
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        return self._token_request(
            config,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            },
            action="exchange_code",
        )

    def refresh_access_token(
        self, config: dict[str, Any], refresh_token: str,
    ) -> dict[str, Any]:
        tokens = self._token_request(
            config,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            action="refresh_token",
        )
        if not tokens.get("refresh_token"):
            tokens["refresh_token"] = refresh_token
        return tokens

    def revoke_token(
        self, config: dict[str, Any], token: str,
    ) -> dict[str, Any]:
        url = self.revoke_url(config)
        if not url:
            return {"revoked": False, "remote": False}
        if not token:
            return {"revoked": False, "remote": False}
        result = http_client.request(
            "POST", url,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
            json_body={"token": token},
            timeout=http_client.timeout_seconds(config),
            allow_private=http_client.allow_private(config),
            purpose="oauth",
            retry=False,
        )
        http_client.ensure_ok(
            result, provider=self.kind, action="revoke_token", oauth=True,
        )
        return {"revoked": True, "remote": True, "statusCode": result.status}

    def healthcheck(self, config: dict[str, Any]) -> str:
        """Optional read-only auth/health check; return provider account."""
        return ""

    def request_json(
        self,
        config: dict[str, Any],
        method: str,
        url: str,
        *,
        action: str,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        retry: bool = True,
    ) -> Any:
        max_retries, base = http_client.retry_settings(config)
        result = http_client.request(
            method, url,
            headers={"Accept": "application/json", **(headers or {})},
            json_body=json_body,
            timeout=http_client.timeout_seconds(config),
            allow_private=http_client.allow_private(config),
            purpose="api",
            retry=retry,
            max_retries=max_retries,
            retry_base_seconds=base,
        )
        return http_client.ensure_ok(
            result, provider=self.kind, action=action,
        )


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    import base64

    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


__all__ = [
    "AdapterDiscovery",
    "ConnectorAdapter",
    "ConnectorToolSpec",
    "pkce_challenge",
]

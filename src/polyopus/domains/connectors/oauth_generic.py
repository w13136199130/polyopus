"""Generic OAuth2 authorization-code helper for OpenAPI connectors (G-CAP-03).

OpenAPI imports can declare OAuth2 instead of a static bearer/API key. This
module supplies the PKCE authorization-code, token exchange, refresh and
optional revoke calls using the same pinned egress transport as every other
connector network call. Tokens are stored on the connector config by
``connectors.tokens`` (encrypted at rest).
"""

from __future__ import annotations

import json
import time
import urllib.parse
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.security import egress

DEFAULT_TIMEOUT_SECONDS = 10.0
TOKEN_RESPONSE_MAX_BYTES = 64 * 1024


def _auth(config: dict[str, Any]) -> dict[str, Any]:
    nested = config.get("auth")
    if isinstance(nested, dict):
        return nested
    return config


def is_oauth2_config(config: dict[str, Any]) -> bool:
    return str(_auth(config).get("type") or "").lower() == "oauth2"


def _allow_private(config: dict[str, Any]) -> bool:
    auth = _auth(config)
    return bool(
        auth.get("allowPrivateNetwork")
        or config.get("allowPrivateNetwork")
        or config.get("allow_private_network")
    )


def _scalar(auth: dict[str, Any], *keys: str) -> str:
    for key in keys:
        raw = auth.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def client_id(auth: dict[str, Any]) -> str:
    return _scalar(auth, "clientId", "client_id")


def client_secret(auth: dict[str, Any]) -> str:
    return _scalar(auth, "clientSecret", "client_secret")


def authorize_url(auth: dict[str, Any]) -> str:
    return _scalar(auth, "authorizeUrl", "authorizationUrl", "authorize_url")


def token_url(auth: dict[str, Any]) -> str:
    return _scalar(auth, "tokenUrl", "token_url")


def revoke_url(auth: dict[str, Any]) -> str:
    return _scalar(auth, "revokeUrl", "revoke_url")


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


def resolve_scopes(
    auth: dict[str, Any], requested: list[str] | None = None,
) -> list[str]:
    auth = _auth(auth)
    scopes = (
        _scope_list(requested) if requested is not None
        else _scope_list(auth.get("scopes", auth.get("scope")))
    )
    allowed = _scope_list(auth.get("allowedScopes", auth.get("allowed_scopes")))
    invalid = [scope for scope in scopes if allowed and scope not in allowed]
    if invalid:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "scopes", "reason": "scope_not_allowed",
                "invalid": invalid, "allowed": sorted(allowed),
            },
        )
    return scopes


def validate_config(config: dict[str, Any]) -> list[str]:
    auth = _auth(config)
    problems: list[str] = []
    if not client_id(auth):
        problems.append("clientId required")
    for label, url in (
        ("authorizeUrl", authorize_url(auth)),
        ("tokenUrl", token_url(auth)),
    ):
        if not url:
            problems.append(f"{label} required")
            continue
        try:
            egress.validate_url(
                url, field=f"auth.{label}", resolve=False,
                require_https=None,
                allow_private=_allow_private(config),
            )
        except AppError as exc:
            reason = str(exc.details.get("reason") or exc.code)
            problems.append(f"auth.{label}: {reason}")
    fmt = str(auth.get("tokenRequestFormat") or "form").lower()
    if fmt not in ("form", "json"):
        problems.append("auth.tokenRequestFormat must be form or json")
    return problems


def build_authorize_url(
    config: dict[str, Any],
    *,
    state: str,
    redirect_uri: str,
    code_challenge: str,
    scopes: list[str],
) -> str:
    auth = _auth(config)
    url = authorize_url(auth)
    if not url:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={"reason": "authorize_url_missing"},
        )
    egress.validate_url(
        url, field="auth.authorizeUrl", resolve=False, require_https=None,
        allow_private=_allow_private(config),
    )
    parsed = urllib.parse.urlsplit(url)
    existing = dict(urllib.parse.parse_qsl(parsed.query))
    extra: dict[str, str] = {}
    raw_extra = auth.get("authorizeParams")
    if isinstance(raw_extra, dict):
        extra = {
            str(key): str(value) for key, value in raw_extra.items()
            if value is not None
        }
    params = {
        **existing,
        "client_id": client_id(auth),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        **extra,
    }
    return urllib.parse.urlunsplit((
        parsed.scheme, parsed.netloc, parsed.path,
        urllib.parse.urlencode(params), parsed.fragment,
    ))


def _normalize_tokens(body: Any, status: int) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={"reason": "oauth_invalid_response", "statusCode": status},
        )
    access = str(body.get("access_token") or body.get("accessToken") or "").strip()
    if not access:
        provider_error = body.get("error") or body.get("error_description")
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={
                "reason": "oauth_missing_access_token",
                "providerError": str(provider_error)[:120] if provider_error else None,
            },
        )
    refresh = str(
        body.get("refresh_token") or body.get("refreshToken") or ""
    ).strip()
    token_type = str(
        body.get("token_type") or body.get("tokenType") or "Bearer"
    ).strip() or "Bearer"
    scopes = _scope_list(body.get("scope") or body.get("scopes"))
    expires_at: int | None = None
    raw_expires = body.get("expires_in", body.get("expiresIn"))
    if raw_expires is not None:
        try:
            expires_at = int(time.time()) + max(1, int(float(raw_expires)))
        except (TypeError, ValueError):
            expires_at = None
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": token_type,
        "scope": " ".join(scopes),
        "expires_at": expires_at,
    }


def _token_request(
    config: dict[str, Any], data: dict[str, Any], *, action: str,
) -> dict[str, Any]:
    auth = _auth(config)
    url = token_url(auth)
    if not url:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={"reason": "token_url_missing"},
        )
    egress.validate_url(
        url, field="auth.tokenUrl", resolve=False, require_https=None,
        allow_private=_allow_private(config),
    )
    payload = {
        "client_id": client_id(auth),
        "client_secret": client_secret(auth),
        **{key: value for key, value in data.items() if value not in (None, "")},
    }
    fmt = str(auth.get("tokenRequestFormat") or "form").lower()
    if fmt == "json":
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "PolyOpus-OpenAPI/1.0",
        }
    else:
        body = urllib.parse.urlencode(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "PolyOpus-OpenAPI/1.0",
        }
    timeout_raw = auth.get("timeoutSeconds")
    try:
        timeout = float(timeout_raw if timeout_raw is not None else DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    timeout = max(1.0, min(60.0, timeout))
    try:
        response = egress.pinned_http_request(
            "POST", url, body=body, headers=headers, timeout=timeout,
            field="url", max_bytes=TOKEN_RESPONSE_MAX_BYTES,
            allow_private=_allow_private(config),
        )
    except AppError as exc:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={
                "reason": "oauth_token_request_failed",
                "action": action, "errorCode": exc.code,
            },
        ) from exc
    except (TimeoutError, OSError, ValueError) as exc:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={"reason": "oauth_token_request_failed", "action": action},
        ) from exc
    text = response.body.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text) if text else {}
    except ValueError:
        parsed = {}
    if response.status >= 400:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={
                "reason": "oauth_token_http_error",
                "statusCode": int(response.status),
                "action": action,
            },
        )
    return _normalize_tokens(parsed, int(response.status))


def exchange_code(
    config: dict[str, Any], *,
    code: str, redirect_uri: str, code_verifier: str,
) -> dict[str, Any]:
    return _token_request(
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
    config: dict[str, Any], refresh_token: str,
) -> dict[str, Any]:
    tokens = _token_request(
        config,
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
        action="refresh_token",
    )
    if not tokens.get("refresh_token"):
        tokens["refresh_token"] = refresh_token
    return tokens


def revoke_token(
    config: dict[str, Any], token: str,
) -> dict[str, Any]:
    auth = _auth(config)
    url = revoke_url(auth)
    if not url or not token:
        return {"revoked": False, "remote": False}
    egress.validate_url(
        url, field="auth.revokeUrl", resolve=False, require_https=None,
        allow_private=_allow_private(config),
    )
    payload = urllib.parse.urlencode({
        "token": token, "client_id": client_id(auth),
        "client_secret": client_secret(auth),
    }).encode("utf-8")
    response = egress.pinned_http_request(
        "POST", url, body=payload, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        timeout=DEFAULT_TIMEOUT_SECONDS, field="url",
        max_bytes=TOKEN_RESPONSE_MAX_BYTES,
        allow_private=_allow_private(config),
    )
    if response.status >= 400:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            details={
                "reason": "oauth_revoke_failed",
                "statusCode": int(response.status),
            },
        )
    return {"revoked": True, "remote": True, "statusCode": int(response.status)}


__all__ = [
    "build_authorize_url",
    "client_id",
    "client_secret",
    "exchange_code",
    "is_oauth2_config",
    "refresh_access_token",
    "resolve_scopes",
    "revoke_token",
    "validate_config",
]

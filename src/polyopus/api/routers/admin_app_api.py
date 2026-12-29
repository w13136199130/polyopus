"""Admin application settings: env vars, observability, captcha, passkeys,
read-only runtime config and update metadata."""

from __future__ import annotations

import re
from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus import __version__
from polyopus.api.deps import get_db, require_permission
from polyopus.config import (
    current_app_config,
    is_masked_database_url,
    normalize_app_config,
    read_config_database_url,
    read_config_file,
    resolved_config_path,
    seal_config_database_url,
    write_config_file,
)
from polyopus.domains.app_settings import service
from polyopus.domains.audit import service as audit
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/admin/app", tags=["admin"])

_DOMAIN = re.compile(
    r"^(?=.{1,253}$)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}$"
)


class EnvVarCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    value: str = Field(default="", max_length=16_384)
    secret: bool = False


class EnvVarPatchBody(BaseModel):
    value: str | None = Field(default=None, max_length=16_384)
    secret: bool | None = None


class ObservabilityBody(BaseModel):
    enabled: bool = False
    base_url: str = Field(
        default="", validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    public_key: str = Field(
        default="", validation_alias=AliasChoices("publicKey", "public_key"),
    )
    secret_key: str | None = Field(
        default=None, validation_alias=AliasChoices("secretKey", "secret_key"),
    )
    clear_secret: bool = Field(
        default=False,
        validation_alias=AliasChoices("clearSecret", "clear_secret"),
    )


class ObservabilityTestBody(BaseModel):
    base_url: str = Field(
        default="", validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    public_key: str = Field(
        default="", validation_alias=AliasChoices("publicKey", "public_key"),
    )
    secret_key: str | None = Field(
        default=None, validation_alias=AliasChoices("secretKey", "secret_key"),
    )


class CaptchaBody(BaseModel):
    provider: str = "default"


class PasskeyBody(BaseModel):
    login_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("loginEnabled", "login_enabled"),
    )
    rp_id: str = Field(
        default="", validation_alias=AliasChoices("rpId", "rp_id"),
    )
    rp_name: str = Field(
        default="PolyOpus", validation_alias=AliasChoices("rpName", "rp_name"),
    )
    origins: list[str] = Field(default_factory=list)


class HttpsCheckBody(BaseModel):
    domain: str = ""
    staging: bool = False


class AppConfigBody(BaseModel):
    config: dict[str, object]


def _secret(request: Request) -> str:
    return str(request.app.state.settings.secret_key)


def _snapshot(request: Request, user: User, conn: Connection) -> dict[str, object]:
    settings = request.app.state.settings
    app_snapshot = service.snapshot(conn, tenant_id=user.tenant_id)
    config_path = resolved_config_path(settings)
    config_raw = current_app_config(settings, mask_secrets=True)
    return {
        **app_snapshot,
        "envVars": service.list_env_vars(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
        ),
        "config": {
            "readOnly": False,
            "source": "config.json + 环境变量",
            "path": str(config_path),
            "exists": config_path.is_file(),
            "raw": config_raw,
            "deployment": {
                "env": settings.env,
                "dataDir": str(settings.data_dir),
                "workspaceDir": str(settings.workspace_dir),
                "publicBaseUrl": settings.public_base_url,
                "embeddedWorker": settings.embedded_worker,
                "capabilityShadowEnabled": settings.capability_shadow_enabled,
                "capabilitySnapshotRead": settings.capability_snapshot_read,
                "skillPromptMode": settings.skill_prompt_mode,
                "skillMarketMode": settings.skill_market_mode,
                "databasePath": str(settings.resolved_db_path()),
            },
        },
        "update": {
            "currentVersion": __version__,
            "latestVersion": "",
            "updateAvailable": False,
            "channel": "stable",
            "supported": False,
            "mode": "not_integrated",
            "reason": "update_not_integrated",
            "checked": False,
            "autoCheck": False,
            "note": (
                "在线检查更新与一键升级尚未接入；当前版本通过更新代码或重新安装后"
                "重启升级。"
            ),
        },
    }


def _record(
    conn: Connection, user: User, action: str, resource: str, detail: dict[str, object],
) -> None:
    audit.record(
        conn, tenant_id=user.tenant_id, action=action, result="ok",
        actor_id=user.user_id, resource_type="app_settings",
        resource_id=resource, detail=detail,
    )
    conn.commit()


@router.get("")
def app_snapshot(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _snapshot(request, user, conn)


@router.put("/config")
def save_app_config(
    body: AppConfigBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    config_path = resolved_config_path(settings)
    incoming = dict(body.config)
    database = incoming.get("database")
    if isinstance(database, dict):
        next_db = dict(database)
        candidate = str(next_db.get("url") or "").strip()
        if not candidate or is_masked_database_url(candidate):
            next_db["url"] = read_config_database_url(
                read_config_file(config_path), settings.secret_key,
            )
        next_db.pop("url_enc", None)
        incoming["database"] = next_db
    try:
        normalized, _updates = normalize_app_config(incoming, base=settings)
    except ValueError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "config", "reason": str(exc)},
        ) from exc
    sealed = seal_config_database_url(normalized, settings.secret_key)
    write_config_file(config_path, sealed)
    _record(conn, user, "app.config.update", config_path.name, {
        "bindHost": normalized["bind_host"],
        "port": normalized["port"],
        "logLevel": normalized["log_level"],
    })
    return {
        **_snapshot(request, user, conn),
        "saved": True,
        "restartRequired": True,
    }


@router.post("/env-vars", status_code=201)
def create_env_var(
    body: EnvVarCreateBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    saved = service.save_env_var(
        conn, tenant_id=user.tenant_id, name=body.name, value=body.value,
        secret=body.secret, secret_key=_secret(request),
    )
    _record(conn, user, "app.env_var.create", saved["name"],
            {"secret": body.secret})
    return saved


@router.patch("/env-vars/{name}")
def update_env_var(
    name: str,
    body: EnvVarPatchBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    existing = next((
        item for item in service.list_env_vars(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
        ) if item["name"] == name
    ), None)
    if existing is None:
        from polyopus.platform.errors import AppError

        raise AppError("NOT_FOUND", details={"name": name})
    if body.value is None:
        value = service.reveal_env_var(
            conn, tenant_id=user.tenant_id, name=name, secret_key=_secret(request),
        )
    else:
        value = body.value
    saved = service.save_env_var(
        conn, tenant_id=user.tenant_id, name=name, value=value,
        secret=existing["secret"] if body.secret is None else body.secret,
        secret_key=_secret(request),
    )
    _record(conn, user, "app.env_var.update", name,
            {"secret": saved["secret"]})
    return saved


@router.delete("/env-vars/{name}")
def delete_env_var(
    name: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.delete_env_var(conn, tenant_id=user.tenant_id, name=name)
    _record(conn, user, "app.env_var.delete", name, {})
    return {"ok": True, "name": name}


@router.post("/env-vars/{name}/reveal")
def reveal_env_var(
    name: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "name": name,
        "value": service.reveal_env_var(
            conn, tenant_id=user.tenant_id, name=name, secret_key=_secret(request),
        ),
    }


@router.put("/observability")
def save_observability(
    body: ObservabilityBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.save_observability(
        conn, tenant_id=user.tenant_id, enabled=body.enabled,
        base_url=body.base_url, public_key=body.public_key,
        secret_key_value=body.secret_key, clear_secret=body.clear_secret,
        secret_key=_secret(request), by=user.user_id,
    )
    _record(conn, user, "app.observability.update", "langfuse",
            {"enabled": body.enabled})
    return _snapshot(request, user, conn)


@router.post("/observability/test")
def test_observability(
    body: ObservabilityTestBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.test_observability(
        conn, tenant_id=user.tenant_id, base_url=body.base_url,
        public_key=body.public_key, secret_key_value=body.secret_key,
        secret_key=_secret(request),
    )


@router.post("/observability/reveal-key")
def reveal_observability_key(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "secretKey": service.reveal_observability_key(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
        )
    }


@router.put("/captcha")
def save_captcha(
    body: CaptchaBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.save_captcha(
        conn, tenant_id=user.tenant_id, provider=body.provider, by=user.user_id,
    )
    _record(conn, user, "app.captcha.update", body.provider, {})
    return _snapshot(request, user, conn)


@router.put("/passkeys")
def save_passkeys(
    body: PasskeyBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.save_passkeys(
        conn, tenant_id=user.tenant_id, login_enabled=body.login_enabled,
        rp_id=body.rp_id, rp_name=body.rp_name, origins=body.origins,
        by=user.user_id,
    )
    _record(conn, user, "app.passkeys.update", "webAuthn",
            {"loginEnabled": body.login_enabled})
    return _snapshot(request, user, conn)


@router.post("/https/check")
def check_https(
    body: HttpsCheckBody,
    request: Request,
    _user: User = Depends(require_permission("admin:write")),
) -> dict[str, object]:
    settings = request.app.state.settings
    domain = body.domain.strip().lower()
    valid_domain = bool(_DOMAIN.match(domain))
    public = settings.public_base_url.rstrip("/")
    public_https = public.startswith("https://")
    public_host = ""
    if "://" in public:
        public_host = public.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0].lower()
    checks = [
        {
            "id": "check",
            "label": "检查",
            "status": "ok" if valid_domain else "warn",
            "detail": "域名格式有效" if valid_domain else "请填写有效域名",
        },
        {
            "id": "dns",
            "label": "挑战",
            "status": "pending",
            "detail": "未执行 DNS 查询或 ACME HTTP-01 挑战（内置 ACME 未接入）",
        },
        {
            "id": "issue",
            "label": "签发",
            "status": "pending",
            "detail": "不会在本实例签发证书；请使用 Nginx / Caddy 等反向代理申请",
        },
        {
            "id": "install",
            "label": "安装",
            "status": "ok" if public_https else "warn",
            "detail": (
                f"PUBLIC_BASE_URL 已配置为 HTTPS：{public}（实例 TLS enabled="
                f"{bool(settings.tls_enabled)}）"
                if public_https else "当前 PUBLIC_BASE_URL 不是 HTTPS"
            ),
        },
        {
            "id": "restart",
            "label": "重启",
            "status": "pending",
            "detail": "修改代理/DNS 配置后需由部署流程重启反向代理（本检查不会重启）",
        },
        {
            "id": "active",
            "label": "生效",
            "status": "ok" if public_https and (not public_host or public_host == domain) else "warn",
            "detail": (
                "公网地址与域名一致"
                if public_https and (not public_host or public_host == domain)
                else "请将 PUBLIC_BASE_URL 设置为该域名的 HTTPS 地址"
            ),
        },
    ]
    return {
        "ok": valid_domain and public_https and (not public_host or public_host == domain),
        "supported": False,
        "localCheckSupported": True,
        "reason": "acme_not_integrated",
        "mode": "local_configuration_check",
        "acmeIntegrated": False,
        "certificateIssued": False,
        "stagingRequested": bool(body.staging),
        "steps": checks,
        "message": (
            "仅检查本地域名格式与 PUBLIC_BASE_URL 配置，不会申请或安装 Let's Encrypt "
            "证书；请由反向代理终结 TLS，并在部署环境设置 PUBLIC_BASE_URL。"
        ),
    }


@router.get("/update")
def check_update(
    _user: User = Depends(require_permission("admin:write")),
) -> dict[str, object]:
    return {
        "currentVersion": __version__,
        "latestVersion": "",
        "updateAvailable": False,
        "channel": "stable",
        "supported": False,
        "mode": "not_integrated",
        "reason": "update_not_integrated",
        "checked": False,
        "autoCheck": False,
        "checkedAt": None,
        "note": (
            "在线检查更新与一键升级尚未接入；当前版本通过更新代码或重新安装后"
            "重启升级。"
        ),
    }

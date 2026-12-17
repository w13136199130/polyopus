"""Runtime configuration: environment / .env plus optional config.json overlay."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

_LOG_LEVELS = {"debug", "info", "warning", "warn", "error"}
DEFAULT_INSECURE_SECRET = "dev-insecure-change-me"
_DEV_ENVS = frozenset({"dev", "development", "test", "testing", "local"})


def validate_runtime_settings(settings: Settings) -> None:
    """Refuse obvious insecure production startup configurations."""
    env = (settings.env or "dev").strip().lower()
    key = (settings.secret_key or "").strip()
    if env not in _DEV_ENVS and (not key or key == DEFAULT_INSECURE_SECRET):
        raise RuntimeError(
            "POLY_SECRET_KEY must be set to a strong private value before "
            f"starting with POLY_ENV={settings.env!r}"
        )


class Settings(BaseSettings):
    """Instance-level settings. `POLY_` prefix maps to env vars."""

    model_config = SettingsConfigDict(
        env_prefix="POLY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "dev"
    data_dir: Path = Path("data")
    db_path: Path = Path("data/polyopus.db")
    secret_key: str = DEFAULT_INSECURE_SECRET
    model_base_url: str = ""
    model_api_key: str = ""
    model_name: str = ""
    workspace_dir: Path = Path("data/workspace")
    # Skill market: SkillHub remote by default. `local` is an explicit offline
    # mode for development/tests; remote failures never fall back silently.
    skill_market_mode: Literal["hub", "local"] = "hub"
    skill_market_origin: str = "https://api.skillhub.cn"
    skill_hub_timeout_seconds: float = 10.0
    skill_hub_download_timeout_seconds: float = 30.0
    # Expert package catalog (Octop-compatible /api/market/experts).
    expert_market_origin: str = "https://octop.cloud"
    expert_market_timeout_seconds: float = 8.0
    # Optional local skill-market catalog; empty uses the bundled catalog.
    skill_market_dir: Path | None = None
    embedded_worker: bool = True
    # CAP-03: compute the capability resolver alongside the engine read path
    # and log differences. Log-only; never changes a turn.
    capability_shadow_enabled: bool = True
    # CAP-10: pinned threads read model/tools/subagents from the published
    # capabilities_json. Disable to fall back to the live tables.
    capability_snapshot_read: bool = True
    access_ttl_seconds: int = 8 * 3600
    session_ttl_seconds: int = 30 * 86400
    # absolute link base for outbound replies (V05-08); the reply payload's
    # `link` is `{public_base_url}/tasks?ticketId=...`
    public_base_url: str = "http://127.0.0.1:8000"
    # V05-18: instance-wide daily cost ceiling in micros; 0 disables it.
    daily_cost_budget_micros: int = 0
    # How long a tool approval stays answerable before it auto-denies.
    approval_ttl_seconds: int = 10 * 60
    # V1-06: audit retention (docs/31 says 12 months); 0 keeps forever.
    audit_retention_days: int = 365

    # Application config overlay / editable config file.
    config_file: Path = Path("config.json")
    bind_host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "info"
    max_upload_mb: int = 10
    default_timezone: str = "Asia/Shanghai"
    cors_origins: list[str] = []
    login_max_attempts: int = 5
    login_lockout_seconds: int = 900
    enable_dashboard: bool = True
    enable_api_docs: bool = True
    require_setup_password: bool = True
    tls_enabled: bool = False
    tls_acme_staging: bool = False
    tls_mode: str = ""
    tls_http_port: int = 80
    tls_cert_file: str = ""
    tls_key_file: str = ""
    tls_issued_at: str = ""
    tls_expires_at: str = ""
    tls_domains: list[str] = []

    def resolved_db_path(self) -> Path:
        """Absolute DB path; `db_path` wins over `data_dir`."""
        if self.db_path.is_absolute():
            return self.db_path
        return (Path.cwd() / self.db_path).resolve()


def resolved_config_path(settings: Settings | None = None) -> Path:
    raw = settings.config_file if settings is not None else Path(
        os.environ.get("POLY_CONFIG_FILE", "config.json")
    )
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path


def app_config_json(settings: Settings) -> dict[str, Any]:
    return {
        "bind_host": settings.bind_host,
        "port": settings.port,
        "log_level": settings.log_level,
        "max_upload_mb": settings.max_upload_mb,
        "default_timezone": settings.default_timezone,
        "cors_origins": list(settings.cors_origins),
        "access_token_ttl_seconds": settings.access_ttl_seconds,
        "session_ttl_seconds": settings.session_ttl_seconds,
        "approval_ttl_seconds": settings.approval_ttl_seconds,
        "audit_retention_days": settings.audit_retention_days,
        "daily_cost_budget_micros": settings.daily_cost_budget_micros,
        "login_max_attempts": settings.login_max_attempts,
        "login_lockout_seconds": settings.login_lockout_seconds,
        "enable_dashboard": settings.enable_dashboard,
        "enable_api_docs": settings.enable_api_docs,
        "require_setup_password": settings.require_setup_password,
        "database": {
            "driver": "sqlite",
            "sqlite_path": str(settings.db_path),
        },
        "tls": {
            "enabled": settings.tls_enabled,
            "acme_staging": settings.tls_acme_staging,
            "mode": settings.tls_mode,
            "http_port": settings.tls_http_port,
            "cert_file": settings.tls_cert_file,
            "key_file": settings.tls_key_file,
            "issued_at": settings.tls_issued_at,
            "expires_at": settings.tls_expires_at,
            "domains": list(settings.tls_domains),
        },
    }


def _int(value: Any, field: str, *, low: int = 0, high: int = 10**12) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    if value < low or value > high:
        raise ValueError(f"{field} out of range")
    return value


def _bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be boolean")
    return value


def _str(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    clean = value.strip()
    if not clean and not allow_empty:
        raise ValueError(f"{field} is required")
    return clean


def _str_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field} items must be strings")
        clean = item.strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def normalize_app_config(
    payload: dict[str, Any], *, base: Settings | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a config.json payload. Returns (normalized json, Settings updates)."""
    defaults = app_config_json(base or Settings())
    if not isinstance(payload, dict):
        raise ValueError("config must be an object")
    merged: dict[str, Any] = {
        **defaults,
        **{key: payload[key] for key in payload if key not in ("database", "tls")},
    }
    raw_db = payload.get("database", defaults["database"])
    if not isinstance(raw_db, dict):
        raise ValueError("database must be an object")
    database = {**defaults["database"], **raw_db}
    raw_tls = payload.get("tls", defaults["tls"])
    if not isinstance(raw_tls, dict):
        raise ValueError("tls must be an object")
    tls = {**defaults["tls"], **raw_tls}
    if str(database.get("driver") or "sqlite") != "sqlite":
        raise ValueError("database.driver must be sqlite")
    sqlite_path = _str(database.get("sqlite_path"), "database.sqlite_path")
    log_level = _str(merged.get("log_level"), "log_level").lower()
    if log_level not in _LOG_LEVELS:
        raise ValueError("log_level must be debug|info|warning|error")
    if log_level == "warn":
        log_level = "warning"
    cors_origins = _str_list(merged.get("cors_origins"), "cors_origins")
    for origin in cors_origins:
        if not origin.startswith(("http://", "https://")):
            raise ValueError("cors_origins must contain http(s) origins")
    normalized: dict[str, Any] = {
        "bind_host": _str(merged.get("bind_host"), "bind_host"),
        "port": _int(merged.get("port"), "port", low=1, high=65535),
        "log_level": log_level,
        "max_upload_mb": _int(merged.get("max_upload_mb"), "max_upload_mb", low=1, high=1024),
        "default_timezone": _str(merged.get("default_timezone"), "default_timezone"),
        "cors_origins": cors_origins,
        "access_token_ttl_seconds": _int(
            merged.get("access_token_ttl_seconds"), "access_token_ttl_seconds", low=1,
        ),
        "session_ttl_seconds": _int(
            merged.get("session_ttl_seconds"), "session_ttl_seconds", low=1,
        ),
        "approval_ttl_seconds": _int(
            merged.get("approval_ttl_seconds"), "approval_ttl_seconds", low=1,
        ),
        "audit_retention_days": _int(
            merged.get("audit_retention_days"), "audit_retention_days",
        ),
        "daily_cost_budget_micros": _int(
            merged.get("daily_cost_budget_micros"), "daily_cost_budget_micros",
        ),
        "login_max_attempts": _int(
            merged.get("login_max_attempts"), "login_max_attempts", low=1, high=100,
        ),
        "login_lockout_seconds": _int(
            merged.get("login_lockout_seconds"), "login_lockout_seconds", low=1,
        ),
        "enable_dashboard": _bool(merged.get("enable_dashboard"), "enable_dashboard"),
        "enable_api_docs": _bool(merged.get("enable_api_docs"), "enable_api_docs"),
        "require_setup_password": _bool(
            merged.get("require_setup_password"), "require_setup_password",
        ),
        "database": {"driver": "sqlite", "sqlite_path": sqlite_path},
        "tls": {
            "enabled": _bool(tls.get("enabled"), "tls.enabled"),
            "acme_staging": _bool(tls.get("acme_staging"), "tls.acme_staging"),
            "mode": _str(tls.get("mode"), "tls.mode", allow_empty=True),
            "http_port": _int(tls.get("http_port"), "tls.http_port", low=1, high=65535),
            "cert_file": _str(tls.get("cert_file"), "tls.cert_file", allow_empty=True),
            "key_file": _str(tls.get("key_file"), "tls.key_file", allow_empty=True),
            "issued_at": _str(tls.get("issued_at"), "tls.issued_at", allow_empty=True),
            "expires_at": _str(tls.get("expires_at"), "tls.expires_at", allow_empty=True),
            "domains": _str_list(tls.get("domains"), "tls.domains"),
        },
    }
    updates: dict[str, Any] = {
        "bind_host": normalized["bind_host"],
        "port": normalized["port"],
        "log_level": normalized["log_level"],
        "max_upload_mb": normalized["max_upload_mb"],
        "default_timezone": normalized["default_timezone"],
        "cors_origins": normalized["cors_origins"],
        "access_ttl_seconds": normalized["access_token_ttl_seconds"],
        "session_ttl_seconds": normalized["session_ttl_seconds"],
        "approval_ttl_seconds": normalized["approval_ttl_seconds"],
        "audit_retention_days": normalized["audit_retention_days"],
        "daily_cost_budget_micros": normalized["daily_cost_budget_micros"],
        "login_max_attempts": normalized["login_max_attempts"],
        "login_lockout_seconds": normalized["login_lockout_seconds"],
        "enable_dashboard": normalized["enable_dashboard"],
        "enable_api_docs": normalized["enable_api_docs"],
        "require_setup_password": normalized["require_setup_password"],
        "db_path": Path(sqlite_path),
        "tls_enabled": normalized["tls"]["enabled"],
        "tls_acme_staging": normalized["tls"]["acme_staging"],
        "tls_mode": normalized["tls"]["mode"],
        "tls_http_port": normalized["tls"]["http_port"],
        "tls_cert_file": normalized["tls"]["cert_file"],
        "tls_key_file": normalized["tls"]["key_file"],
        "tls_issued_at": normalized["tls"]["issued_at"],
        "tls_expires_at": normalized["tls"]["expires_at"],
        "tls_domains": normalized["tls"]["domains"],
    }
    return normalized, updates


def read_config_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def write_config_file(path: Path, config: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def current_app_config(settings: Settings) -> dict[str, Any]:
    """Displayed config: defaults from current settings overlaid by config.json."""
    base = app_config_json(settings)
    raw = read_config_file(resolved_config_path(settings))
    if raw is None:
        return base
    try:
        normalized, _updates = normalize_app_config(
            {**base, **raw, "database": {**base["database"], **raw.get("database", {})}
             if isinstance(raw.get("database"), dict) else base["database"],
             "tls": {**base["tls"], **raw.get("tls", {})}
             if isinstance(raw.get("tls"), dict) else base["tls"]},
            base=settings,
        )
        return normalized
    except ValueError:
        return base


def load_settings() -> Settings:
    base = Settings()
    path = resolved_config_path(base)
    raw = read_config_file(path)
    if raw is None:
        return base
    try:
        _normalized, updates = normalize_app_config(raw, base=base)
    except ValueError:
        return base
    return base.model_copy(update=updates)

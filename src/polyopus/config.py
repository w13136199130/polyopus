"""Runtime configuration: environment / .env plus optional config.json overlay."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

_LOG_LEVELS = {"debug", "info", "warning", "warn", "error"}
DEFAULT_INSECURE_SECRET = "dev-insecure-change-me"
_DEV_ENVS = frozenset({"dev", "development", "test", "testing", "local"})


def is_dev_env(env: str | None = None) -> bool:
    """True only for an explicit dev/test environment.

    An unset ``POLY_ENV`` is production: security relaxations (weak secret,
    fake model, plaintext cookies, unsigned webhooks) require an explicit
    opt-in instead of being the default.
    """
    value = env if env is not None else (os.environ.get("POLY_ENV") or "")
    return value.strip().lower() in _DEV_ENVS


def validate_runtime_settings(settings: Settings) -> None:
    """Refuse obvious insecure production startup configurations."""
    env = (settings.env or "production").strip().lower()
    key = (settings.secret_key or "").strip()
    if env not in _DEV_ENVS and (not key or key == DEFAULT_INSECURE_SECRET):
        raise RuntimeError(
            "POLY_SECRET_KEY must be set to a strong private value before "
            f"starting with POLY_ENV={settings.env!r}"
        )
    if env not in _DEV_ENVS and settings.allow_fake_model:
        raise RuntimeError(
            "POLY_ALLOW_FAKE_MODEL is only allowed in dev/test environments "
            f"(POLY_ENV={settings.env!r}); configure a real model provider"
        )
    driver = (getattr(settings, "db_driver", "sqlite") or "sqlite").strip().lower()
    if driver not in ("sqlite", "sqlite3", "postgres", "postgresql", "pg"):
        raise RuntimeError(f"unsupported POLY_DB_DRIVER={driver!r}")
    if driver in ("postgres", "postgresql", "pg"):
        url = str(getattr(settings, "database_url", "") or "").strip()
        if not url.startswith(("postgresql://", "postgres://")):
            raise RuntimeError(
                "POLY_DB_DRIVER=postgresql requires POLY_DATABASE_URL=postgresql://..."
            )


class Settings(BaseSettings):
    """Instance-level settings. `POLY_` prefix maps to env vars."""

    model_config = SettingsConfigDict(
        env_prefix="POLY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "production"
    data_dir: Path = Path("data")
    db_path: Path = Path("data/polyopus.db")
    secret_key: str = DEFAULT_INSECURE_SECRET
    # LV1-03 keyring: stable id/version for the active master key and a JSON
    # map (or kid=secret list) of previous keys kept for decrypt/migration.
    secret_key_id: str = ""
    secret_key_version: int = 1
    secret_keyring: str = ""
    # P2-07: JSON map (or signer=key list) of trusted external Ed25519 public
    # keys for plugin manifest signatures. The built-in "local" signer key is
    # derived from secret_key; external signers must be explicitly configured.
    plugin_trusted_keys: str = ""
    # LV2-02: SQLite remains the single-node default; PostgreSQL is opt-in
    # for dual-run/shadow evaluation and multi-instance deployments.
    db_driver: str = "sqlite"
    database_url: str = ""
    # D-14: external ACP executor launch commands (empty = not configured).
    # Commands are admin/provisioning configuration, never user input.
    codex_executor_command: str = ""
    claude_code_executor_command: str = ""
    dsh_executor_command: str = ""
    acp_executor_timeout_seconds: int = 900
    acp_executor_env: dict[str, str] = {}
    # LV2-06: optional OCR backend for scanned PDFs. `auto` prefers a configured
    # remote OCR service, then local PaddleOCR, then Tesseract; `none` disables
    # OCR and keeps the honest `ocr_required` error.
    ocr_backend: Literal["auto", "none", "remote", "paddleocr", "tesseract"] = "auto"
    ocr_remote_url: str = ""
    ocr_remote_api_key: str = ""
    ocr_remote_timeout_seconds: float = 30.0
    ocr_max_pages: int = 50
    ocr_languages: str = "chi_sim+eng"
    # N-07: per-document parse memory budget; over-limit documents are recorded
    # as failed(RESOURCE) instead of taking down the worker.
    knowledge_doc_max_memory_bytes: int = 64_000_000
    # LV2-06: optional remote rerank endpoint; retrieval always keeps the
    # lexical/pre-fusion order as fallback when rerank is off or fails.
    rerank_url: str = ""
    rerank_api_key: str = ""
    rerank_model: str = ""
    rerank_timeout_seconds: float = 8.0
    model_base_url: str = ""
    model_api_key: str = ""
    model_name: str = ""
    # P1-08: one total deadline and one idle timeout across every attempt.
    model_total_timeout_seconds: float = 120.0
    model_idle_timeout_seconds: float = 30.0
    # P1-09: per report-extraction run governance (0 = unlimited for cost/time).
    report_run_max_calls: int = 200
    report_run_max_tokens: int = 1_000_000
    report_run_max_cost_micros: int = 0
    report_run_max_seconds: float = 1800.0
    # P2-01: FakeModel is opt-in for dev/test only; production fail-fast.
    allow_fake_model: bool = False
    workspace_dir: Path = Path("data/workspace")
    # LV3-04 DR: encrypted backup copies can be replicated offsite (directory
    # or S3-compatible object storage) after the local encrypted snapshot.
    backup_offsite_dir: Path | None = None
    backup_s3_bucket: str = ""
    backup_s3_prefix: str = "polyopus-backups"
    backup_s3_endpoint: str = ""
    backup_s3_region: str = ""
    backup_s3_access_key: str = ""
    backup_s3_secret_access_key: str = ""
    # D-19: in-app restore drill cadence (records audit `backup.drill`).
    backup_drill_interval_days: int = 90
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
    # O-04: turn worker threads inside the embedding process (1..32); turns
    # on the same thread never run concurrently, different threads do.
    turn_worker_concurrency: int = 1
    # CAP-03: compute the capability resolver alongside the engine read path
    # and log differences. Log-only; never changes a turn.
    capability_shadow_enabled: bool = True
    # CAP-10: pinned threads read model/tools/subagents from the published
    # capabilities_json. Disable to fall back to the live tables.
    capability_snapshot_read: bool = True
    # D-06: progressive skill disclosure default. `full` restores the legacy
    # prompt that injected complete SKILL.md bodies (migration fallback only).
    skill_prompt_mode: Literal["index", "full"] = "index"
    access_ttl_seconds: int = 8 * 3600
    session_ttl_seconds: int = 30 * 86400
    # Concurrent tabs may present the same refresh token milliseconds apart.
    # Let that narrow grace window mint sibling sessions; real replay after
    # the window still burns the whole session family.
    refresh_grace_seconds: int = 10
    # absolute link base for outbound replies (V05-08); the reply payload's
    # `link` is `{public_base_url}/tasks?ticketId=...`
    public_base_url: str = "http://127.0.0.1:8000"
    # V05-18: instance-wide daily cost ceiling in micros; 0 disables it.
    daily_cost_budget_micros: int = 0
    # How long a tool approval stays answerable before it auto-denies.
    approval_ttl_seconds: int = 10 * 60
    # V1-06: audit retention (docs/31 says 12 months); 0 keeps forever.
    audit_retention_days: int = 365
    # O-16: stream delta merge window and event/tool-call retention.
    stream_delta_batch_deltas: int = 4
    stream_delta_flush_ms: int = 80
    event_retention_days: int = 0
    tool_call_retention_days: int = 0
    # O-17: outbox lost-reply reconcile cadence (0 = every tick).
    outbox_reconcile_interval_seconds: float = 30.0
    # O-18: graceful shutdown waits this long for running work before
    # cancelling it, then joins worker threads for at most the second bound.
    shutdown_grace_seconds: float = 4.0
    shutdown_join_timeout_seconds: float = 4.0

    # Application config overlay / editable config file.
    config_file: Path = Path("config.json")
    bind_host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "info"
    max_upload_mb: int = 10
    cors_origins: list[str] = []
    # LV1-02 global API rate limit (sliding window per identity + route); 0 disables.
    api_rate_limit_per_minute: int = 600
    api_rate_limit_window_seconds: int = 60
    # LV1-05 bounded async tool execution quotas (per process / tenant / turn).
    async_tool_max_workers: int = 8
    async_tool_max_per_tenant: int = 4
    async_tool_max_per_turn: int = 2
    # O-15 backpressure and fairness. 0 disables a limit.
    max_pending_turns_per_tenant: int = 200
    max_pending_turns_global: int = 1000
    queue_retry_after_seconds: int = 5
    team_max_concurrent_per_run: int = 32
    team_max_concurrent_per_tenant: int = 64
    team_max_pending_per_tenant: int = 100
    subagent_max_concurrent_per_parent: int = 3
    subagent_max_concurrent_per_tenant: int = 8
    # LV1-06A/B plugin sandbox mode and OS resource limits.
    plugin_sandbox_mode: Literal["auto", "process", "container", "wasm"] = "auto"
    plugin_sandbox_memory_mb: int = 256
    plugin_sandbox_cpu_seconds: int = 60
    plugin_sandbox_max_processes: int = 16
    plugin_sandbox_image: str = "python:3.12-slim"
    # LV1-06C: high-assurance OCI runtime (auto|default|runc|runsc|kata-runtime|kata|firecracker)
    plugin_sandbox_oci_runtime: str = "auto"
    login_max_attempts: int = 5
    login_lockout_seconds: int = 900
    enable_dashboard: bool = True
    enable_api_docs: bool = False
    # O-08b/O-26: demo-only builtin tools (e.g. demo.sleep) are visible only
    # in explicit dev/test environments or when an operator opts in.
    enable_demo_tools: bool = False
    # P1-04: optional bearer token for scrapers hitting /metrics from a
    # non-loopback address. Empty means loopback or admin auth only.
    metrics_token: str = ""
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

    def resolved_database_target(self) -> Any:
        """SQLite target by default; PostgreSQL URL when explicitly configured."""
        from polyopus.platform.db.dialect import DatabaseTarget, dialect_of_dsn

        url = (self.database_url or "").strip()
        driver = (self.db_driver or "sqlite").strip().lower()
        if url and dialect_of_dsn(url) == "postgresql":
            return DatabaseTarget("postgresql", url=url)
        if driver in ("postgres", "postgresql", "pg"):
            if not url:
                raise RuntimeError(
                    "POLY_DB_DRIVER=postgresql requires POLY_DATABASE_URL"
                )
            return DatabaseTarget("postgresql", url=url)
        if driver not in ("sqlite", "sqlite3"):
            raise RuntimeError(f"unsupported POLY_DB_DRIVER={driver!r}")
        return DatabaseTarget("sqlite", sqlite_path=self.resolved_db_path())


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
        "cors_origins": list(settings.cors_origins),
        "access_token_ttl_seconds": settings.access_ttl_seconds,
        "session_ttl_seconds": settings.session_ttl_seconds,
        "approval_ttl_seconds": settings.approval_ttl_seconds,
        "audit_retention_days": settings.audit_retention_days,
        "daily_cost_budget_micros": settings.daily_cost_budget_micros,
        "skill_prompt_mode": settings.skill_prompt_mode,
        "login_max_attempts": settings.login_max_attempts,
        "login_lockout_seconds": settings.login_lockout_seconds,
        "enable_dashboard": settings.enable_dashboard,
        "enable_api_docs": settings.enable_api_docs,
        "database": {
            "driver": settings.db_driver,
            "sqlite_path": str(settings.db_path),
            "url": settings.database_url,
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
    driver = str(database.get("driver") or "sqlite").strip().lower()
    if driver == "postgres":
        driver = "postgresql"
    if driver not in ("sqlite", "postgresql"):
        raise ValueError("database.driver must be sqlite or postgresql")
    sqlite_path = _str(
        database.get("sqlite_path") or str((base or Settings()).db_path),
        "database.sqlite_path",
    )
    database_url = _str(
        database.get("url") or database.get("database_url") or "",
        "database.url", allow_empty=True,
    )
    if driver == "postgresql":
        if not database_url.startswith(("postgresql://", "postgres://")):
            raise ValueError(
                "database.url must start with postgresql:// when driver is postgresql"
            )
    log_level = _str(merged.get("log_level"), "log_level").lower()
    if log_level not in _LOG_LEVELS:
        raise ValueError("log_level must be debug|info|warning|error")
    if log_level == "warn":
        log_level = "warning"
    cors_origins = _str_list(merged.get("cors_origins"), "cors_origins")
    skill_prompt_mode = _str(
        merged.get("skill_prompt_mode", "index"), "skill_prompt_mode",
    ).lower()
    if skill_prompt_mode not in ("index", "full"):
        raise ValueError("skill_prompt_mode must be index|full")
    for origin in cors_origins:
        if not origin.startswith(("http://", "https://")):
            raise ValueError("cors_origins must contain http(s) origins")
    normalized: dict[str, Any] = {
        "bind_host": _str(merged.get("bind_host"), "bind_host"),
        "port": _int(merged.get("port"), "port", low=1, high=65535),
        "log_level": log_level,
        "max_upload_mb": _int(merged.get("max_upload_mb"), "max_upload_mb", low=1, high=1024),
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
        "skill_prompt_mode": skill_prompt_mode,
        "login_max_attempts": _int(
            merged.get("login_max_attempts"), "login_max_attempts", low=1, high=100,
        ),
        "login_lockout_seconds": _int(
            merged.get("login_lockout_seconds"), "login_lockout_seconds", low=1,
        ),
        "enable_dashboard": _bool(merged.get("enable_dashboard"), "enable_dashboard"),
        "enable_api_docs": _bool(merged.get("enable_api_docs"), "enable_api_docs"),
        "database": {
            "driver": driver, "sqlite_path": sqlite_path,
            "url": database_url,
        },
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
        "cors_origins": normalized["cors_origins"],
        "access_ttl_seconds": normalized["access_token_ttl_seconds"],
        "session_ttl_seconds": normalized["session_ttl_seconds"],
        "approval_ttl_seconds": normalized["approval_ttl_seconds"],
        "audit_retention_days": normalized["audit_retention_days"],
        "daily_cost_budget_micros": normalized["daily_cost_budget_micros"],
        "skill_prompt_mode": normalized["skill_prompt_mode"],
        "login_max_attempts": normalized["login_max_attempts"],
        "login_lockout_seconds": normalized["login_lockout_seconds"],
        "enable_dashboard": normalized["enable_dashboard"],
        "enable_api_docs": normalized["enable_api_docs"],
        "db_path": Path(sqlite_path),
        "db_driver": driver,
        # Keep both connection profiles in config.json, but only apply the
        # PostgreSQL URL when the selected driver is PostgreSQL.
        "database_url": database_url if driver == "postgresql" else "",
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
    except (OSError, ValueError) as exc:
        raise ValueError(f"config file {path} is corrupt or unreadable") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"config file {path} must contain a JSON object")
    return raw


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


def mask_database_url(url: str) -> str:
    text = str(url or "")
    if "://" not in text or "@" not in text:
        return text
    scheme, rest = text.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


def is_masked_database_url(url: str) -> bool:
    return ":***@" in str(url or "")


def read_config_database_url(raw: dict[str, Any] | None, secret_key: str) -> str:
    """Return the plaintext PostgreSQL URL from a config.json object."""
    if not isinstance(raw, dict):
        return ""
    database = raw.get("database")
    if not isinstance(database, dict):
        return ""
    sealed = str(database.get("url_enc") or "").strip()
    if sealed:
        from polyopus.platform.security import secretbox

        try:
            return secretbox.decrypt(sealed, secret_key, purpose="settings")
        except Exception:  # noqa: BLE001 - corrupt/rotated token stays unusable
            return ""
    url = str(database.get("url") or "").strip()
    return "" if is_masked_database_url(url) else url


def open_config_database_url(
    raw: dict[str, Any], secret_key: str,
) -> dict[str, Any]:
    """Decrypt url_enc into database.url for Settings normalization."""
    database = raw.get("database")
    if not isinstance(database, dict) or not database.get("url_enc"):
        return raw
    opened = dict(raw)
    next_db = dict(database)
    next_db["url"] = read_config_database_url(raw, secret_key)
    next_db.pop("url_enc", None)
    opened["database"] = next_db
    return opened


def seal_config_database_url(
    config: dict[str, Any], secret_key: str,
) -> dict[str, Any]:
    """Encrypt database.url at rest and keep only a masked display copy."""
    from polyopus.platform.security import secretbox

    sealed = dict(config)
    database = sealed.get("database")
    if not isinstance(database, dict):
        return sealed
    next_db = dict(database)
    url = str(next_db.get("url") or "").strip()
    existing_sealed = str(next_db.get("url_enc") or "").strip()
    if url and not is_masked_database_url(url):
        next_db["url_enc"] = secretbox.encrypt(
            url, secret_key, purpose="settings",
        )
        next_db["url"] = mask_database_url(url)
    elif url and is_masked_database_url(url) and existing_sealed:
        next_db["url_enc"] = existing_sealed
    else:
        next_db.pop("url_enc", None)
        next_db["url"] = ""
    sealed["database"] = next_db
    return sealed


def deployment_fingerprint(settings: Settings) -> str:
    """Stable fingerprint of settings that must match across instances."""
    from polyopus.platform.security import secretbox

    target = settings.resolved_database_target()
    keyring = secretbox.Keyring.from_settings(settings)
    url = str(getattr(target, "url", "") or "")
    target_hash = hashlib.sha256(url.encode("utf-8")).hexdigest() if url else ""
    payload = {
        "env": settings.env,
        "databaseDialect": target.dialect,
        "databaseTargetHash": target_hash,
        "sqlitePath": (
            str(settings.resolved_db_path())
            if target.dialect == "sqlite" else ""
        ),
        "secretKeyId": keyring.active.kid,
        "secretKeyVersion": keyring.active.version,
        "publicBaseUrl": settings.public_base_url,
        "skillPromptMode": settings.skill_prompt_mode,
        "skillMarketMode": settings.skill_market_mode,
        "capabilityShadow": bool(settings.capability_shadow_enabled),
        "capabilitySnapshotRead": bool(settings.capability_snapshot_read),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def deployment_diagnostics(settings: Settings) -> dict[str, Any]:
    """Non-secret deployment fingerprints and runtime target summary."""
    from polyopus.platform.security import secretbox

    target = settings.resolved_database_target()
    keyring = secretbox.Keyring.from_settings(settings)
    return {
        "databaseDriver": target.dialect,
        "databaseTarget": target.describe(),
        "keyId": keyring.active.kid,
        "keyVersion": keyring.active.version,
        "configFingerprint": deployment_fingerprint(settings),
        "configPath": str(resolved_config_path(settings)),
        "configExists": resolved_config_path(settings).is_file(),
    }


def current_app_config(
    settings: Settings, *, mask_secrets: bool = False,
) -> dict[str, Any]:
    """Displayed config: defaults from current settings overlaid by config.json."""
    base = app_config_json(settings)
    raw = read_config_file(resolved_config_path(settings))
    if raw is None:
        return base
    raw = open_config_database_url(raw, settings.secret_key)
    normalized, _updates = normalize_app_config(
        {**base, **raw, "database": {**base["database"], **raw.get("database", {})}
         if isinstance(raw.get("database"), dict) else base["database"],
         "tls": {**base["tls"], **raw.get("tls", {})}
         if isinstance(raw.get("tls"), dict) else base["tls"]},
        base=settings,
    )
    if mask_secrets and isinstance(normalized.get("database"), dict):
        next_db = dict(normalized["database"])
        url = str(next_db.get("url") or "")
        next_db["url"] = mask_database_url(url) if url else ""
        next_db["urlConfigured"] = bool(url)
        next_db["urlMasked"] = mask_database_url(url) if url else ""
        normalized = {**normalized, "database": next_db}
    return normalized


def _configure_secretbox(settings: Settings) -> Settings:
    from polyopus.platform.security import secretbox

    secretbox.configure_from_settings(settings)
    return settings


def load_settings() -> Settings:
    base = _configure_secretbox(Settings())
    path = resolved_config_path(base)
    raw = read_config_file(path)
    if raw is None:
        return base
    raw = open_config_database_url(raw, base.secret_key)
    try:
        _normalized, updates = normalize_app_config(raw, base=base)
    except ValueError as exc:
        raise RuntimeError(
            f"CONFIG_INVALID: {path}: {exc}"
        ) from exc
    return _configure_secretbox(base.model_copy(update=updates))

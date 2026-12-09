"""Runtime configuration (M0: file/env only; no DB-backed settings yet)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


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
    secret_key: str = "dev-insecure-change-me"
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

    def resolved_db_path(self) -> Path:
        """Absolute DB path; `db_path` wins over `data_dir`."""
        if self.db_path.is_absolute():
            return self.db_path
        return (Path.cwd() / self.db_path).resolve()


def load_settings() -> Settings:
    return Settings()

"""Provider registry: resolves models to configured gateways (settings-first).

Resolution order:
1. the enabled `providers`/`models` rows configured in the admin console;
2. env-provided default (`POLY_MODEL_BASE_URL`) as fallback;
3. explicit dev/test FakeModel only when `POLY_ALLOW_FAKE_MODEL=1` (P2-01);
   otherwise resolution fails with `MODEL_NOT_CONFIGURED`.

LV2-05: DB providers/models build a health-aware fallback chain. The primary
provider's ``fallback_chain_json`` (or the automatic order: same model name,
same provider, other defaults, remaining models, env) is wrapped in
``RoutingGateway`` so 429/5xx/timeout failures fail over to a healthy provider
and open circuits for 60s with a single half-open probe.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, replace
from typing import Any

from polyopus.domains.models.limits import ProviderAttemptLimiter
from polyopus.kernel.models.fake import FakeModel
from polyopus.kernel.models.gateway import (
    ChatMessage,
    ModelCaps,
    ModelGateway,
    ModelRequest,
)
from polyopus.kernel.models.health import HealthRegistry, default_registry
from polyopus.kernel.models.openai_compat import OpenAICompatProvider, ProviderConfig
from polyopus.kernel.models.routing import ModelCandidate, RoutingGateway
from polyopus.platform.errors import AppError
from polyopus.platform.observability.metrics import MODEL_METRICS


@dataclass(frozen=True)
class Resolved:
    gateway: ModelGateway
    model: str
    caps: ModelCaps
    provider_id: str
    fake: bool


def _parse_json_list(raw: object) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


class Registry:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        env_base_url: str | None = None,
        env_api_key: str | None = None,
        env_model: str | None = None,
        tenant_id: str = "default",
        allow_fake_model: bool | None = None,
        health: HealthRegistry | None = None,
        total_timeout_seconds: float | None = None,
        idle_timeout_seconds: float | None = None,
    ) -> None:
        # default to instance settings so every caller (engine, doctor) sees
        # the same provider without threading env through each call site
        from polyopus.config import is_dev_env
        if (
            allow_fake_model is None
            or env_base_url is None or env_api_key is None or env_model is None
        ):
            from polyopus.config import load_settings
            settings = load_settings()
            env_base_url = settings.model_base_url if env_base_url is None else env_base_url
            env_api_key = settings.model_api_key if env_api_key is None else env_api_key
            env_model = settings.model_name if env_model is None else env_model
            if allow_fake_model is None:
                allow_fake_model = settings.allow_fake_model
            env_name = settings.env
        else:
            env_name = os.environ.get("POLY_ENV", "")
        self._allow_fake_model = bool(allow_fake_model) and is_dev_env(env_name)
        total = total_timeout_seconds
        idle = idle_timeout_seconds
        if total is None or idle is None:
            try:
                from polyopus.config import load_settings

                configured = load_settings()
                if total is None:
                    total = float(configured.model_total_timeout_seconds)
                if idle is None:
                    idle = float(configured.model_idle_timeout_seconds)
            except Exception:  # noqa: BLE001 - isolated test environments
                total = 120.0 if total is None else total
                idle = 30.0 if idle is None else idle
        self._total_timeout_seconds = max(0.0, float(total))
        self._idle_timeout_seconds = max(0.0, float(idle))
        self._conn = conn
        self._tenant_id = (tenant_id or "default").strip() or "default"
        self._env_base_url = env_base_url.rstrip("/")
        self._env_api_key = env_api_key
        self._env_model = env_model
        self._health = health or default_registry()
        self._limiter = (
            ProviderAttemptLimiter(conn, self._tenant_id)
            if conn is not None else None
        )
        self._env_provider = (
            OpenAICompatProvider(
                ProviderConfig(base_url=self._env_base_url, api_key=self._env_api_key),
                hooks=MODEL_METRICS,
            )
            if self._env_base_url
            else None
        )

    @property
    def health(self) -> HealthRegistry:
        return self._health

    def _decrypt_api_key(self, raw: object) -> str:
        api_key = str(raw or "")
        if not api_key:
            return ""
        try:
            from polyopus.config import load_settings
            from polyopus.platform.security import secretbox

            return secretbox.decrypt(
                api_key, load_settings().secret_key, purpose="provider",
            )
        except (ValueError, TypeError):
            # legacy plaintext row: keep as-is
            return api_key

    def _row_candidate(self, row: sqlite3.Row) -> ModelCandidate:
        provider = OpenAICompatProvider(
            ProviderConfig(
                base_url=str(row["base_url"] or ""),
                api_key=self._decrypt_api_key(row["api_key_enc"]),
            ),
            hooks=MODEL_METRICS,
        )
        caps = ModelCaps()
        if row["caps_json"]:
            try:
                parsed = json.loads(str(row["caps_json"]))
                if isinstance(parsed, dict):
                    # P1-08 compatibility: pre-capability model rows stored
                    # caps_json={} (or omitted supports_tools) and historically
                    # received tool definitions. Only an explicit false opts a
                    # model out of tool calling.
                    parsed.setdefault("supports_tools", True)
                    caps = ModelCaps(**parsed)
            except (TypeError, ValueError):
                caps = ModelCaps(supports_tools=True)
        else:
            caps = ModelCaps(supports_tools=True)
        model = str(row["model"])
        if hasattr(provider, "set_caps"):
            provider.set_caps(model, caps)
        return ModelCandidate(
            provider_id=str(row["provider_id"]),
            model=model,
            gateway=provider,
            caps=caps,
            rate_limit_per_minute=int(
                row["rate_limit_per_minute"]
                if "rate_limit_per_minute" in row.keys() else 0
            ),
            max_concurrency=int(
                row["max_concurrency"]
                if "max_concurrency" in row.keys() else 0
            ),
        )

    def _env_candidate(self, model_hint: str | None) -> ModelCandidate | None:
        if self._env_provider is None:
            return None
        model = model_hint or self._env_model or "default"
        return ModelCandidate(
            provider_id="env",
            model=model,
            gateway=self._env_provider,
            caps=replace(
                self._env_provider.capabilities(model), supports_tools=True,
            ),
        )

    def _db_rows(self) -> list[sqlite3.Row]:
        if self._conn is None:
            return []
        return self._conn.execute(
            """
            SELECT p.*, m.name AS model, m.model_id,
                   m.caps_json, m.is_default
            FROM models m JOIN providers p ON p.provider_id = m.provider_id
            WHERE m.enabled = 1 AND p.enabled = 1 AND p.status != 'error'
              AND p.tenant_id = ?
            ORDER BY m.is_default DESC, m.id
            """,
            (self._tenant_id,),
        ).fetchall()

    def _ordered_rows(
        self, rows: list[sqlite3.Row], model_hint: str | None,
    ) -> tuple[sqlite3.Row | None, list[sqlite3.Row]]:
        if not rows:
            return None, []
        primary: sqlite3.Row | None = None
        if model_hint:
            for row in rows:
                if (
                    str(row["model"]) == model_hint
                    or str(row["model_id"]) == model_hint
                ):
                    primary = row
                    break
        if primary is None:
            primary = rows[0]
        rest = [row for row in rows if row is not primary]
        primary_provider = str(primary["provider_id"])
        chain: list[str] = []
        try:
            chain = _parse_json_list(primary["fallback_chain_json"])
        except (KeyError, IndexError):
            chain = []
        ordered: list[sqlite3.Row] = [primary]
        used = {(primary_provider, str(primary["model_id"]))}

        def take(match: Any) -> None:
            for row in rest:
                key = (str(row["provider_id"]), str(row["model_id"]))
                if key in used or not match(row):
                    continue
                used.add(key)
                ordered.append(row)

        # Explicit provider fallback chain: provider id, model name/id, or
        # "provider_id:model".
        for token in chain:
            if ":" in token:
                pid, target = token.split(":", 1)
                take(lambda r, pid=pid, target=target: (
                    str(r["provider_id"]) == pid
                    and (str(r["model"]) == target
                         or str(r["model_id"]) == target)
                ))
            else:
                take(lambda r, token=token: str(r["provider_id"]) == token)
                take(lambda r, token=token: (
                    str(r["model"]) == token or str(r["model_id"]) == token
                ))
        # Automatic chain: same model name across providers, other models of
        # the same provider, other providers' defaults, then everything else.
        primary_model = str(primary["model"])
        take(lambda r: str(r["model"]) == primary_model)
        take(lambda r: str(r["provider_id"]) == primary_provider)
        take(lambda r: bool(r["is_default"]))
        take(lambda _r: True)
        return primary, ordered

    def candidates(
        self, model_hint: str | None = None, *,
        provider_id: str | None = None,
    ) -> list[ModelCandidate]:
        """Return the ordered fallback chain for this tenant/hint."""
        rows = self._db_rows()
        _primary_row, ordered = self._ordered_rows(rows, model_hint)
        result = [self._row_candidate(row) for row in ordered]
        env = self._env_candidate(model_hint)
        if env is not None:
            if not rows:
                result = [env]
            else:
                # env is the documented fallback when no DB provider is usable.
                result.append(env)
        if provider_id:
            # A frozen report run must stay on its chosen provider; silently
            # falling through to another provider would break that audit
            # promise even if the model name is the same.
            result = [
                item for item in result if item.provider_id == provider_id
            ]
        return result

    def resolve(
        self, model_hint: str | None = None, *,
        provider_id: str | None = None,
    ) -> Resolved:
        candidates = self.candidates(model_hint, provider_id=provider_id)
        if candidates:
            # Prefer a currently healthy candidate as primary so callers see
            # the provider that will actually be used; keep open circuits
            # after healthy ones (a half-open reservation happens in stream).
            healthy = [
                item for item in candidates
                if self._health.available(item.provider_id)
            ]
            others = [
                item for item in candidates
                if not self._health.available(item.provider_id)
            ]
            ordered = healthy + others
            primary = ordered[0]
            return Resolved(
                gateway=RoutingGateway(
                    ordered,
                    health=self._health,
                    total_timeout_seconds=self._total_timeout_seconds,
                    idle_timeout_seconds=self._idle_timeout_seconds,
                    before_attempt=(
                        self._limiter.acquire
                        if self._limiter is not None else None
                    ),
                    after_attempt=(
                        self._limiter.release
                        if self._limiter is not None else None
                    ),
                ),
                model=primary.model,
                caps=primary.caps,
                provider_id=primary.provider_id,
                fake=False,
            )
        if provider_id and provider_id != "fake":
            raise AppError(
                "MODEL_NOT_CONFIGURED",
                details={
                    "reason": "frozen_provider_unavailable",
                    "providerId": provider_id,
                },
            )
        if self._allow_fake_model:
            return Resolved(
                gateway=FakeModel(),
                model=model_hint or "fake",
                caps=ModelCaps(),
                provider_id="fake",
                fake=True,
            )
        raise AppError(
            "MODEL_NOT_CONFIGURED",
            details={"reason": "no_model_configured"},
        )

    def probe(self, model_hint: str | None = None) -> tuple[str, str]:
        """Lightweight liveness check for doctor: (status, detail)."""
        if self._env_provider is None and self._conn is not None:
            row = self._conn.execute(
                "SELECT count(*) FROM models m JOIN providers p"
                " ON p.provider_id = m.provider_id"
                " WHERE m.enabled = 1 AND p.enabled = 1 AND p.status != 'error'"
                " AND p.tenant_id = ?",
                (self._tenant_id,),
            ).fetchone()
            if not int(row[0]):
                if not self._allow_fake_model:
                    return "FAIL", "MODEL_NOT_CONFIGURED (no model provider configured)"
                return "WARN", "no models configured; FakeModel will be used"
        try:
            resolved = self.resolve(model_hint)
        except AppError as exc:
            return "FAIL", f"MODEL_NOT_CONFIGURED: {exc.message or exc}"
        if resolved.fake:
            return "WARN", "FakeModel (dev/test simulated output)"
        try:
            import asyncio

            async def probe_stream() -> None:
                # one minimal message: most providers reject empty arrays
                async for _delta in resolved.gateway.stream(
                    ModelRequest(
                        model=resolved.model,
                        messages=(
                            ChatMessage(role="user", content="ping"),
                        ),
                        max_output_tokens=1,
                        temperature=0,
                    )
                ):
                    return  # first frame is enough

            asyncio.run(probe_stream())
        except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
            return "FAIL", f"{resolved.model}: {exc}"
        return "OK", f"{resolved.model} reachable"

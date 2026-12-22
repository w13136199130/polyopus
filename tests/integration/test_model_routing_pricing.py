"""LV2-05: health routing, preset sync and price governance."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import models as agents_models
from polyopus.domains.agents.models import Registry
from polyopus.domains.models import families, presets, runtime
from polyopus.domains.usage import service as usage
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models.health import (
    HALF_OPEN,
    HEALTHY,
    OPEN,
    HealthRegistry,
    reserve_healthy,
    reset_health,
)
from polyopus.kernel.models.routing import ModelCandidate, RoutingGateway
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class FakeGateway:
    def __init__(self, *, kind: str = "ok", text: str = "ok") -> None:
        self.kind = kind
        self.text = text
        self.calls: list[str] = []
        self.caps = gt.ModelCaps()

    def capabilities(self, model: str) -> gt.ModelCaps:
        return self.caps

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls.append(req.model)
        if self.kind != "ok":
            failure = {
                "rate_limit": ("MODEL_NOT_AVAILABLE", "429", True, "rate_limit", 2.0),
                "upstream": ("MODEL_NOT_AVAILABLE", "500", True, "upstream", None),
                "timeout": ("MODEL_NOT_AVAILABLE", "timeout", True, "timeout", None),
                "auth": ("PROVIDER_AUTH_FAILED", "401", False, "auth", None),
                "content": ("VALIDATION_FAILED", "400", False, "content", None),
            }[self.kind]
            raise gt.ModelUnavailableError(
                failure[0], failure[1], retryable=failure[2],
                failure_kind=failure[3], retry_after=failure[4],
            )
        yield gt.TextDelta(text=self.text)
        yield gt.UsageDelta(input_tokens=3, output_tokens=2)
        yield gt.FinishDelta(reason="stop")


def _collect(gateway: gt.ModelGateway) -> str:
    async def run() -> str:
        parts: list[str] = []
        async for delta in gateway.stream(gt.ModelRequest(
            model="m",
            messages=(gt.ChatMessage(role="user", content="hi"),),
        )):
            if isinstance(delta, gt.TextDelta):
                parts.append(delta.text)
        return "".join(parts)

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _reset_health() -> Iterator[None]:
    reset_health()
    yield
    reset_health()


# ---- health state machine ---------------------------------------------------


def test_health_state_machine_open_half_open_reserve_success() -> None:
    now = [100.0]
    registry = HealthRegistry(clock=lambda: now[0], open_seconds=60.0)
    assert registry.available("pv_1")
    assert registry.reserve("pv_1")
    opened = registry.record_failure("pv_1", "rate_limit", retry_after=10.0)
    assert opened is True
    health = registry.get("pv_1")
    assert health.state == OPEN
    assert health.failures == 1 and health.successes == 0
    assert not health.available()
    assert not registry.reserve("pv_1")
    assert registry.snapshot()["pv_1"]["failureKind"] == "rate_limit"

    now[0] += 59.0
    assert health.state == OPEN
    assert not health.available()
    now[0] += 2.0
    assert health.state == HALF_OPEN
    assert health.available()
    # only one half-open probe may be reserved at a time
    assert registry.reserve("pv_1") is True
    assert registry.reserve("pv_1") is False
    registry.record_failure("pv_1", "timeout")
    assert health.state == OPEN
    assert not registry.reserve("pv_1")

    now[0] += 61.0
    assert registry.reserve("pv_1") is True
    registry.record_success("pv_1")
    assert health.state == HEALTHY
    assert health.available()
    assert registry.reserve("pv_1") is True
    assert health.successes == 1


def test_content_failure_does_not_open_circuit_and_module_reserve() -> None:
    registry = HealthRegistry(clock=lambda: 10.0)
    assert registry.record_failure("pv_c", "content") is False
    assert registry.get("pv_c").state == HEALTHY
    assert registry.get("pv_c").failures == 0
    reset_health()
    assert reserve_healthy(["pv_x", "pv_y"]) == ["pv_x", "pv_y"]


def test_routing_gateway_fails_over_and_respects_open_circuit() -> None:
    now = [100.0]
    health = HealthRegistry(clock=lambda: now[0])
    bad = FakeGateway(kind="rate_limit", text="bad")
    good = FakeGateway(kind="ok", text="from-good")
    gateway = RoutingGateway([
        ModelCandidate("pv_a", "model-a", bad, gt.ModelCaps()),
        ModelCandidate("pv_b", "model-b", good, gt.ModelCaps()),
    ], health=health)

    assert _collect(gateway) == "from-good"
    assert bad.calls == ["model-a"]
    assert good.calls == ["model-b"]
    assert gateway.last_provider_id == "pv_b"
    assert gateway.last_model == "model-b"
    assert gateway.last_fallback is True
    assert health.get("pv_a").state == OPEN
    assert health.get("pv_b").state == HEALTHY

    # second call skips the open circuit completely
    assert _collect(gateway) == "from-good"
    assert bad.calls == ["model-a"]
    assert good.calls == ["model-b", "model-b"]

    # a content error neither opens the circuit nor fails over
    content = FakeGateway(kind="content")
    health_c = HealthRegistry(clock=lambda: 100.0)
    only = RoutingGateway(
        [ModelCandidate("pv_c", "model-c", content, gt.ModelCaps())],
        health=health_c,
    )
    with pytest.raises(gt.ModelUnavailableError):
        _collect(only)
    assert health_c.get("pv_c").state == HEALTHY


def test_routing_gateway_half_open_probe_success_and_failure() -> None:
    now = [100.0]
    health = HealthRegistry(clock=lambda: now[0])
    primary = FakeGateway(kind="timeout")
    fallback = FakeGateway(kind="ok", text="fallback")
    gateway = RoutingGateway([
        ModelCandidate("pv_a", "model-a", primary, gt.ModelCaps()),
        ModelCandidate("pv_b", "model-b", fallback, gt.ModelCaps()),
    ], health=health)
    assert _collect(gateway) == "fallback"
    assert health.get("pv_a").state == OPEN

    now[0] += 61.0
    primary.kind = "ok"
    primary.text = "recovered"
    assert _collect(gateway) == "recovered"
    assert gateway.last_provider_id == "pv_a"
    assert health.get("pv_a").state == HEALTHY
    assert fallback.calls == ["model-b"]

    # probe failure re-opens and still fails over in the same call
    primary.kind = "upstream"
    now[0] += 61.0
    assert _collect(gateway) == "fallback"
    assert health.get("pv_a").state == OPEN
    assert len(primary.calls) >= 3


# ---- Registry fallback chain ------------------------------------------------


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "routing.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def test_registry_resolves_healthy_provider_and_fails_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _db(tmp_path)
    now = 1
    for pid, name, base, mid, model, is_default in (
        ("pv_a", "A", "http://a.fail/v1", "m_a", "model-a", 1),
        ("pv_b", "B", "http://b.ok/v1", "m_b", "model-b", 0),
    ):
        conn.execute(
            "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
            " status, models_json, created_at, updated_at) VALUES"
            " ('default', ?, ?, 'openai_compat', ?, 'authorized', '[]', ?, ?)",
            (pid, name, base, now, now),
        )
        conn.execute(
            "INSERT INTO models (model_id, provider_id, name, caps_json,"
            " is_default) VALUES (?, ?, ?, '{}', ?)",
            (mid, pid, model, is_default),
        )
    conn.commit()

    calls: list[tuple[str, str]] = []

    class Wrapped(FakeGateway):
        def __init__(self, config: Any, hooks: Any = None) -> None:
            super().__init__(
                kind="rate_limit" if "a.fail" in config.base_url else "ok",
                text=config.base_url,
            )
            self.base_url = config.base_url

        async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
            calls.append((self.base_url, req.model))
            async for delta in super().stream(req):
                yield delta

    monkeypatch.setattr(agents_models, "OpenAICompatProvider", Wrapped)
    health = HealthRegistry()
    registry = Registry(
        conn, env_base_url="", env_api_key="", env_model="",
        health=health,
    )
    resolved = registry.resolve()
    assert resolved.provider_id == "pv_a"
    assert resolved.model == "model-a"
    text = _collect(resolved.gateway)
    assert text == "http://b.ok/v1"
    assert calls == [
        ("http://a.fail/v1", "model-a"),
        ("http://b.ok/v1", "model-b"),
    ]
    assert health.get("pv_a").state == OPEN
    assert health.get("pv_b").state == HEALTHY
    # next resolve skips the open circuit and exposes the healthy provider
    healthy = registry.resolve()
    assert healthy.provider_id == "pv_b"
    assert healthy.model == "model-b"
    assert _collect(healthy.gateway) == "http://b.ok/v1"
    assert calls[-1] == ("http://b.ok/v1", "model-b")
    # provider fallbackChain is configurable and returned on the chain
    conn.execute(
        "UPDATE providers SET fallback_chain_json = ? WHERE provider_id = 'pv_a'",
        (json.dumps(["pv_b:model-b"]),),
    )
    conn.commit()
    assert [c.provider_id for c in registry.candidates("model-a")] == [
        "pv_a", "pv_b",
    ]
    conn.close()


# ---- preset sync -------------------------------------------------------------


def test_preset_sync_merges_missing_models_and_preserves_user_edits(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    now = 1
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " status, default_model, models_json, created_at, updated_at)"
        " VALUES ('default','pv_ds','DeepSeek','openai_compat',"
        " 'https://api.deepseek.com/v1','authorized','removed-model','[]',?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, enabled,"
        " updated_by) VALUES ('md_user','pv_ds','custom-model','{}',1,'us_admin')",
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, enabled)"
        " VALUES ('md_chat','pv_ds','deepseek-chat','{\"supports_tools\": true}',1)",
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, enabled,"
        " updated_by) VALUES ('md_reasoner','pv_ds','deepseek-reasoner',"
        " '{\"max_input_tokens\": 1234}', 0, 'us_admin')",
    )
    conn.commit()
    result = presets.sync_preset_models(conn, tenant_id="default")
    assert result["inserted"] == 0  # all preset names already present
    assert result["skippedModified"] == 1
    rows = {
        str(row["name"]): row for row in conn.execute(
            "SELECT * FROM models WHERE provider_id = 'pv_ds'",
        ).fetchall()
    }
    assert rows["custom-model"]["updated_by"] == "us_admin"
    assert rows["deepseek-chat"]["preset_key"] == "deepseek"
    assert json.loads(str(rows["deepseek-chat"]["caps_json"])) == {
        "supports_tools": True,
    }
    assert rows["deepseek-reasoner"]["enabled"] == 0
    assert json.loads(str(rows["deepseek-reasoner"]["caps_json"])) == {
        "max_input_tokens": 1234,
    }
    default = conn.execute(
        "SELECT default_model FROM providers WHERE provider_id = 'pv_ds'",
    ).fetchone()[0]
    assert default == "custom-model"  # invalid default repaired to next enabled
    conn.close()


def test_preset_sync_inserts_missing_models(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " status, models_json, created_at, updated_at)"
        " VALUES ('default','pv_oa','OpenAI','openai_compat',"
        " 'https://api.openai.com/v1','authorized','[]',1,1)",
    )
    conn.commit()
    result = presets.sync_preset_models(conn, tenant_id="default")
    assert result["inserted"] == 2
    names = [
        str(row[0]) for row in conn.execute(
            "SELECT name FROM models WHERE provider_id = 'pv_oa' ORDER BY id",
        ).fetchall()
    ]
    assert names == ["gpt-4o", "gpt-4o-mini"]
    resolved = Registry(
        conn, env_base_url="", env_api_key="", env_model="",
        health=HealthRegistry(),
    ).resolve("gpt-4o-mini")
    assert resolved.model == "gpt-4o-mini"
    conn.close()


# ---- pricing API -------------------------------------------------------------


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "price.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        workspace_dir=tmp_path / "ws",
    )
    with TestClient(create_app(settings)) as test_client:
        test_client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        yield db, test_client


def test_model_prices_endpoints_version_and_validation(
    client: tuple[Path, TestClient],
) -> None:
    _db_path, http = client
    listed = http.get("/api/v1/admin/model-prices")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    seeded = next(item for item in items if item["model"] == "deepseek-flash")
    assert seeded["version"] == 1
    assert seeded["currency"] == "CNY"
    assert seeded["inputPerMtok"] > 0 and seeded["outputPerMtok"] > 0
    assert seeded["id"].startswith("mp_") and seeded["effectiveFrom"] > 0

    created = http.put("/api/v1/admin/model-prices", json={
        "model": "embed-1", "currency": "CNY",
        "inputPerMtok": 1.5, "outputPerMtok": 6.0, "cachedPerMtok": 0.25,
    })
    assert created.status_code == 200, created.text
    first = created.json()
    assert first["version"] == 1
    assert first["inputPerMtok"] == 1.5 and first["cachedPerMtok"] == 0.25
    second = http.put("/api/v1/admin/model-prices", json={
        "model": "embed-1", "currency": "USD",
        "inputPerMtok": 2.0, "outputPerMtok": 8.0,
    }).json()
    assert second["version"] == 2 and second["currency"] == "USD"
    current = http.get(
        "/api/v1/admin/model-prices?model=embed-1",
    ).json()["items"]
    assert len(current) == 1  # only the current version per model
    assert current[0]["version"] == 2 and current[0]["currency"] == "USD"
    usd = http.get("/api/v1/admin/model-prices?currency=USD").json()["items"]
    assert {item["model"] for item in usd} >= {"embed-1"}

    history = _db_query_rows(
        client[0], "SELECT version FROM model_prices WHERE model = 'embed-1'"
        " ORDER BY version",
    )
    assert [row[0] for row in history] == [1, 2]  # old version kept

    negative = http.put("/api/v1/admin/model-prices", json={
        "model": "bad", "currency": "CNY",
        "inputPerMtok": -1, "outputPerMtok": 1,
    })
    assert negative.status_code in (400, 422)
    bad_currency = http.put("/api/v1/admin/model-prices", json={
        "model": "bad", "currency": "EUR",
        "inputPerMtok": 1, "outputPerMtok": 1,
    })
    assert bad_currency.status_code in (400, 422)
    blank = http.put("/api/v1/admin/model-prices", json={
        "model": "   ", "currency": "CNY",
        "inputPerMtok": 1, "outputPerMtok": 1,
    })
    assert blank.status_code in (400, 422)


def _db_query_rows(db: Path, sql: str, *params: object) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def test_provider_api_exposes_fallback_chain_and_health(
    client: tuple[Path, TestClient],
) -> None:
    _db, http = client
    created = http.post("/api/v1/admin/providers", json={
        "name": "Chain A", "baseUrl": "https://a.example/v1",
        "apiKey": "sk-a", "models": ["m-a"],
        "fallbackChain": ["pv_other:model-b"],
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["fallbackChain"] == ["pv_other:model-b"]
    assert body["health"]["state"] == "healthy"
    provider_id = body["providerId"]
    patched = http.patch(f"/api/v1/admin/providers/{provider_id}", json={
        "fallbackChain": ["pv_b", "model-b"],
    })
    assert patched.status_code == 200, patched.text
    assert patched.json()["fallbackChain"] == ["pv_b", "model-b"]
    listed = http.get("/api/v1/admin/providers").json()["items"]
    row = next(item for item in listed if item["providerId"] == provider_id)
    assert row["fallbackChain"] == ["pv_b", "model-b"]
    assert "health" in row


# ---- unified embedding/decision billing --------------------------------------


def test_embedding_and_decision_usage_are_priced_and_versioned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _db(tmp_path)
    created_emb = families.create_service(
        conn, tenant_id="default", family="embedding", name="Emb",
        kind="openai_compat", base_url="http://emb.local/v1", api_key="k",
        config={"models": ["emb-1"], "model": "emb-1"}, secret_key="s",
    )
    emb_id = str(created_emb["item"]["serviceId"])
    families.save_settings(
        conn, tenant_id="default", family="embedding", enabled=True,
        default_service_id=emb_id, update_default=True, actor_id="u",
    )
    created_dec = families.create_service(
        conn, tenant_id="default", family="decision", name="Dec",
        kind="openai_compat", base_url="http://dec.local/v1", api_key="k",
        config={"models": ["dec-1"], "model": "dec-1"}, secret_key="s",
    )
    dec_id = str(created_dec["item"]["serviceId"])
    families.save_settings(
        conn, tenant_id="default", family="decision", enabled=True,
        default_service_id=dec_id, update_default=True, actor_id="u",
    )
    usage.upsert_price(
        conn, model="emb-1", currency="CNY",
        input_per_mtok=2.0, output_per_mtok=0.0, cached_per_mtok=0.5,
    )
    usage.upsert_price(
        conn, model="dec-1", currency="CNY",
        input_per_mtok=1.0, output_per_mtok=4.0,
    )

    def fake_http(url: str, **kwargs: Any) -> tuple[bytes, str]:
        if url.endswith("/embeddings"):
            payload = {
                "data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}],
                "usage": {
                    "prompt_tokens": 100,
                    "prompt_tokens_details": {
                        "cached_tokens": 20,
                        "cache_creation_input_tokens": 5,
                    },
                },
            }
            return json.dumps(payload).encode(), "application/json"
        if url.endswith("/chat/completions"):
            payload = {
                "choices": [{"message": {
                    "content": '{"scores": {"a": 0.9, "b": 0.1}}',
                }}],
                "usage": {
                    "prompt_tokens": 50, "completion_tokens": 10,
                    "prompt_tokens_details": {"cache_creation_input_tokens": 7},
                },
            }
            return json.dumps(payload).encode(), "application/json"
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(runtime, "_http", fake_http)
    result = runtime.embed_texts(conn, "default", ["hello"])
    assert result is not None
    vectors, service = result
    assert vectors == [[0.1, 0.2, 0.3]]
    assert service.model == "emb-1"

    scores = runtime.decision_scores(
        conn, "default",
        [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}],
        query="pick a",
    )
    assert scores == {"a": 0.9, "b": 0.1}

    rows = conn.execute(
        "SELECT source, model, provider, input_tokens, output_tokens,"
        " cache_read, cache_write, cost_micros, currency, price_version"
        " FROM usage_ledger ORDER BY id",
    ).fetchall()
    assert len(rows) == 2
    emb = rows[0]
    assert emb["source"] == "embedding" and emb["model"] == "emb-1"
    assert emb["provider"] == emb_id
    assert emb["input_tokens"] == 100 and emb["cache_read"] == 20
    assert emb["cache_write"] == 5
    assert emb["price_version"] == "v1" and emb["currency"] == "CNY"
    assert emb["cost_micros"] == round(2.0 * 100 + 0.5 * 20)
    dec = rows[1]
    assert dec["source"] == "decision" and dec["model"] == "dec-1"
    assert dec["input_tokens"] == 50 and dec["output_tokens"] == 10
    assert dec["cache_write"] == 7
    assert dec["cost_micros"] == round(1.0 * 50 + 4.0 * 10)
    assert dec["price_version"] == "v1"
    conn.close()

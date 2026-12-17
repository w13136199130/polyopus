"""Admin model provider CRUD, storage snapshot and security policy editing."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "admin.db"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "note.txt").write_text("hello", encoding="utf-8")
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, workspace_dir=workspace,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "p"})
        yield db, client


def test_provider_crud_encrypts_key_and_probes(env: tuple[Path, TestClient]) -> None:
    db, client = env
    created = client.post("/api/v1/admin/providers", json={
        "name": "本地兼容",
        "baseUrl": "http://127.0.0.1:9/v1",
        "apiKey": "sk-secret",
        "models": ["deepseek-flash", "deepseek-chat"],
        "note": "本地测试",
        "defaultModel": "deepseek-flash",
    })
    assert created.status_code == 201, created.text
    provider = created.json()
    assert provider["configured"] is True
    assert provider["enabled"] is True
    assert provider["note"] == "本地测试"
    assert provider["defaultModel"] == "deepseek-flash"
    assert "apiKey" not in provider and "sk-secret" not in str(provider)
    provider_id = provider["providerId"]
    revealed = client.post(f"/api/v1/admin/providers/{provider_id}/reveal-key")
    assert revealed.status_code == 200, revealed.text
    assert revealed.json()["apiKey"] == "sk-secret"
    assert [m["name"] for m in provider["models"]] == ["deepseek-flash", "deepseek-chat"]

    # Tags/context are not guessed from the model name; admins configure them.
    flash = provider["models"][0]
    assert flash["caps"] == {}
    assert client.get("/api/v1/models").json()["items"]
    second = provider["models"][1]
    preferred = client.patch(
        f"/api/v1/admin/providers/{provider_id}/models/{second['modelId']}",
        json={"isDefault": True},
    )
    assert preferred.status_code == 200, preferred.text
    assert preferred.json()["isDefault"] is True
    models_after_default = client.get("/api/v1/models").json()
    assert models_after_default["defaultModel"] == second["name"]
    configured_model = client.patch(
        f"/api/v1/admin/providers/{provider_id}/models/{flash['modelId']}",
        json={
            "enabled": False,
            "displayName": "DeepSeek Flash",
            "caps": {
                "supports_reasoning": True,
                "supports_vision": True,
                "supports_audio": True,
                "allow_disable_reasoning": True,
                "max_input_tokens": 1_000_000,
                "max_output_tokens": 16_384,
                "reasoning_effort": "high",
                "reasoning_levels": ["low", "medium", "high", "max"],
                "reasoning_protocol": "deepseek",
                "reasoning_strength_type": "token",
            },
        },
    )
    assert configured_model.status_code == 200, configured_model.text
    caps = configured_model.json()["caps"]
    assert caps["supports_reasoning"] is True and caps["supports_vision"] is True
    assert caps["supports_audio"] is True
    assert caps["allow_disable_reasoning"] is True
    assert caps["max_input_tokens"] == 1_000_000
    assert caps["max_output_tokens"] == 16_384
    assert caps["reasoning_effort"] == "high"
    assert caps["reasoning_levels"] == ["low", "medium", "high", "max"]
    assert caps["reasoning_protocol"] == "deepseek"
    assert caps["reasoning_strength_type"] == "token"
    maxed = client.patch(
        f"/api/v1/admin/providers/{provider_id}/models/{flash['modelId']}",
        json={"caps": {"reasoning_effort": "max"}},
    )
    assert maxed.status_code == 200, maxed.text
    assert maxed.json()["caps"]["reasoning_effort"] == "max"
    assert configured_model.json()["enabled"] is False
    assert configured_model.json()["displayName"] == "DeepSeek Flash"
    assert all(
        item["modelId"] != flash["modelId"]
        for item in client.get("/api/v1/models").json()["items"]
    )
    assert client.patch(
        f"/api/v1/admin/providers/{provider_id}/models/{flash['modelId']}",
        json={"isDefault": True},
    ).status_code == 400
    probed_model = client.post(
        f"/api/v1/admin/providers/{provider_id}/models/{flash['modelId']}/probe"
    )
    assert probed_model.status_code == 200, probed_model.text
    assert probed_model.json()["ok"] is False
    assert probed_model.json()["modelId"] == flash["modelId"]

    activated = client.patch(
        f"/api/v1/admin/providers/{provider_id}/models",
        json={"enabled": False},
    )
    assert activated.status_code == 200, activated.text
    assert all(item["enabled"] is False for item in activated.json()["items"])
    assert client.get("/api/v1/models").json()["items"] == []
    assert client.patch(
        f"/api/v1/admin/providers/{provider_id}/models",
        json={"enabled": True},
    ).json()["items"][0]["enabled"] is True
    assert client.get("/api/v1/models").json()["items"]

    disabled = client.patch(f"/api/v1/admin/providers/{provider_id}", json={"enabled": False})
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["enabled"] is False
    assert all(
        item["providerId"] != provider_id
        for item in client.get("/api/v1/models").json()["items"]
    )
    assert client.patch(
        f"/api/v1/admin/providers/{provider_id}", json={"enabled": True}
    ).json()["enabled"] is True

    conn = m.connect(db)
    try:
        encrypted = conn.execute(
            "SELECT api_key_enc FROM providers WHERE provider_id = ?", (provider_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert "sk-secret" not in encrypted

    listed = client.get("/api/v1/admin/providers").json()
    assert listed["env"]["configured"] is False
    assert any(row["providerId"] == provider_id for row in listed["items"])

    updated = client.patch(f"/api/v1/admin/providers/{provider_id}", json={
        "name": "本地兼容 v2",
        "models": ["deepseek-flash", "deepseek-new"],
        "disabledModels": ["deepseek-new"],
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "本地兼容 v2"
    assert [m["name"] for m in updated.json()["models"]] == [
        "deepseek-flash", "deepseek-new",
    ]
    new_model = next(
        m for m in updated.json()["models"] if m["name"] == "deepseek-new"
    )
    assert new_model["enabled"] is False
    assert updated.json()["defaultModel"] == "deepseek-flash"
    assert client.post("/api/v1/admin/providers/probe", json={
        "providerId": provider_id,
        "model": "deepseek-chat",
    }).json()["ok"] is False
    fetched = client.post("/api/v1/admin/providers/fetch-models", json={
        "providerId": provider_id,
    })
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["ok"] is False
    assert fetched.json()["items"] == []

    probed = client.post(f"/api/v1/admin/providers/{provider_id}/probe")
    assert probed.status_code == 200, probed.text
    assert probed.json()["ok"] is False
    assert probed.json()["status"] == "error"

    revoked = client.patch(f"/api/v1/admin/providers/{provider_id}", json={
        "clearApiKey": True,
    })
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["configured"] is False
    assert revoked.json()["status"] == "unconfigured"
    assert client.post(
        f"/api/v1/admin/providers/{provider_id}/reveal-key"
    ).json()["apiKey"] == ""

    assert client.delete(
        f"/api/v1/admin/providers/{provider_id}"
    ).json()["ok"] is True
    assert all(
        row["providerId"] != provider_id
        for row in client.get("/api/v1/admin/providers").json()["items"]
    )


def test_storage_snapshot_reports_local_paths(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    snapshot = client.get("/api/v1/admin/storage")
    assert snapshot.status_code == 200, snapshot.text
    body = snapshot.json()
    assert body["backend"] == "local"
    assert body["db"]["bytes"] > 0
    assert body["workspace"]["files"] >= 1
    assert body["remoteBackends"] == []
    backends = client.get("/api/v1/admin/storage/backends")
    assert backends.status_code == 200, backends.text
    assert backends.json()["items"][0]["isDefault"] is True


def test_security_policy_publish_and_rollback(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    first = client.get("/api/v1/admin/security")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["policy"]["rules"]
    assert body["posture"]["workspaceJail"] is True
    assert any(row["toolKey"] == "fs.write" for row in body["tools"])
    assert body["policy"]["version"] is None  # defaults, not yet published

    rules = [
        {
            "rid": "r-deny-write-admin", "priority": 999,
            "when": {"tool": "fs.write"}, "effect": "deny",
        },
        {
            "rid": "r-allow-read-admin", "priority": 50,
            "when": {"tools": ["fs.read"]}, "effect": "allow",
        },
    ]
    published = client.put("/api/v1/admin/security/policy", json={"rules": rules})
    assert published.status_code == 200, published.text
    version = published.json()["policy"]["version"]
    assert any(rule["rid"] == "r-deny-write-admin"
               for rule in published.json()["policy"]["rules"])

    second = client.put("/api/v1/admin/security/policy", json={
        "rules": [rules[1]],
    })
    assert second.status_code == 200, second.text
    assert second.json()["policy"]["version"] != version

    rolled = client.post(
        "/api/v1/admin/security/policy/rollback", json={"version": version}
    )
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["policy"]["version"] == version

    bad = client.put("/api/v1/admin/security/policy", json={
        "rules": [{"rid": "x", "priority": 1, "when": {}, "effect": "nope"}],
    })
    assert bad.status_code in (400, 422)


def test_overview_aggregates_queue_and_usage(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = client.post("/api/v1/tickets", json={"title": "总览测试任务"})
    assert created.status_code == 201, created.text

    body = client.get("/api/v1/admin/overview")
    assert body.status_code == 200, body.text
    data = body.json()
    assert set(data["health"]) >= {
        "activeSessions", "queueDepth", "runningTurns", "openAttentions",
        "runs24h", "failedRuns24h", "errorRate", "p95LatencyMs",
    }
    assert data["tickets"]["queued"] >= 1
    assert data["usage"]["todayTokens"] >= 0
    assert isinstance(data["recentAudit"], list)
    assert any(item["title"] == "总览测试任务" for item in data["recentTickets"])


def test_provider_drawer_fetches_models_and_tests_unsaved_config(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            payload = json.dumps({
                "data": [{"id": "model-a"}, {"id": "model-b"}, {"id": "model-a"}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            payload = (
                b'data: {"choices":[{"delta":{"content":"pong"}}]}\n\n'
                b"data: [DONE]\n\n"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        fetched = client.post("/api/v1/admin/providers/fetch-models", json={
            "baseUrl": base_url,
            "apiKey": "sk-test",
        })
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["ok"] is True
        assert fetched.json()["items"] == ["model-a", "model-b"]
        tested = client.post("/api/v1/admin/providers/probe", json={
            "baseUrl": base_url,
            "apiKey": "sk-test",
            "model": "model-a",
        })
        assert tested.status_code == 200, tested.text
        assert tested.json()["ok"] is True
        assert tested.json()["model"] == "model-a"
    finally:
        server.shutdown()
        server.server_close()

"""V1-14: connector catalog, encrypted instances, probe and OAuth state."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.connectors import tool_catalog
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "connectors.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="connector-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client


def test_connector_instance_encrypts_and_probes(
    env: tuple[Path, TestClient]
) -> None:
    db, client = env
    catalog = client.get("/api/v1/connectors/catalog")
    assert catalog.status_code == 200, catalog.text
    by_kind = {row["kind"]: row for row in catalog.json()["items"]}
    assert {"github", "webhook", "imap", "mcp"} <= set(by_kind)
    assert by_kind["webhook"]["executionSupported"] is True
    assert by_kind["webhook"]["executionReady"] is True
    assert by_kind["webhook"]["toolExecutionSupported"] is True
    assert by_kind["webhook"]["credentialOnly"] is False
    assert by_kind["webhook"]["probeMode"] == "local_validation"
    assert by_kind["webhook"]["capability"] == "builtin_tools"
    assert by_kind["webhook"]["note"]
    for kind in ("github", "feishu", "imap"):
        assert by_kind[kind]["executionSupported"] is True
        assert by_kind[kind]["executionReady"] is True
        assert by_kind[kind]["toolExecutionSupported"] is True
        assert by_kind[kind]["credentialOnly"] is False
        assert by_kind[kind]["executionReason"] is None
        assert by_kind[kind]["probeMode"] == "remote_probe"
        assert by_kind[kind]["capability"] == "connector_tools"
        assert by_kind[kind]["note"]
    assert by_kind["mcp"]["executionSupported"] is True
    assert by_kind["mcp"]["executionReady"] is True
    assert by_kind["mcp"]["credentialOnly"] is False
    assert by_kind["mcp"]["capability"] == "mcp_tools"

    created = client.post("/api/v1/connectors/instances", json={
        "kind": "webhook",
        "displayName": "部署回调",
        "config": {"url": "https://example.com/hook", "token": "top-secret"},
    })
    assert created.status_code == 201, created.text
    instance = created.json()
    assert instance["configured"] is True
    assert instance["executionSupported"] is True
    assert instance["capability"] == "builtin_tools"
    assert instance["toolsCount"] == 1
    assert "config" not in instance and "token" not in instance
    instance_id = instance["instanceId"]

    conn = m.connect(db)
    try:
        encrypted = conn.execute(
            "SELECT config_enc FROM connector_instances WHERE instance_id = ?",
            (instance_id,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert "example.com" not in encrypted
    assert "top-secret" not in encrypted

    probed = client.post(f"/api/v1/connectors/instances/{instance_id}/probe")
    assert probed.status_code == 200, probed.text
    assert probed.json()["ok"] is True
    assert probed.json()["status"] == "active"
    assert probed.json()["mode"] == "local_validation"
    assert probed.json()["remoteChecked"] is False
    assert probed.json()["executionSupported"] is True
    assert "未发起远端连接" in probed.json()["message"]

    updated = client.patch(f"/api/v1/connectors/instances/{instance_id}", json={
        "displayName": "部署回调 v2",
    })
    assert updated.status_code == 200
    assert updated.json()["displayName"] == "部署回调 v2"

    bad = client.post("/api/v1/connectors/instances", json={
        "kind": "webhook", "displayName": "缺配置", "config": {},
    })
    assert bad.status_code == 201
    bad_id = bad.json()["instanceId"]
    failed = client.post(f"/api/v1/connectors/instances/{bad_id}/probe")
    assert failed.status_code == 200
    assert failed.json()["ok"] is False
    assert failed.json()["status"] == "error"

    assert client.delete(
        f"/api/v1/connectors/instances/{instance_id}"
    ).status_code == 200


class _WebhookHandler(BaseHTTPRequestHandler):
    received: list[tuple[dict[str, str], bytes]] = []

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        _WebhookHandler.received.append((dict(self.headers), body))
        response = json.dumps({
            "ok": True,
            "event": json.loads(body).get("event"),
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def test_webhook_connector_registers_signed_tool_and_sends(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    _WebhookHandler.received = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _WebhookHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/hook"
    conn = m.connect(db)
    try:
        created = client.post("/api/v1/connectors/instances", json={
            "kind": "webhook",
            "displayName": "本地 Webhook",
            "config": {
                "url": url, "token": "hook-secret",
                "allowPrivateNetwork": True,
            },
        })
        assert created.status_code == 201, created.text
        instance_id = created.json()["instanceId"]
        assert created.json()["toolsCount"] == 1

        discovered = client.post(
            f"/api/v1/connectors/instances/{instance_id}/discover"
        )
        assert discovered.status_code == 200, discovered.text
        assert discovered.json()["errors"] == []
        tool = discovered.json()["items"][0]
        assert tool["server"] == "webhook"
        assert tool["toolName"] == "send"

        listed = client.get(f"/api/v1/connectors/instances/{instance_id}/tools")
        assert listed.status_code == 200
        assert [item["toolName"] for item in listed.json()["items"]] == ["send"]

        output = tool_catalog.call_tool(
            conn, tenant_id="default", instance_id=instance_id,
            server="webhook", tool_name="send",
            arguments={
                "event": "deploy.finished",
                "payload": {"env": "prod", "ok": True},
                "idempotencyKey": "deploy-42",
            },
            secret_key="connector-secret",
        )
        assert output["ok"] is True
        assert output["statusCode"] == 200
        assert output["signed"] is True
        assert output["json"]["event"] == "deploy.finished"

        assert len(_WebhookHandler.received) == 1
        headers, raw = _WebhookHandler.received[0]
        lowered = {key.lower(): value for key, value in headers.items()}
        assert lowered["x-polyopus-event"] == "deploy.finished"
        assert lowered["idempotency-key"] == "deploy-42"
        assert lowered["x-timestamp"]
        expected = hmac.new(
            b"hook-secret", raw, hashlib.sha256,
        ).hexdigest()
        assert lowered["x-signature"] == expected
        envelope = json.loads(raw)
        assert envelope["kind"] == "connector.webhook"
        assert envelope["event"] == "deploy.finished"
        assert envelope["idempotencyKey"] == "deploy-42"
        assert envelope["data"] == {"env": "prod", "ok": True}

        # Private targets require explicit opt-in; the tool must refuse.
        blocked = client.post("/api/v1/connectors/instances", json={
            "kind": "webhook",
            "displayName": "未放行内网",
            "config": {"url": url, "token": "hook-secret"},
        })
        assert blocked.status_code == 201, blocked.text
        blocked_id = blocked.json()["instanceId"]
        with pytest.raises(AppError) as denied:
            tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=blocked_id,
                server="webhook", tool_name="send",
                arguments={"event": "should.not.send"},
                secret_key="connector-secret",
            )
        assert denied.value.code == "CONNECTOR_NETWORK_BLOCKED"
        assert len(_WebhookHandler.received) == 1
    finally:
        conn.close()
        server.shutdown()
        server.server_close()


def test_oauth_connector_requires_authorization_and_probe(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = client.post("/api/v1/connectors/instances", json={
        "kind": "github", "displayName": "GitHub 凭证",
        "config": {"client_id": "cid", "client_secret": "secret"},
    })
    assert created.status_code == 201, created.text
    instance = created.json()
    assert instance["status"] == "pending"
    assert instance["executionSupported"] is True
    assert instance["executionReady"] is False
    assert instance["toolExecutionSupported"] is True
    assert instance["credentialOnly"] is False
    assert instance["capability"] == "connector_tools"
    assert instance["authorized"] is False
    assert instance["oauthStatus"] == "unauthorized"
    assert instance["executionReason"] == "authorization_required"
    instance_id = instance["instanceId"]

    probed = client.post(f"/api/v1/connectors/instances/{instance_id}/probe")
    assert probed.status_code == 200, probed.text
    body = probed.json()
    assert body["ok"] is False
    assert body["mode"] == "remote_probe"
    assert body["probeMode"] == "remote_probe"
    assert body["remoteChecked"] is True
    assert body["status"] == "error"
    assert body["executionReady"] is False
    assert body["credentialOnly"] is False
    assert "OAuth" in body["error"]

    discover = client.post(
        f"/api/v1/connectors/instances/{instance_id}/discover",
    )
    assert discover.status_code == 200, discover.text
    assert discover.json()["items"] == []
    assert discover.json()["errors"]
    listed = client.get(f"/api/v1/connectors/instances/{instance_id}/tools")
    assert listed.json()["items"] == []


def test_oauth_unsupported_kind_and_invalid_state(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    unsupported = client.post("/api/v1/connectors/oauth/start", json={"kind": "mcp"})
    assert unsupported.status_code == 503, unsupported.text
    assert unsupported.json()["error"]["details"]["reason"] == "oauth_not_supported"

    no_instance = client.post("/api/v1/connectors/oauth/start", json={"kind": "github"})
    assert no_instance.status_code == 400, no_instance.text
    assert no_instance.json()["error"]["details"]["reason"] == "instance_required"

    callback = client.get("/api/v1/connectors/oauth/callback", params={
        "state": "os_missing", "code": "abc",
    })
    assert callback.status_code == 400, callback.text
    assert callback.json()["error"]["code"] == "CONNECTOR_OAUTH_STATE_INVALID"


def test_mcp_instance_visual_config_probes_by_server_shape(
    env: tuple[Path, TestClient]
) -> None:
    _db, client = env
    catalog = client.get("/api/v1/connectors/catalog").json()["items"]
    assert any(row["kind"] == "mcp" for row in catalog)

    created = client.post("/api/v1/connectors/instances", json={
        "kind": "mcp",
        "displayName": "我的 MCP",
        "config": {"servers": {
            "knowledge": {"type": "http", "url": "https://mcp.example.com/mcp"},
        }},
    })
    assert created.status_code == 201, created.text
    instance_id = created.json()["instanceId"]
    ok = client.post(f"/api/v1/connectors/instances/{instance_id}/probe")
    assert ok.json()["ok"] is True
    assert ok.json()["executionSupported"] is True
    assert ok.json()["remoteChecked"] is False

    patch = client.patch(f"/api/v1/connectors/instances/{instance_id}", json={
        "config": {"servers": {"broken": {"type": "http", "url": ""}}},
    })
    assert patch.status_code == 200, patch.text
    assert patch.json()["lastProbeAt"] is None
    failed = client.post(f"/api/v1/connectors/instances/{instance_id}/probe")
    assert failed.json()["ok"] is False
    assert "url required" in failed.json()["error"]


def test_mcp_connector_management_requires_admin(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    username = f"connector_member_{int(time.time() * 1000)}"
    created = client.post("/api/v1/users", json={
        "username": username,
        "password": "member-pw-123",
        "roles": ["member"],
    })
    assert created.status_code == 201, created.text
    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login", json={
        "username": username, "password": "member-pw-123",
    })
    assert login.status_code == 200, login.text

    denied = client.post("/api/v1/connectors/instances", json={
        "kind": "mcp",
        "displayName": "成员 MCP",
        "config": {"servers": {
            "local": {"type": "http", "url": "https://mcp.example.com/mcp"},
        }},
    })
    assert denied.status_code == 403
    assert denied.json()["error"]["details"]["reason"] == "mcp_requires_admin"

    # Non-executing credential records remain available to members.
    allowed = client.post("/api/v1/connectors/instances", json={
        "kind": "webhook",
        "displayName": "成员回调",
        "config": {"url": "https://example.com/hook"},
    })
    assert allowed.status_code == 201, allowed.text

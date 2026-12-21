"""D-07: real connector OAuth2 flow, refresh/revoke, adapters and tool execution."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.connectors import adapters, tokens, tool_catalog
from polyopus.domains.connectors.adapters import http as connector_http
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"
SECRET = "connector-secret"


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class _ProviderHandler(BaseHTTPRequestHandler):
    state: dict[str, Any] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _reply(
        self, status: int, payload: Any = None, *, headers: dict[str, str] | None = None,
    ) -> None:
        if payload is None:
            body = b""
        elif isinstance(payload, bytes):
            body = payload
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _read_body(self) -> tuple[bytes, str]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        content_type = str(self.headers.get("Content-Type") or "")
        return raw, content_type

    def _form_or_json(self) -> dict[str, Any]:
        raw, content_type = self._read_body()
        text = raw.decode("utf-8", errors="replace")
        if "json" in content_type or text.startswith("{"):
            try:
                value = json.loads(text) if text else {}
            except ValueError:
                return {}
            return value if isinstance(value, dict) else {}
        return {
            key: values[-1]
            for key, values in urllib.parse.parse_qs(text).items()
        }

    def do_POST(self) -> None:  # noqa: N802
        state = self.state
        path = urllib.parse.urlsplit(self.path).path
        if path == "/github/token":
            body = self._form_or_json()
            state.setdefault("github_token_requests", []).append(body)
            grant = str(body.get("grant_type") or "")
            if body.get("client_id") != "cid" or body.get("client_secret") != "csecret":
                self._reply(401, {"error": "invalid_client"})
                return
            if grant == "authorization_code":
                if str(body.get("code") or "").startswith("denied"):
                    self._reply(400, {
                        "error": "invalid_grant",
                        "error_description": "bad code",
                    })
                    return
                verifier = str(body.get("code_verifier") or "")
                expected = str(state.get("github_challenge") or "")
                if expected and _challenge(verifier) != expected:
                    self._reply(400, {"error": "invalid_grant"})
                    return
                token = "gho_initial"
                state["github_active_token"] = token
                state["github_valid_tokens"] = {token}
                self._reply(200, {
                    "access_token": token,
                    "refresh_token": "ghr_initial",
                    "token_type": "bearer",
                    "scope": "read:user",
                    "expires_in": 3600,
                })
                return
            if grant == "refresh_token":
                refresh = str(body.get("refresh_token") or "")
                if not refresh.startswith("ghr_"):
                    self._reply(400, {"error": "invalid_grant"})
                    return
                count = int(state.get("github_refresh_count", 0)) + 1
                state["github_refresh_count"] = count
                token = f"gho_refreshed_{count}"
                state["github_active_token"] = token
                state["github_valid_tokens"] = {token}
                self._reply(200, {
                    "access_token": token,
                    "refresh_token": f"ghr_refreshed_{count}",
                    "token_type": "bearer",
                    "scope": "read:user",
                    "expires_in": 3600,
                })
                return
            self._reply(400, {"error": "unsupported_grant_type"})
            return
        if path == "/feishu/token":
            body = self._form_or_json()
            state.setdefault("feishu_token_requests", []).append(body)
            if (
                body.get("client_id") != "app_1"
                or body.get("client_secret") != "app_secret_1"
            ):
                self._reply(200, {"code": 20002, "msg": "invalid client"})
                return
            grant = str(body.get("grant_type") or "")
            if grant == "authorization_code":
                verifier = str(body.get("code_verifier") or "")
                expected = str(state.get("feishu_challenge") or "")
                if expected and _challenge(verifier) != expected:
                    self._reply(200, {"code": 20003, "msg": "bad verifier"})
                    return
                state["feishu_active_token"] = "u-feishu-1"
                state["feishu_valid_tokens"] = {"u-feishu-1"}
                self._reply(200, {
                    "code": 0,
                    "access_token": "u-feishu-1",
                    "refresh_token": "ur-feishu-1",
                    "expires_in": 3600,
                    "scope": "offline_access contact:user.base:readonly",
                })
                return
            if grant == "refresh_token":
                count = int(state.get("feishu_refresh_count", 0)) + 1
                state["feishu_refresh_count"] = count
                token = f"u-feishu-refreshed-{count}"
                state["feishu_active_token"] = token
                state["feishu_valid_tokens"] = {token}
                self._reply(200, {
                    "code": 0,
                    "access_token": token,
                    "refresh_token": f"ur-feishu-refreshed-{count}",
                    "expires_in": 3600,
                })
                return
            self._reply(200, {"code": 20003, "msg": "unsupported grant"})
            return
        if path == "/feishu/api/im/v1/messages":
            raw, _content_type = self._read_body()
            body = json.loads(raw.decode("utf-8")) if raw else {}
            state.setdefault("feishu_messages", []).append({
                "query": dict(urllib.parse.parse_qsl(
                    urllib.parse.urlsplit(self.path).query,
                )),
                "body": body,
                "auth": self.headers.get("Authorization"),
            })
            if not self._valid_bearer("feishu"):
                self._reply(401, {"code": 99991663, "msg": "unauthorized"})
                return
            self._reply(200, {
                "code": 0,
                "data": {"message_id": "om_1", "chat_id": "oc_1"},
            })
            return
        self._reply(404, {"error": "not_found", "path": path})

    def _valid_bearer(self, provider: str) -> bool:
        header = str(self.headers.get("Authorization") or "")
        if not header.startswith("Bearer "):
            return False
        token = header[len("Bearer "):]
        return token in self.state.get(f"{provider}_valid_tokens", set())

    def do_GET(self) -> None:  # noqa: N802
        state = self.state
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path == "/github/api/user":
            state["github_user_calls"] = int(state.get("github_user_calls", 0)) + 1
            calls = int(state["github_user_calls"])
            mode = str(state.get("github_mode") or "ok")
            if mode == "401" or not self._valid_bearer("github"):
                self._reply(401, {"message": "Bad credentials"})
                return
            if mode == "429":
                self._reply(429, {"message": "rate limited"}, headers={"Retry-After": "1"})
                return
            if mode == "500" or (mode == "500_then_ok" and calls == 1):
                self._reply(500, {"message": "boom"})
                return
            self._reply(200, {
                "id": 1, "login": "octocat", "name": "Octo",
                "email": "octo@example.com",
                "avatar_url": "https://example.com/avatar.png",
                "html_url": "https://github.com/octocat",
            })
            return
        if path == "/github/api/repos/octo/demo":
            if not self._valid_bearer("github"):
                self._reply(401, {"message": "Bad credentials"})
                return
            self._reply(200, {
                "full_name": "octo/demo", "description": "Demo repo",
                "private": False, "default_branch": "main",
                "html_url": "https://github.com/octo/demo",
                "stargazers_count": 7, "open_issues_count": 2,
            })
            return
        if path == "/feishu/api/authen/v1/user_info":
            if not self._valid_bearer("feishu"):
                self._reply(401, {"code": 99991663, "msg": "unauthorized"})
                return
            self._reply(200, {
                "code": 0,
                "data": {
                    "name": "张三", "en_name": "Zhang",
                    "open_id": "ou_1", "union_id": "on_1", "user_id": "u_1",
                },
            })
            return
        self._reply(404, {"error": "not_found", "path": path})

    def do_DELETE(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        raw, _content_type = self._read_body()
        if path == "/github/revoke":
            self.state["github_revoke_count"] = int(
                self.state.get("github_revoke_count", 0)
            ) + 1
            auth = str(self.headers.get("Authorization") or "")
            expected = base64.b64encode(b"cid:csecret").decode("ascii")
            if auth != f"Basic {expected}":
                self._reply(401, {"message": "bad basic auth"})
                return
            body = json.loads(raw.decode("utf-8")) if raw else {}
            self.state["github_revoke_body"] = body
            self._reply(204)
            return
        self._reply(404, {"error": "not_found", "path": path})


@contextmanager
def _provider(state: dict[str, Any]) -> Iterator[str]:
    handler = type("Handler", (_ProviderHandler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    connector_http.reset_rate_limiter()
    db = tmp_path / "connectors-oauth.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key=SECRET, access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client


def _github_config(base: str, **overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "client_id": "cid",
        "client_secret": "csecret",
        "authorize_url": f"{base}/github/authorize",
        "token_url": f"{base}/github/token",
        "api_base_url": f"{base}/github/api",
        "revoke_url": f"{base}/github/revoke",
        "allowPrivateNetwork": True,
        "maxRetries": 0,
    }
    config.update(overrides)
    return config


def _feishu_config(base: str, **overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "app_id": "app_1",
        "app_secret": "app_secret_1",
        "authorize_url": f"{base}/feishu/authorize",
        "token_url": f"{base}/feishu/token",
        "api_base_url": f"{base}/feishu/api",
        "allowPrivateNetwork": True,
        "maxRetries": 0,
    }
    config.update(overrides)
    return config


def _create_connector(
    client: TestClient, kind: str, name: str, config: dict[str, Any],
) -> dict[str, Any]:
    created = client.post("/api/v1/connectors/instances", json={
        "kind": kind, "displayName": name, "config": config,
    })
    assert created.status_code == 201, created.text
    return created.json()


def test_github_oauth_pkce_refresh_revoke_and_tools(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    state: dict[str, Any] = {}
    with _provider(state) as base:
        instance = _create_connector(
            client, "github", "GitHub OAuth", _github_config(base),
        )
        instance_id = str(instance["instanceId"])
        assert instance["status"] == "pending"
        assert instance["executionSupported"] is True
        assert instance["credentialOnly"] is False
        assert instance["executionReady"] is False
        assert instance["oauthStatus"] == "unauthorized"
        assert "csecret" not in json.dumps(instance)

        # Remote probe cannot succeed before authorization.
        failed_probe = client.post(
            f"/api/v1/connectors/instances/{instance_id}/probe",
        )
        assert failed_probe.status_code == 200, failed_probe.text
        assert failed_probe.json()["ok"] is False
        assert failed_probe.json()["status"] != "active"
        assert failed_probe.json()["mode"] == "remote_probe"

        started = client.post("/api/v1/connectors/oauth/start", json={
            "kind": "github",
            "instanceId": instance_id,
            "redirectUri": "http://127.0.0.1:8000/api/v1/connectors/oauth/callback",
        })
        assert started.status_code == 200, started.text
        start = started.json()
        assert start["status"] == "pending"
        assert start["scopes"] == ["read:user"]
        parsed = urllib.parse.urlsplit(start["authorizeUrl"])
        params = dict(urllib.parse.parse_qsl(parsed.query))
        assert params["client_id"] == "cid"
        assert params["redirect_uri"] == "http://127.0.0.1:8000/api/v1/connectors/oauth/callback"
        assert params["response_type"] == "code"
        assert params["scope"] == "read:user"
        assert params["state"] == start["stateId"]
        assert params["code_challenge_method"] == "S256"
        assert len(params["code_challenge"]) == 43
        state["github_challenge"] = params["code_challenge"]

        callback = client.get("/api/v1/connectors/oauth/callback", params={
            "state": start["stateId"], "code": "code-123",
        })
        assert callback.status_code == 200, callback.text
        body = callback.json()
        assert body["status"] == "authorized"
        assert body["ok"] is True
        assert body["instanceStatus"] == "active"
        assert body["toolsCount"] == 3
        assert body["errors"] == []
        assert body["instance"]["authorized"] is True
        assert body["instance"]["oauthStatus"] == "authorized"
        assert body["instance"]["providerAccount"] == "octocat"
        assert body["instance"]["scopes"] == ["read:user"]
        assert isinstance(body["instance"]["tokenExpiresAt"], int)
        assert isinstance(body["instance"]["executionReady"], bool)
        assert body["instance"]["executionReady"] is True
        raw_callback = json.dumps(body)
        assert "gho_initial" not in raw_callback
        assert "ghr_initial" not in raw_callback
        assert "access_token" not in raw_callback

        # Replaying the same state is rejected.
        replay = client.get("/api/v1/connectors/oauth/callback", params={
            "state": start["stateId"], "code": "code-123",
        })
        assert replay.status_code == 400, replay.text
        assert replay.json()["error"]["code"] == "CONNECTOR_OAUTH_STATE_INVALID"

        conn = m.connect(db)
        try:
            row = conn.execute(
                "SELECT config_enc FROM connector_instances WHERE instance_id = ?",
                (instance_id,),
            ).fetchone()
            assert row is not None
            encrypted = str(row["config_enc"])
            assert "gho_initial" not in encrypted
            assert "csecret" not in encrypted
            config = tokens.load_config(row, SECRET)
            assert config["access_token"] == "gho_initial"
            assert config["refresh_token"] == "ghr_initial"

            tools = client.get(
                f"/api/v1/connectors/instances/{instance_id}/tools",
            ).json()["items"]
            assert {item["toolName"] for item in tools} == {
                "user.get", "repo.get", "issue.list",
            }
            assert all(item["toolKey"].startswith(f"github.{instance_id}.") for item in tools)

            output = tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=instance_id,
                server="github", tool_name="user.get", arguments={},
                secret_key=SECRET,
            )
            assert output["login"] == "octocat"
            repo = tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=instance_id,
                server="github", tool_name="repo.get",
                arguments={"owner": "octo", "repo": "demo"},
                secret_key=SECRET,
            )
            assert repo["fullName"] == "octo/demo"
            assert repo["stars"] == 7

            # Expire the access token and verify automatic refresh.
            conn.execute(
                "UPDATE connector_instances SET auth_expires_at = ?"
                " WHERE instance_id = ?",
                (int(time.time()) - 5, instance_id),
            )
            conn.commit()
            refreshed_tool = tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=instance_id,
                server="github", tool_name="user.get", arguments={},
                secret_key=SECRET,
            )
            assert refreshed_tool["login"] == "octocat"
            assert int(state.get("github_refresh_count", 0)) == 1
            assert state["github_active_token"] == "gho_refreshed_1"
            row = conn.execute(
                "SELECT config_enc, auth_expires_at, last_refresh_at"
                " FROM connector_instances WHERE instance_id = ?",
                (instance_id,),
            ).fetchone()
            assert row is not None
            current = tokens.load_config(row, SECRET)
            assert current["access_token"] == "gho_refreshed_1"
            assert int(row["auth_expires_at"]) > int(time.time())
            assert row["last_refresh_at"] is not None
        finally:
            conn.close()

        forced = client.post(
            f"/api/v1/connectors/instances/{instance_id}/oauth/refresh",
        )
        assert forced.status_code == 200, forced.text
        assert forced.json()["refreshed"] is True
        assert int(state.get("github_refresh_count", 0)) == 2
        assert forced.json()["expiresAt"] is not None

        revoked = client.post(
            f"/api/v1/connectors/instances/{instance_id}/oauth/revoke",
        )
        assert revoked.status_code == 200, revoked.text
        revoked_body = revoked.json()
        assert revoked_body["revoked"] is True
        assert revoked_body["remoteRevoked"] is True
        assert revoked_body["authorized"] is False
        assert revoked_body["toolsCount"] == 0
        assert int(state.get("github_revoke_count", 0)) == 1
        assert state["github_revoke_body"]["access_token"].startswith("gho_")
        assert client.get(
            f"/api/v1/connectors/instances/{instance_id}/tools",
        ).json()["items"] == []

        conn = m.connect(db)
        try:
            row = conn.execute(
                "SELECT config_enc FROM connector_instances WHERE instance_id = ?",
                (instance_id,),
            ).fetchone()
            assert row is not None
            cleaned = tokens.load_config(row, SECRET)
            assert "access_token" not in cleaned
            assert "refresh_token" not in cleaned
            rows = conn.execute(
                "SELECT action, detail_json FROM audit_log"
                " WHERE resource_type = 'connector' AND resource_id = ?",
                (instance_id,),
            ).fetchall()
            actions = {str(item["action"]) for item in rows}
            assert {
                "connector.oauth_start", "connector.oauth_callback",
                "connector.oauth_refresh", "connector.oauth_revoke",
                "connector.tool_call",
            } <= actions
            audit_text = " ".join(str(item["detail_json"]) for item in rows)
            assert "gho_" not in audit_text
            assert "ghr_" not in audit_text
            assert "csecret" not in audit_text
        finally:
            conn.close()


def test_probe_failure_cannot_activate_and_adapter_error_classification(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    state: dict[str, Any] = {}
    with _provider(state) as base:
        # Wrong token -> remote probe fails, PATCH active is rejected.
        bad = _create_connector(
            client, "github", "GitHub Bad", _github_config(
                base, access_token="gho_bad",
            ),
        )
        bad_id = str(bad["instanceId"])
        state["github_valid_tokens"] = {"gho_other"}
        rejected = client.patch(
            f"/api/v1/connectors/instances/{bad_id}",
            json={"status": "active"},
        )
        assert rejected.status_code == 502, rejected.text
        assert rejected.json()["error"]["details"]["reason"] == "probe_failed"
        listed = client.get("/api/v1/connectors/instances").json()["items"]
        row = next(item for item in listed if item["instanceId"] == bad_id)
        assert row["status"] == "error"
        assert row["executionReady"] is False

        adapter = adapters.get_adapter("github")
        assert adapter is not None
        config = {
            **_github_config(base),
            "access_token": "gho_initial",
            "maxRetries": 1,
            "retryBaseSeconds": 0.001,
            "rateLimitPerMinute": 0,
        }
        state["github_valid_tokens"] = {"gho_initial"}
        state["github_mode"] = "500_then_ok"
        state["github_user_calls"] = 0
        output = adapter.call_tool(config, "user.get", {})
        assert output["login"] == "octocat"
        assert state["github_user_calls"] == 2  # retried once

        state["github_mode"] = "500"
        state["github_user_calls"] = 0
        with pytest.raises(AppError) as exhausted:
            adapter.call_tool(config, "user.get", {})
        assert exhausted.value.code == "CONNECTOR_EXECUTION_FAILED"
        assert exhausted.value.details["retryable"] is True
        assert exhausted.value.details["statusCode"] == 500

        state["github_mode"] = "401"
        with pytest.raises(AppError) as auth_failed:
            adapter.call_tool({**config, "maxRetries": 0}, "user.get", {})
        assert auth_failed.value.code == "CONNECTOR_INVALID_CREDENTIALS"

        state["github_mode"] = "429"
        with pytest.raises(AppError) as limited:
            adapter.call_tool({**config, "maxRetries": 0}, "user.get", {})
        assert limited.value.code == "RATE_LIMITED"
        assert limited.value.details["reason"] == "connector_upstream_rate_limited"

        state["github_mode"] = "ok"
        blocked = {
            **_github_config(base, allowPrivateNetwork=False),
            "access_token": "gho_initial",
        }
        with pytest.raises(AppError) as ssrf:
            adapter.call_tool(blocked, "user.get", {})
        assert ssrf.value.code == "CONNECTOR_NETWORK_BLOCKED"


def test_feishu_oauth_and_message_execution(env: tuple[Path, TestClient]) -> None:
    db, client = env
    state: dict[str, Any] = {}
    with _provider(state) as base:
        instance = _create_connector(
            client, "feishu", "飞书 OAuth", _feishu_config(base),
        )
        instance_id = str(instance["instanceId"])
        started = client.post("/api/v1/connectors/oauth/start", json={
            "kind": "feishu",
            "instanceId": instance_id,
            "redirectUri": "http://127.0.0.1:8000/cb",
        })
        assert started.status_code == 200, started.text
        params = dict(urllib.parse.parse_qsl(
            urllib.parse.urlsplit(started.json()["authorizeUrl"]).query,
        ))
        assert "offline_access" in params["scope"]
        assert params["state"] == started.json()["stateId"]
        state["feishu_challenge"] = params["code_challenge"]

        callback = client.get("/api/v1/connectors/oauth/callback", params={
            "state": started.json()["stateId"], "code": "feishu-code",
        })
        assert callback.status_code == 200, callback.text
        body = callback.json()
        assert body["instanceStatus"] == "active"
        assert body["toolsCount"] == 2
        assert body["instance"]["providerAccount"] == "张三"
        assert body["instance"]["oauthStatus"] == "authorized"

        conn = m.connect(db)
        try:
            sent = tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=instance_id,
                server="feishu", tool_name="message.send",
                arguments={"receiveId": "ou_2", "text": "hello"},
                secret_key=SECRET,
            )
            assert sent["messageId"] == "om_1"
            assert sent["chatId"] == "oc_1"
            assert state["feishu_messages"][0]["query"]["receive_id_type"] == "open_id"
            sent_payload = state["feishu_messages"][0]["body"]
            assert sent_payload["receive_id"] == "ou_2"
            assert json.loads(sent_payload["content"]) == {"text": "hello"}
            assert state["feishu_messages"][0]["auth"] == "Bearer u-feishu-1"

            info = tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=instance_id,
                server="feishu", tool_name="user.info", arguments={},
                secret_key=SECRET,
            )
            assert info["name"] == "张三"
            assert info["openId"] == "ou_1"
        finally:
            conn.close()


class _FakeImap:
    raw_message = (
        b"From: Alice <alice@example.com>\r\n"
        b"To: Bob <bob@example.com>\r\n"
        b"Subject: =?utf-8?b?5rWL6K+V6YKu5Lu2?=\r\n"
        b"Date: Mon, 21 Dec 2026 10:00:00 +0800\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        + "上线检查已完成".encode()
    )

    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.logged_out = False

    def login(self, username: str, password: str) -> tuple[str, list[bytes]]:
        if password != "app-password":
            raise __import__("imaplib").IMAP4.error("AUTHENTICATIONFAILED")
        return "OK", [b"logged in"]

    def list(self) -> tuple[str, list[bytes]]:
        return "OK", [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren) "/" "Archive"',
        ]

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
        return "OK", [b"2"]

    def search(self, charset: Any, criteria: str) -> tuple[str, list[bytes]]:
        return "OK", [b"1 2"]

    def fetch(self, msg_id: str, parts: str) -> tuple[str, list[Any]]:
        return "OK", [(b"1 (RFC822 {1}", self.raw_message), b")"]

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        return "BYE", [b"bye"]


def test_imap_probe_and_fetch_latest(
    env: tuple[Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    import polyopus.domains.connectors.adapters.imap as imap_adapter

    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", _FakeImap)
    instance = _create_connector(client, "imap", "工作邮箱", {
        "host": "imap.example.test",
        "port": 993,
        "username": "bob@example.com",
        "password": "app-password",
    })
    instance_id = str(instance["instanceId"])
    assert instance["status"] == "pending"
    assert instance["executionSupported"] is True
    assert instance["credentialOnly"] is False
    assert "app-password" not in json.dumps(instance)

    probe = client.post(f"/api/v1/connectors/instances/{instance_id}/probe")
    assert probe.status_code == 200, probe.text
    assert probe.json()["ok"] is True
    assert probe.json()["mode"] == "remote_probe"
    assert probe.json()["remoteChecked"] is True
    assert probe.json()["status"] == "active"
    assert probe.json()["providerAccount"] == "bob@example.com"
    assert probe.json()["toolsCount"] == 2

    conn = m.connect(db)
    try:
        folders = tool_catalog.call_tool(
            conn, tenant_id="default", instance_id=instance_id,
            server="imap", tool_name="folders", arguments={},
            secret_key=SECRET,
        )
        assert folders["folders"] == ["INBOX", "Archive"]
        fetched = tool_catalog.call_tool(
            conn, tenant_id="default", instance_id=instance_id,
            server="imap", tool_name="fetch_latest",
            arguments={"limit": 1}, secret_key=SECRET,
        )
        assert fetched["count"] == 1
        message = fetched["messages"][0]
        assert message["from"].startswith("Alice")
        assert message["subject"] == "测试邮件"
        assert "上线检查已完成" in message["snippet"]
    finally:
        conn.close()


def test_connector_rate_limit(env: tuple[Path, TestClient]) -> None:
    db, client = env
    state: dict[str, Any] = {
        "github_valid_tokens": {"gho_initial"},
        "github_active_token": "gho_initial",
        "github_mode": "ok",
    }
    with _provider(state) as base:
        instance = _create_connector(
            client, "github", "限量 GitHub", _github_config(
                base, access_token="gho_initial", rateLimitPerMinute=1,
            ),
        )
        instance_id = str(instance["instanceId"])
        activated = client.patch(
            f"/api/v1/connectors/instances/{instance_id}",
            json={"status": "active"},
        )
        assert activated.status_code == 200, activated.text
        assert activated.json()["status"] == "active"

        conn = m.connect(db)
        try:
            first = tool_catalog.call_tool(
                conn, tenant_id="default", instance_id=instance_id,
                server="github", tool_name="user.get", arguments={},
                secret_key=SECRET,
            )
            assert first["login"] == "octocat"
            with pytest.raises(AppError) as limited:
                tool_catalog.call_tool(
                    conn, tenant_id="default", instance_id=instance_id,
                    server="github", tool_name="user.get", arguments={},
                    secret_key=SECRET,
                )
            assert limited.value.code == "RATE_LIMITED"
            assert limited.value.details["reason"] == "connector_rate_limited"
            rows = conn.execute(
                "SELECT action, detail_json FROM audit_log"
                " WHERE resource_type = 'connector' AND resource_id = ?",
                (instance_id,),
            ).fetchall()
            actions = {str(row["action"]) for row in rows}
            assert {"connector.probe", "connector.discover", "connector.tool_call"} <= actions
            text = " ".join(str(row["detail_json"]) for row in rows)
            assert "gho_initial" not in text
            assert "csecret" not in text
            encrypted = conn.execute(
                "SELECT config_enc FROM connector_instances WHERE instance_id = ?",
                (instance_id,),
            ).fetchone()[0]
            assert "gho_initial" not in str(encrypted)
            assert "csecret" not in str(encrypted)
            decrypted = secretbox.decrypt(str(encrypted), SECRET, purpose="connector")
            assert "gho_initial" in decrypted
        finally:
            conn.close()

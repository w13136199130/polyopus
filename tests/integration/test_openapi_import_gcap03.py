"""G-CAP-03: OpenAPI/Swagger import -> tools + connector instance execution.

covers: T-CAP-07
"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import threading
import urllib.parse
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.connectors import adapters, catalog, tokens, tool_catalog
from polyopus.domains.connectors import service as connectors
from polyopus.domains.tools import service as tools_service
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, tool_runtime

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
SECRET = "openapi-test-secret"
PASSWORD = "admin-pw"


class ApiHandler(BaseHTTPRequestHandler):
    requests: list[dict[str, Any]] = []
    spec_payload: dict[str, Any] | None = None
    ref_payload: dict[str, Any] | None = None

    def log_message(self, *args: object) -> None:  # silence test output
        pass

    def _handle(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            body: Any = json.loads(raw) if raw else None
        except ValueError:
            body = raw.decode("utf-8", errors="replace")
        ApiHandler.requests.append({
            "method": self.command,
            "path": parsed.path,
            "query": dict(urllib.parse.parse_qsl(parsed.query)),
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        })
        if parsed.path == "/openapi.json":
            self._json(ApiHandler.spec_payload or {})
            return
        if parsed.path == "/schemas/common.json":
            self._json(ApiHandler.ref_payload or {})
            return
        if parsed.path == "/api/upload" and self.command == "POST":
            self._json({
                "contentType": self.headers.get("Content-Type", ""),
                "body": raw.decode("utf-8", errors="replace"),
                "length": len(raw),
            })
            return
        if parsed.path == "/api/users/42" and self.command == "GET":
            self._json({"id": "42", "name": "Ada", "verbose": True})
            return
        if parsed.path == "/api/users" and self.command == "POST":
            self._json({"created": True, "user": body}, status=201)
            return
        if parsed.path == "/api/echo" and self.command == "GET":
            query = dict(urllib.parse.parse_qsl(parsed.query))
            query.pop("key", None)
            self._json({"query": query})
            return
        if parsed.path == "/oauth/token" and self.command == "POST":
            form = dict(urllib.parse.parse_qsl(raw.decode("utf-8", errors="replace")))
            if form.get("grant_type") == "refresh_token":
                access = "oauth-access-refreshed"
                refresh = form.get("refresh_token") or "oauth-refresh"
            else:
                access = "oauth-access-1"
                refresh = "oauth-refresh-1"
            self._json({
                "access_token": access,
                "refresh_token": refresh,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "read write",
            })
            return
        if parsed.path == "/oauth/token-json" and self.command == "POST":
            self._json({
                "access_token": "oauth-json-access",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "read",
            })
            return
        if parsed.path == "/oauth/revoke" and self.command == "POST":
            self._json({"revoked": True})
            return
        self._json({"error": "not found"}, status=404)

    def _json(self, value: Any, status: int = 200) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle


@pytest.fixture()
def api_server() -> Iterator[str]:
    ApiHandler.requests = []
    ApiHandler.spec_payload = None
    ApiHandler.ref_payload = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), ApiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "gcap03.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _spec(base_url: str) -> dict[str, Any]:
    return {
        "openapi": "3.0.3",
        "info": {"title": "Demo API", "version": "1.0.0"},
        "servers": [{"url": f"{base_url}/api"}],
        "paths": {
            "/users/{id}": {
                "get": {
                    "operationId": "getUser",
                    "summary": "Get a user",
                    "description": "Return one user by id.",
                    "parameters": [
                        {
                            "name": "id", "in": "path", "required": True,
                            "schema": {"type": "string"},
                        },
                        {
                            "name": "verbose", "in": "query",
                            "schema": {"type": "boolean"},
                        },
                    ],
                    "responses": {"200": {"description": "ok"}},
                },
                "head": {
                    "operationId": "headUser",
                    "responses": {"200": {"description": "ok"}},
                },
            },
            "/users": {
                "post": {
                    "operationId": "createUser",
                    "summary": "Create user",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "name": {"type": "string"},
                                        "age": {"type": "integer"},
                                    },
                                    "required": ["name"],
                                },
                            },
                        },
                    },
                    "responses": {"201": {"description": "created"}},
                },
            },
        },
    }


def _seed_thread(conn: sqlite3.Connection, workspace: Path, thread_id: str,
                 turn_id: str, instance_id: str) -> None:
    now = 1797990000
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " settings_json, created_at, updated_at)"
        " VALUES ('default', ?, 'u_cap', 'openapi', 'active', ?, ?, ?)",
        (thread_id, json.dumps({"connectorIds": [instance_id]}), now, now),
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default', ?, ?, ?, 'user', '问题', 'completed', 1, ?, ?)",
        (f"m_{turn_id}", thread_id, turn_id, now, now),
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default', ?, ?, ?, 'queued', 'act', 1, ?, ?)",
        (turn_id, thread_id, f"m_{turn_id}", now, now),
    )
    conn.commit()


def test_inline_import_executes_get_post_with_auth_and_redacts_secrets(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    imported = connectors.import_openapi(
        conn,
        tenant_id="default",
        owner_id="u_cap",
        spec=_spec(api_server),
        auth={"type": "bearer", "token": "super-secret-token"},
        secret_key=SECRET,
    )
    instance_id = str(imported["instanceId"])
    tools = {item["toolKey"]: item for item in imported["tools"]}
    assert len(tools) == 2
    assert any("HEAD" in warning for warning in imported["warnings"])

    get_key = next(key for key in tools if key.endswith(".getUser"))
    post_key = next(key for key in tools if key.endswith(".createUser"))
    assert tools[get_key]["source"] == "openapi"
    assert tools[get_key]["risk"] == "low"
    assert tools[get_key]["sideEffects"] is False
    assert tools[get_key]["inputSchema"]["required"] == ["id"]
    assert set(tools[get_key]["inputSchema"]["properties"]) == {"id", "verbose"}
    assert tools[post_key]["risk"] == "high"
    assert tools[post_key]["sideEffects"] is True
    assert set(tools[post_key]["inputSchema"]["properties"]) == {"name", "age"}

    instance = conn.execute(
        "SELECT * FROM connector_instances WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()
    assert instance is not None
    assert instance["kind"] == "openapi"
    assert instance["status"] == "active"
    assert int(instance["tools_count"]) == 2
    assert "super-secret-token" not in str(instance["config_enc"])
    config = tokens.load_config(instance, SECRET, conn=conn)
    assert config["baseUrl"] == f"{api_server}/api"
    assert config["auth"]["token"] == "super-secret-token"
    assert set(config["operations"]) == {"getUser", "createUser"}

    assert conn.execute(
        "SELECT count(*) FROM connector_tools WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()[0] == 2
    global_rows = conn.execute(
        "SELECT tool_key, source FROM tools WHERE source = 'openapi'",
    ).fetchall()
    assert {str(row["tool_key"]) for row in global_rows} == set(tools)
    assert catalog.list_catalog(conn)
    listed = tools_service.list_tools(conn, source="openapi")
    assert {item["toolKey"] for item in listed} == set(tools)

    bindings = {
        item.tool_key: item
        for item in tool_catalog.bindings(
            conn, tenant_id="default", selected_instance_ids=[instance_id],
        )
    }
    assert bindings[get_key].source == "openapi"
    assert bindings[get_key].risk == "low"
    assert bindings[get_key].side_effects is False
    assert bindings[post_key].risk == "high"
    assert bindings[post_key].side_effects is True

    get_out = tool_catalog.call_tool(
        conn, tenant_id="default", instance_id=instance_id,
        server="openapi", tool_name="getUser",
        arguments={"id": "42", "verbose": True}, secret_key=SECRET,
    )
    assert get_out["statusCode"] == 200
    assert get_out["json"] == {"id": "42", "name": "Ada", "verbose": True}
    request = ApiHandler.requests[-1]
    assert request["method"] == "GET"
    assert request["path"] == "/api/users/42"
    assert request["query"] == {"verbose": "true"}
    assert request["headers"]["authorization"] == "Bearer super-secret-token"

    post_out = tool_catalog.call_tool(
        conn, tenant_id="default", instance_id=instance_id,
        server="openapi", tool_name="createUser",
        arguments={"name": "Ada", "age": 36}, secret_key=SECRET,
    )
    assert post_out["statusCode"] == 201
    assert post_out["json"]["created"] is True
    request = ApiHandler.requests[-1]
    assert request["method"] == "POST"
    assert request["path"] == "/api/users"
    assert request["body"] == {"name": "Ada", "age": 36}
    assert request["headers"]["authorization"] == "Bearer super-secret-token"

    probe = connectors.probe(
        conn, tenant_id="default", instance_id=instance_id,
        secret_key=SECRET, actor_id="u_cap",
    )
    assert probe["ok"] is True
    assert probe["executionSupported"] is True
    audit_actions = {
        str(row[0]) for row in conn.execute(
            "SELECT action FROM audit_log WHERE resource_id = ?",
            (instance_id,),
        ).fetchall()
    }
    assert {"connector.openapi_import", "connector.tool_call"} <= audit_actions


def test_api_key_query_auth_and_swagger_2_import(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    swagger = {
        "swagger": "2.0",
        "info": {"title": "Legacy API", "version": "2.0"},
        "paths": {
            "/echo": {
                "get": {
                    "operationId": "echoQuery",
                    "parameters": [
                        {"name": "q", "in": "query", "type": "string"},
                    ],
                    "responses": {"200": {"description": "ok"}},
                },
            },
        },
    }
    imported = connectors.import_openapi(
        conn,
        tenant_id="default",
        owner_id="u_cap",
        spec=swagger,
        base_url=f"{api_server}/api",
        auth={
            "type": "apiKey", "apiKey": "query-secret",
            "in": "query", "queryName": "key",
        },
        name="Legacy",
        secret_key=SECRET,
    )
    instance_id = str(imported["instanceId"])
    tool_key = next(iter(imported["tools"]))["toolKey"]
    assert tool_key.endswith(".echoQuery")
    out = tool_catalog.call_tool(
        conn, tenant_id="default", instance_id=instance_id,
        server="openapi", tool_name="echoQuery",
        arguments={"q": "hello"}, secret_key=SECRET,
    )
    assert out["statusCode"] == 200
    assert out["json"]["query"] == {"q": "hello"}
    assert "query-secret" not in json.dumps(out, ensure_ascii=False)
    request = ApiHandler.requests[-1]
    assert request["method"] == "GET"
    assert request["path"] == "/api/echo"
    assert request["query"] == {"q": "hello", "key": "query-secret"}


def test_reimport_same_name_refreshes_instance_and_removes_stale_tools(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    first = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=_spec(api_server), name="Refresh API", secret_key=SECRET,
    )
    instance_id = str(first["instanceId"])
    second_spec = {
        "openapi": "3.0.3",
        "info": {"title": "Refresh API", "version": "2.0.0"},
        "servers": [{"url": f"{api_server}/api"}],
        "paths": {
            "/echo": {
                "get": {
                    "operationId": "echoQuery",
                    "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "ok"}},
                },
            },
        },
    }
    second = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=second_spec, name="Refresh API", secret_key=SECRET,
    )
    assert second["instanceId"] == instance_id
    assert len(second["tools"]) == 1
    remaining = conn.execute(
        "SELECT tool_key FROM tools WHERE source = 'openapi'",
    ).fetchall()
    assert [str(row[0]) for row in remaining] == [second["tools"][0]["toolKey"]]
    assert conn.execute(
        "SELECT count(*) FROM connector_tools WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()[0] == 1


def test_invalid_specs_and_missing_base_url_return_structured_errors(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    with pytest.raises(AppError) as bad_version:
        connectors.import_openapi(
            conn, tenant_id="default", owner_id="u_cap",
            spec={"openapi": "2.9", "paths": {}},
            base_url=f"{api_server}/api", secret_key=SECRET,
        )
    assert bad_version.value.code == "OPENAPI_SPEC_INVALID"
    assert bad_version.value.details["reason"] == "unsupported_version"

    no_ops = {
        "openapi": "3.0.3", "info": {"title": "Empty"},
        "servers": [{"url": f"{api_server}/api"}],
        "paths": {"/x": {"head": {"responses": {"200": {"description": "ok"}}}}},
    }
    with pytest.raises(AppError) as empty:
        connectors.import_openapi(
            conn, tenant_id="default", owner_id="u_cap",
            spec=no_ops, secret_key=SECRET,
        )
    assert empty.value.code == "OPENAPI_SPEC_INVALID"
    assert empty.value.details["reason"] == "no_supported_operations"

    no_base = {
        "openapi": "3.0.3", "info": {"title": "No server"},
        "paths": {"/ping": {"get": {"operationId": "ping"}}},
    }
    with pytest.raises(AppError) as missing_base:
        connectors.import_openapi(
            conn, tenant_id="default", owner_id="u_cap",
            spec=no_base, secret_key=SECRET,
        )
    assert missing_base.value.code == "OPENAPI_SPEC_INVALID"
    assert missing_base.value.details["reason"] == "base_url_required"

    with pytest.raises(AppError) as missing_input:
        connectors.import_openapi(
            conn, tenant_id="default", owner_id="u_cap",
            secret_key=SECRET,
        )
    assert missing_input.value.code == "VALIDATION_FAILED"


def test_import_api_fetches_url_spec_and_lists_tools(
    tmp_path: Path, api_server: str,
) -> None:
    ApiHandler.spec_payload = _spec(api_server)
    db = tmp_path / "gcap03-api.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        imported = client.post("/api/v1/connectors/openapi/import", json={
            "url": f"{api_server}/openapi.json",
            "name": "HTTP Import",
            "auth": {"type": "bearer", "token": "api-token"},
        })
        assert imported.status_code == 200, imported.text
        body = imported.json()
        assert body["instanceId"].startswith("ci_")
        assert {item["toolKey"].rsplit(".", 1)[-1] for item in body["tools"]} == {
            "getUser", "createUser",
        }
        assert all(item["source"] == "openapi" for item in body["tools"])
        listed = client.get("/api/v1/tools", params={"source": "openapi"})
        assert listed.status_code == 200, listed.text
        assert len(listed.json()["items"]) == 2
        catalog_response = client.get("/api/v1/connectors/catalog")
        assert catalog_response.status_code == 200
        assert any(
            item["kind"] == "openapi"
            for item in catalog_response.json()["items"]
        )


class _ToolGateway:
    def __init__(self, wire_name: str) -> None:
        self.wire_name = wire_name
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1 and req.tools:
            yield gt.ToolCallDelta(
                id="tc_openapi_1", name=self.wire_name,
                arguments_json=json.dumps({"id": "42"}),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="done")
        yield gt.FinishDelta(reason="stop")


def test_engine_exposes_openapi_tool_with_source_and_policy(
    conn: sqlite3.Connection, tmp_path: Path, api_server: str,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    from polyopus.config import load_settings

    imported = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=_spec(api_server),
        auth={"type": "bearer", "token": "secret"},
        secret_key=load_settings().secret_key, default_open=True,
    )
    instance_id = str(imported["instanceId"])
    get_key = next(item["toolKey"] for item in imported["tools"]
                   if item["toolKey"].endswith(".getUser"))
    post_key = next(item["toolKey"] for item in imported["tools"]
                    if item["toolKey"].endswith(".createUser"))
    runtime_tools = tool_runtime._runtime_tools(
        conn, tenant_id="default", workspace=workspace, agent_id=None,
        session={"connectorIds": [instance_id]},
    )
    assert runtime_tools[get_key].policy.source == "openapi"
    assert runtime_tools[get_key].policy.risk == "low"
    assert runtime_tools[get_key].policy.side_effects is False
    assert runtime_tools[post_key].policy.source == "openapi"
    assert runtime_tools[post_key].policy.risk == "high"
    assert runtime_tools[post_key].policy.side_effects is True
    wire_name = runtime_tools[get_key].gateway.name

    _seed_thread(conn, workspace, "th_openapi", "tu_openapi", instance_id)
    gateway = _ToolGateway(wire_name)
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_openapi", model=gateway,
        config=engine.EngineConfig(workspace=workspace),
    ))
    assert result == "completed"
    started = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_openapi'"
        " AND type = 'tool.started' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert started is not None
    assert json.loads(str(started["payload_json"]))["source"] == "openapi"
    assert ApiHandler.requests[-1]["path"] == "/api/users/42"

def test_delete_openapi_instance_removes_imported_global_tools(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    imported = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=_spec(api_server), name="Disposable", secret_key=SECRET,
    )
    instance_id = str(imported["instanceId"])
    assert conn.execute(
        "SELECT count(*) FROM tools WHERE source = 'openapi'",
    ).fetchone()[0] == 2
    connectors.delete_instance(
        conn, tenant_id="default", instance_id=instance_id,
    )
    assert conn.execute(
        "SELECT count(*) FROM tools WHERE source = 'openapi'",
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT count(*) FROM connector_tools WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT count(*) FROM connector_instances WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()[0] == 0


def test_external_ref_multipart_upload_and_unsupported_feature_warnings(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    from polyopus.domains.connectors import openapi

    ApiHandler.ref_payload = {
        "components": {
            "schemas": {
                "UserInput": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "avatar": {"type": "string", "format": "binary"},
                    },
                    "required": ["name"],
                },
            },
        },
    }
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "External Demo", "version": "1.0.0"},
        "servers": [{"url": f"{api_server}/api"}],
        "webhooks": {"ping": {"post": {"responses": {"200": {"description": "ok"}}}}},
        "paths": {
            "/users": {
                "post": {
                    "operationId": "createExternalUser",
                    "callbacks": {"created": {}},
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "/schemas/common.json#/components/schemas/UserInput",
                                },
                            },
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "created",
                            "links": {"self": {"operationRef": "#/paths/~1users/post"}},
                        },
                    },
                },
            },
            "/upload": {
                "post": {
                    "operationId": "uploadFile",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "multipart/form-data": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "name": {"type": "string"},
                                        "avatar": {"type": "string", "format": "binary"},
                                    },
                                    "required": ["name", "avatar"],
                                },
                            },
                        },
                    },
                    "responses": {"200": {"description": "ok"}},
                },
            },
        },
    }
    ApiHandler.spec_payload = spec
    imported = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        url=f"{api_server}/openapi.json",
        allow_private_network=True,
        secret_key=SECRET,
    )
    warnings = " ".join(imported["warnings"])
    assert "webhooks" in warnings
    assert "callbacks" in warnings
    assert "links" in warnings
    assert "external $ref" not in warnings

    tools = {item["toolKey"]: item for item in imported["tools"]}
    user_key = next(key for key in tools if key.endswith(".createExternalUser"))
    upload_key = next(key for key in tools if key.endswith(".uploadFile"))
    assert set(tools[user_key]["inputSchema"]["properties"]) == {"name", "avatar"}
    assert "base64" in str(
        tools[upload_key]["inputSchema"]["properties"]["avatar"].get("description")
    )

    instance = conn.execute(
        "SELECT * FROM connector_instances WHERE instance_id = ?",
        (imported["instanceId"],),
    ).fetchone()
    config = tokens.load_config(instance, SECRET, conn=conn)
    external = openapi.call_operation(
        config, "createExternalUser", {"name": "Ada"},
    )
    assert external["statusCode"] == 201
    assert external["json"]["user"]["name"] == "Ada"

    payload = base64.b64encode(b"hello-avatar").decode("ascii")
    upload = openapi.call_operation(config, "uploadFile", {
        "name": "Ada",
        "avatar": {
            "filename": "avatar.txt", "contentBase64": payload,
            "mime": "text/plain",
        },
    })
    assert upload["statusCode"] == 200
    body = upload["json"]
    assert body["contentType"].startswith("multipart/form-data; boundary=")
    assert 'name="name"' in body["body"]
    assert "Ada" in body["body"]
    assert 'filename="avatar.txt"' in body["body"]
    assert "Content-Type: text/plain" in body["body"]
    assert "hello-avatar" in body["body"]


def test_oauth2_authorization_code_flow_refresh_revoke_and_bearer(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    external = {
        "openapi": "3.0.3",
        "info": {"title": "OAuth API", "version": "1.0.0"},
        "servers": [{"url": f"{api_server}/api"}],
        "components": {
            "securitySchemes": {
                "oauth": {
                    "type": "oauth2",
                    "flows": {
                        "authorizationCode": {
                            "authorizationUrl": f"{api_server}/oauth/authorize",
                            "tokenUrl": f"{api_server}/oauth/token",
                            "scopes": {
                                "read": "Read data",
                                "write": "Write data",
                            },
                        },
                    },
                },
            },
        },
        "paths": {
            "/echo": {
                "get": {
                    "operationId": "echoOauth",
                    "parameters": [
                        {"name": "q", "in": "query", "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "ok"}},
                },
            },
        },
    }
    auth = {
        "type": "oauth2",
        "clientId": "cid",
        "clientSecret": "csec",
        "scopes": ["read", "write"],
        "allowedScopes": ["read", "write"],
        "revokeUrl": f"{api_server}/oauth/revoke",
    }
    imported = connectors.import_openapi(
        conn,
        tenant_id="default",
        owner_id="u_cap",
        spec=external,
        auth=auth,
        name="OAuth API",
        allow_private_network=True,
        secret_key=SECRET,
    )
    instance_id = str(imported["instanceId"])
    instance = conn.execute(
        "SELECT * FROM connector_instances WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()
    assert instance is not None
    assert instance["auth_kind"] == "oauth2"
    assert instance["auth_authorized_at"] is None
    config = tokens.load_config(instance, SECRET, conn=conn)
    assert config["auth"]["authorizeUrl"] == f"{api_server}/oauth/authorize"
    assert config["auth"]["tokenUrl"] == f"{api_server}/oauth/token"
    assert config["auth"]["scopes"] == ["read", "write"]
    before_auth = next(
        item for item in connectors.list_instances(conn, tenant_id="default")
        if item["instanceId"] == instance_id
    )
    assert before_auth["executionReady"] is False
    assert before_auth["executionReason"] == "authorization_required"
    assert before_auth["oauthStatus"] == "unauthorized"

    with pytest.raises(AppError) as unauth:
        tool_catalog.call_tool(
            conn, tenant_id="default", instance_id=instance_id,
            server="openapi", tool_name="echoOauth",
            arguments={"q": "x"}, secret_key=SECRET,
        )
    assert unauth.value.code == "CONNECTOR_INVALID_CREDENTIALS"
    assert unauth.value.details["reason"] == "authorization_required"

    with pytest.raises(AppError) as bad_scope:
        connectors.oauth_start(
            conn, tenant_id="default", kind="openapi", secret_key=SECRET,
            instance_id=instance_id, scopes=["admin"],
            redirect_uri="https://example.test/cb", owner_id="u_cap",
        )
    assert bad_scope.value.code == "VALIDATION_FAILED"
    assert bad_scope.value.details["reason"] == "scope_not_allowed"

    started = connectors.oauth_start(
        conn, tenant_id="default", kind="openapi", secret_key=SECRET,
        instance_id=instance_id, scopes=["read"],
        redirect_uri="https://example.test/cb", owner_id="u_cap",
    )
    state_id = str(started["stateId"])
    authorize = urllib.parse.urlsplit(str(started["authorizeUrl"]))
    assert f"{authorize.scheme}://{authorize.netloc}{authorize.path}" == (
        f"{api_server}/oauth/authorize"
    )
    authorize_qs = dict(urllib.parse.parse_qsl(authorize.query))
    assert authorize_qs["client_id"] == "cid"
    assert authorize_qs["response_type"] == "code"
    assert authorize_qs["scope"] == "read"
    assert authorize_qs["redirect_uri"] == "https://example.test/cb"
    assert authorize_qs["state"] == state_id
    assert authorize_qs["code_challenge_method"] == "S256"

    authorized = connectors.oauth_callback(
        conn, tenant_id="default", state_id=state_id,
        code="auth-code-1", secret_key=SECRET, actor_id="u_cap",
    )
    assert authorized["ok"] is True, authorized
    assert authorized["status"] == "authorized"
    assert authorized["toolsCount"] == 1
    exchange_req = next(
        item for item in ApiHandler.requests
        if item["path"] == "/oauth/token"
    )
    exchange_form = dict(urllib.parse.parse_qsl(str(exchange_req["body"])))
    assert exchange_form["grant_type"] == "authorization_code"
    assert exchange_form["code"] == "auth-code-1"
    assert exchange_form["client_id"] == "cid"
    assert exchange_form["client_secret"] == "csec"
    assert exchange_form["redirect_uri"] == "https://example.test/cb"
    assert authorize_qs["code_challenge"] == adapters.pkce_challenge(
        exchange_form["code_verifier"]
    )

    instance = conn.execute(
        "SELECT * FROM connector_instances WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()
    assert instance is not None
    config = tokens.load_config(instance, SECRET, conn=conn)
    assert config["access_token"] == "oauth-access-1"
    assert config["refresh_token"] == "oauth-refresh-1"
    after_auth = next(
        item for item in connectors.list_instances(conn, tenant_id="default")
        if item["instanceId"] == instance_id
    )
    assert after_auth["executionReady"] is True
    assert after_auth["oauthStatus"] == "authorized"

    called = tool_catalog.call_tool(
        conn, tenant_id="default", instance_id=instance_id,
        server="openapi", tool_name="echoOauth",
        arguments={"q": "hello"}, secret_key=SECRET,
    )
    assert called["statusCode"] == 200
    assert called["json"]["query"] == {"q": "hello"}
    assert ApiHandler.requests[-1]["headers"]["authorization"] == (
        "Bearer oauth-access-1"
    )

    refreshed = connectors.oauth_refresh(
        conn, tenant_id="default", instance_id=instance_id,
        secret_key=SECRET, actor_id="u_cap",
    )
    assert refreshed["refreshed"] is True
    refresh_req = [
        item for item in ApiHandler.requests
        if item["path"] == "/oauth/token"
        and "grant_type=refresh_token" in str(item["body"])
    ][-1]
    refresh_form = dict(urllib.parse.parse_qsl(str(refresh_req["body"])))
    assert refresh_form["refresh_token"] == "oauth-refresh-1"
    refreshed_call = tool_catalog.call_tool(
        conn, tenant_id="default", instance_id=instance_id,
        server="openapi", tool_name="echoOauth",
        arguments={"q": "again"}, secret_key=SECRET,
    )
    assert refreshed_call["statusCode"] == 200
    assert ApiHandler.requests[-1]["headers"]["authorization"] == (
        "Bearer oauth-access-refreshed"
    )

    reimported = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=external,
        auth=auth,
        name="OAuth API",
        allow_private_network=True,
        secret_key=SECRET,
    )
    assert reimported["instanceId"] == instance_id
    reimported_instance = conn.execute(
        "SELECT * FROM connector_instances WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()
    assert reimported_instance is not None
    assert reimported_instance["auth_authorized_at"] is not None
    assert tokens.load_config(
        reimported_instance, SECRET, conn=conn,
    )["access_token"] == "oauth-access-refreshed"

    revoked = connectors.oauth_revoke(
        conn, tenant_id="default", instance_id=instance_id,
        secret_key=SECRET, actor_id="u_cap",
    )
    assert revoked["revoked"] is True
    assert revoked["remoteRevoked"] is True
    revoke_req = next(
        item for item in ApiHandler.requests
        if item["path"] == "/oauth/revoke"
    )
    revoke_form = dict(urllib.parse.parse_qsl(str(revoke_req["body"])))
    assert revoke_form["token"] == "oauth-access-refreshed"
    revoked_instance = conn.execute(
        "SELECT * FROM connector_instances WHERE instance_id = ?",
        (instance_id,),
    ).fetchone()
    assert revoked_instance is not None
    assert revoked_instance["auth_authorized_at"] is None
    assert "access_token" not in tokens.load_config(
        revoked_instance, SECRET, conn=conn,
    )
    with pytest.raises(AppError) as after_revoke:
        tool_catalog.call_tool(
            conn, tenant_id="default", instance_id=instance_id,
            server="openapi", tool_name="echoOauth",
            arguments={"q": "x"}, secret_key=SECRET,
        )
    assert after_revoke.value.code == "TOOL_DISABLED"
    assert after_revoke.value.details["tool"] == "echoOauth"


def test_oauth2_json_token_request_and_spec_scheme_warning(
    conn: sqlite3.Connection, api_server: str,
) -> None:
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "JSON OAuth API", "version": "1.0.0"},
        "servers": [{"url": f"{api_server}/api"}],
        "components": {
            "securitySchemes": {
                "oauth": {
                    "type": "oauth2",
                    "flows": {
                        "authorizationCode": {
                            "authorizationUrl": f"{api_server}/oauth/authorize",
                            "tokenUrl": f"{api_server}/oauth/token-json",
                            "scopes": {"read": "Read data"},
                        },
                    },
                },
            },
        },
        "paths": {
            "/echo": {
                "get": {
                    "operationId": "echoJsonOauth",
                    "responses": {"200": {"description": "ok"}},
                },
            },
        },
    }
    warned = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=spec, auth={"type": "bearer", "token": "static"},
        name="Static API", secret_key=SECRET,
    )
    assert any("OAuth2" in warning for warning in warned["warnings"])

    imported = connectors.import_openapi(
        conn, tenant_id="default", owner_id="u_cap",
        spec=spec,
        auth={
            "type": "oauth2", "clientId": "json-cid",
            "clientSecret": "json-csec", "tokenRequestFormat": "json",
        },
        name="JSON OAuth API",
        allow_private_network=True,
        secret_key=SECRET,
    )
    instance_id = str(imported["instanceId"])
    started = connectors.oauth_start(
        conn, tenant_id="default", kind="openapi", secret_key=SECRET,
        instance_id=instance_id, redirect_uri="https://example.test/cb",
        owner_id="u_cap",
    )
    authorized = connectors.oauth_callback(
        conn, tenant_id="default", state_id=str(started["stateId"]),
        code="json-code", secret_key=SECRET, actor_id="u_cap",
    )
    assert authorized["ok"] is True, authorized
    token_req = next(
        item for item in ApiHandler.requests
        if item["path"] == "/oauth/token-json"
    )
    assert token_req["headers"]["content-type"] == "application/json"
    token_body = token_req["body"]
    assert isinstance(token_body, dict)
    assert token_body["grant_type"] == "authorization_code"
    assert token_body["code"] == "json-code"
    assert token_body["client_id"] == "json-cid"
    assert token_body["client_secret"] == "json-csec"
    assert token_body["code_verifier"]
    called = tool_catalog.call_tool(
        conn, tenant_id="default", instance_id=instance_id,
        server="openapi", tool_name="echoJsonOauth",
        arguments={}, secret_key=SECRET,
    )
    assert called["statusCode"] == 200
    assert ApiHandler.requests[-1]["headers"]["authorization"] == (
        "Bearer oauth-json-access"
    )


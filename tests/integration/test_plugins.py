"""Plugin marketplace, runtime installs, enable/disable, reload and ZIP packages."""

from __future__ import annotations

import base64
import io
import json
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.plugins import integrity, runtime
from polyopus.domains.plugins import service as plugins
from polyopus.domains.plugins import trust as plugin_trust
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, str]]:
    db = tmp_path / "plugins.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="plugin-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, settings.secret_key


def _db_conn(client: TestClient):
    settings = client.app.state.settings
    return m.connect(settings.resolved_db_path())


def test_market_lists_and_installs_real_plugin(env: tuple[TestClient, str]) -> None:
    client, _secret = env
    market = client.get("/api/v1/plugins/market")
    assert market.status_code == 200, market.text
    body = market.json()
    assert len(body["items"]) >= 20
    assert "生活" in body["categories"] and "工具" in body["categories"]
    unit = next(item for item in body["items"] if item["id"] == "unit-convert")
    assert unit["installed"] is False and unit["toolCount"] == 1

    installed = client.post("/api/v1/plugins/market/unit-convert/install")
    assert installed.status_code == 200, installed.text
    view = installed.json()
    assert view["pluginId"] == "unit-convert"
    assert view["status"] == "ready"
    assert view["runtimeReady"] is True
    assert view["source"] == "market"
    assert view["tools"] == ["plugin.unit-convert.convert"]
    assert view["runtimeTransport"] == "stdio"
    assert view["toolDetails"][0]["name"] == "convert"
    assert view["toolDetails"][0]["description"]
    package = Path(view["packagePath"])
    assert package.is_dir() and (package / "manifest.json").is_file()

    market_after = client.get("/api/v1/plugins/market").json()["items"]
    unit_after = next(item for item in market_after if item["id"] == "unit-convert")
    assert unit_after["installed"] is True
    assert unit_after["installedStatus"] == "ready"

    duplicate = client.post("/api/v1/plugins/market/unit-convert/install")
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "PLUGIN_ALREADY_EXISTS"

    overwritten = client.post(
        "/api/v1/plugins/market/unit-convert/install?overwrite=true"
    )
    assert overwritten.status_code == 200, overwritten.text

    tools = {
        row["toolKey"]: row
        for row in client.get("/api/v1/tools").json()["items"]
    }
    assert tools["plugin.unit-convert.convert"]["enabledGlobal"] is True
    assert tools["plugin.unit-convert.convert"]["source"] == "plugin"

    conn = _db_conn(client)
    try:
        result = runtime.call_tool(
            conn, tenant_id="default", plugin_id="unit-convert",
            tool_name="convert",
            arguments={"value": 2, "from": "km", "to": "m"},
        )
    finally:
        conn.close()
    assert "2000 m" in result["content"][0]["text"]

    disabled = client.patch("/api/v1/plugins/unit-convert", json={"enabled": False})
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled"
    tools = {
        row["toolKey"]: row
        for row in client.get("/api/v1/tools").json()["items"]
    }
    assert tools["plugin.unit-convert.convert"]["enabledGlobal"] is False

    enabled = client.patch("/api/v1/plugins/unit-convert", json={"enabled": True})
    assert enabled.json()["status"] == "ready"

    reloaded = client.post("/api/v1/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    assert any(
        item["pluginId"] == "unit-convert" and item["status"] == "ready"
        for item in reloaded.json()["items"]
    )

    removed = client.delete("/api/v1/plugins/unit-convert")
    assert removed.status_code == 200, removed.text
    assert not package.exists()
    assert client.get("/api/v1/plugins").json()["items"] == []


def test_examples_install_real_starters(env: tuple[TestClient, str]) -> None:
    client, _secret = env
    installed = client.post("/api/v1/plugins/examples/install")
    assert installed.status_code == 200, installed.text
    items = installed.json()["items"]
    assert len(items) == 3
    assert {item["pluginId"] for item in items} >= {
        "wiki-summary", "what-to-eat", "weather",
    }
    assert all(item["runtimeReady"] for item in items)
    assert len(client.get("/api/v1/plugins").json()["items"]) == 3


def test_invalid_signature_and_api_version_rejected(
    env: tuple[TestClient, str]
) -> None:
    client, secret = env
    manifest = {
        "id": "example.bad", "name": "Bad", "version": "1.0.0",
        "apiVersion": "1.0", "permissions": [], "tools": [],
    }
    unsigned = client.post("/api/v1/plugins/example.bad/install", json={
        "manifest": manifest, "signer": "local",
    })
    assert unsigned.status_code == 403
    assert unsigned.json()["error"]["code"] == "PLUGIN_SIGNATURE_INVALID"
    assert unsigned.json()["error"]["details"]["reason"] == "unsigned"

    bad = client.post("/api/v1/plugins/example.bad/install", json={
        "manifest": manifest, "signature": "deadbeef", "signer": "local",
    })
    assert bad.status_code == 403
    assert bad.json()["error"]["code"] == "PLUGIN_SIGNATURE_INVALID"
    assert bad.json()["error"]["details"]["reason"] == "malformed_signature"

    future = dict(manifest, apiVersion="3.0")
    future_sig = plugins.sign_manifest(future, secret)
    rejected = client.post("/api/v1/plugins/example.bad/install", json={
        "manifest": future, "signature": future_sig, "signer": "local",
    })
    assert rejected.status_code == 400
    assert rejected.json()["error"]["code"] == "VALIDATION_FAILED"
    assert rejected.json()["error"]["details"]["reason"] == "api_version_incompatible"

    # v2 without a runtime is an invalid archive, not an unknown version.
    missing_runtime = dict(manifest, apiVersion="2.0")
    missing_sig = plugins.sign_manifest(missing_runtime, secret)
    invalid = client.post("/api/v1/plugins/example.bad/install", json={
        "manifest": missing_runtime, "signature": missing_sig, "signer": "local",
    })
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "PLUGIN_INVALID_ARCHIVE"

    unknown_signer = dict(manifest)
    sig = plugins.sign_manifest(unknown_signer, secret, signer="remote")
    untrusted = client.post("/api/v1/plugins/example.bad/install", json={
        "manifest": unknown_signer, "signature": sig, "signer": "remote",
    })
    assert untrusted.status_code == 403


def test_external_ed25519_public_key_trust_and_tamper_rejection(
    env: tuple[TestClient, str],
) -> None:
    client, _secret = env
    private_key, public_key = plugin_trust.generate_signing_keypair()
    client.app.state.settings.plugin_trusted_keys = json.dumps({
        "acme": public_key,
    })
    manifest = {
        "id": "acme.tool", "name": "Acme Tool", "version": "1.0.0",
        "apiVersion": "1.0", "permissions": [], "tools": [],
    }
    signature = plugin_trust.sign_manifest(manifest, private_key, signer="acme")
    installed = client.post("/api/v1/plugins/acme.tool/install", json={
        "manifest": manifest, "signature": signature, "signer": "acme",
    })
    assert installed.status_code == 200, installed.text
    view = installed.json()
    assert view["signatureVerified"] is True
    assert view["trustState"] == "verified"
    assert view["signatureAlgorithm"] == "ed25519"
    assert view["signer"] == "acme"

    tampered = dict(manifest, name="Tampered Tool")
    rejected = client.post("/api/v1/plugins/acme.tool/install", json={
        "manifest": tampered, "signature": signature, "signer": "acme",
        "overwrite": True,
    })
    assert rejected.status_code == 403
    assert rejected.json()["error"]["code"] == "PLUGIN_SIGNATURE_INVALID"
    assert rejected.json()["error"]["details"]["reason"] == "bad_signature"


_ZIP_SERVER = '''import json
import sys
from typing import Any

def emit(request_id: Any, result: dict) -> None:
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": request_id, "result": result,
    }) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if not isinstance(msg, dict):
        continue
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        emit(rid, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "zip-test", "version": "1.0.0"},
        })
    elif method == "tools/list":
        emit(rid, {"tools": [{
            "name": "echo",
            "description": "echo text",
            "inputSchema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            },
        }]})
    elif method == "tools/call":
        params = msg.get("params") or {}
        args = params.get("arguments") or {}
        emit(rid, {"content": [{
            "type": "text", "text": str(args.get("text") or ""),
        }]})
    elif rid is not None:
        sys.stdout.write(json.dumps({
            "jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": "method not found"},
        }) + "\\n")
        sys.stdout.flush()
'''


def test_install_zip_package_with_runtime(env: tuple[TestClient, str]) -> None:
    client, secret = env
    manifest = {
        "id": "zip-test",
        "name": "ZIP 测试插件",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "description": "ZIP 安装测试",
        "category": "工具",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["server.py"],
            "cwd": ".",
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }
    manifest["contentSha256"] = integrity.digest_files({
        "server.py": _ZIP_SERVER.encode("utf-8"),
        "readme.txt": b"hello",
    })
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("package/manifest.json", json.dumps(manifest))
        archive.writestr("package/server.py", _ZIP_SERVER)
        archive.writestr("package/readme.txt", "hello")
    payload = base64.b64encode(buffer.getvalue()).decode("ascii")

    unsigned = client.post("/api/v1/plugins/install-zip", json={
        "filename": "zip-test.zip",
        "contentBase64": payload,
    })
    assert unsigned.status_code == 403, unsigned.text
    assert unsigned.json()["error"]["code"] == "PLUGIN_SIGNATURE_INVALID"
    assert unsigned.json()["error"]["details"]["reason"] == "unsigned"

    installed = client.post("/api/v1/plugins/install-zip", json={
        "filename": "zip-test.zip",
        "contentBase64": payload,
        "signature": plugins.sign_manifest(manifest, secret),
        "signer": "local",
    })
    assert installed.status_code == 200, installed.text
    view = installed.json()
    assert view["pluginId"] == "zip-test"
    assert view["source"] == "zip"
    assert view["status"] == "ready"
    assert view["signatureVerified"] is True
    assert view["trustState"] == "verified"
    assert view["signatureAlgorithm"] == "ed25519"
    assert view["tools"] == ["plugin.zip-test.echo"]
    package = Path(view["packagePath"])
    assert (package / "server.py").is_file()
    assert (package / "readme.txt").read_text(encoding="utf-8") == "hello"

    conn = _db_conn(client)
    try:
        result = runtime.call_tool(
            conn, tenant_id="default", plugin_id="zip-test",
            tool_name="echo", arguments={"text": "zip-ok"},
        )
    finally:
        conn.close()
    assert result["content"][0]["text"] == "zip-ok"

    bad = client.post("/api/v1/plugins/install-zip", json={
        "filename": "bad.zip",
        "contentBase64": base64.b64encode(b"not a zip").decode("ascii"),
    })
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "PLUGIN_INVALID_ARCHIVE"

    removed = client.delete("/api/v1/plugins/zip-test")
    assert removed.status_code == 200, removed.text
    assert not package.exists()


def test_plugin_permissions_are_whitelisted_and_runtime_scoped(
    env: tuple[TestClient, str],
) -> None:
    client, secret = env
    base = {
        "id": "permission.test",
        "name": "权限测试",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "tools": [],
    }
    cases = [
        (
            dict(base, permissions=["tools:call", "files:write"],
                 runtime={"transport": "stdio", "command": sys.executable}),
            "unsupported_permission",
        ),
        (
            dict(base, permissions=["tools:call"],
                 runtime={"transport": "http", "url": "https://example.com/mcp"}),
            "network_permission_required",
        ),
        (
            dict(base, permissions=["network"],
                 runtime={"transport": "http", "url": "https://example.com/mcp"}),
            "tool_call_permission_required",
        ),
    ]
    for manifest, reason in cases:
        response = client.post(
            "/api/v1/plugins/permission.test/install",
            json={
                "manifest": manifest,
                "signature": plugins.sign_manifest(manifest, secret),
                "signer": "local",
            },
        )
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "PLUGIN_INVALID_ARCHIVE"
        assert response.json()["error"]["details"]["reason"] == reason


def test_zip_rejects_runtime_cwd_outside_package(
    env: tuple[TestClient, str],
) -> None:
    client, secret = env
    manifest = {
        "id": "unsafe-cwd",
        "name": "Unsafe CWD",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["server.py"],
            "cwd": "/tmp",
        },
        "tools": ["echo"],
    }
    manifest["contentSha256"] = integrity.digest_files({
        "server.py": _ZIP_SERVER.encode("utf-8"),
    })
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("server.py", _ZIP_SERVER)
    response = client.post("/api/v1/plugins/install-zip", json={
        "filename": "unsafe-cwd.zip",
        "contentBase64": base64.b64encode(buffer.getvalue()).decode("ascii"),
        "signature": plugins.sign_manifest(manifest, secret),
        "signer": "local",
    })
    assert response.status_code == 400, response.text
    assert response.json()["error"]["details"]["reason"] == "unsafe_runtime_cwd"
    assert client.get("/api/v1/plugins").json()["items"] == []


def test_reload_reverifies_signature_and_fails_closed(
    env: tuple[TestClient, str],
) -> None:
    client, _secret = env
    installed = client.post("/api/v1/plugins/market/unit-convert/install")
    assert installed.status_code == 200, installed.text
    assert installed.json()["signatureVerified"] is True

    conn = _db_conn(client)
    try:
        conn.execute(
            "UPDATE plugins SET manifest_json = json_set("
            "manifest_json, '$.description', 'tampered')"
            " WHERE plugin_id = 'unit-convert'"
        )
        conn.commit()
    finally:
        conn.close()
    reloaded = client.post("/api/v1/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    item = next(
        row for row in reloaded.json()["items"]
        if row["pluginId"] == "unit-convert"
    )
    assert item["status"] == "failed"
    assert item["lastError"].startswith("signature_invalid:")
    assert item["signatureVerified"] is False
    tools = {
        row["toolKey"]: row
        for row in client.get("/api/v1/tools").json()["items"]
    }
    assert tools["plugin.unit-convert.convert"]["enabledGlobal"] is False
    client.delete("/api/v1/plugins/unit-convert")


def test_plugin_ui_entry_and_sibling_assets_are_served_safely(
    env: tuple[TestClient, str],
) -> None:
    client, secret = env

    def package(ui_entry: str | None) -> tuple[str, dict[str, object]]:
        manifest = {
            "id": "ui-demo",
            "name": "UI Demo",
            "version": "1.0.0",
            "apiVersion": "2.0",
            "permissions": ["tools:call"],
            "runtime": {
                "transport": "stdio", "command": sys.executable,
                "args": ["server.py"], "cwd": ".", "timeoutSeconds": 15,
            },
            "tools": ["echo"],
        }
        if ui_entry is not None:
            manifest["ui"] = ui_entry
        manifest["contentSha256"] = integrity.digest_files({
            "server.py": _ZIP_SERVER.encode("utf-8"),
            "ui/index.html": b"<h1>plugin ui</h1>",
            "ui/card.js": b"export default () => 'card';",
            "secret.json": b'{"private": true}',
        })
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("package/manifest.json", json.dumps(manifest))
            archive.writestr("package/server.py", _ZIP_SERVER)
            archive.writestr("package/ui/index.html", "<h1>plugin ui</h1>")
            archive.writestr("package/ui/card.js", "export default () => 'card';")
            archive.writestr("package/secret.json", '{"private": true}')
        return base64.b64encode(buffer.getvalue()).decode("ascii"), manifest

    bad_payload, bad_manifest = package("ui/missing.js")
    bad = client.post("/api/v1/plugins/install-zip", json={
        "filename": "ui-demo.zip", "contentBase64": bad_payload,
        "signature": plugins.sign_manifest(bad_manifest, secret),
    })
    assert bad.status_code == 400, bad.text
    assert bad.json()["error"]["details"]["reason"] == "ui_entry_missing"

    payload, manifest = package("ui/index.html")
    installed = client.post("/api/v1/plugins/install-zip", json={
        "filename": "ui-demo.zip", "contentBase64": payload,
        "signature": plugins.sign_manifest(manifest, secret),
    })
    assert installed.status_code == 200, installed.text

    entry = client.get("/api/v1/plugins/ui-demo/ui")
    assert entry.status_code == 200, entry.text
    assert entry.headers["content-type"].startswith("text/html")
    assert "<h1>plugin ui</h1>" in entry.text
    assert entry.headers["x-content-type-options"] == "nosniff"

    sibling = client.get("/api/v1/plugins/ui-demo/ui/card.js")
    assert sibling.status_code == 200, sibling.text
    assert sibling.headers["content-type"].startswith("application/javascript")
    assert "export default" in sibling.text

    # Path traversal and non-allowlisted files never leave the package UI.
    traversal = client.get("/api/v1/plugins/ui-demo/ui/..%2Fsecret.json")
    assert traversal.status_code in (400, 404)
    unsupported = client.get("/api/v1/plugins/ui-demo/ui/secret.json")
    assert unsupported.status_code == 404

    client.cookies.clear()
    assert client.get("/api/v1/plugins/ui-demo/ui").status_code == 401


def test_zip_content_digest_binds_package_files(
    env: tuple[TestClient, str],
) -> None:
    client, secret = env
    manifest = {
        "id": "zip-digest",
        "name": "内容摘要插件",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["server.py"],
            "cwd": ".",
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }

    def payload() -> str:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("package/manifest.json", json.dumps(manifest))
            archive.writestr("package/server.py", _ZIP_SERVER)
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    missing = client.post("/api/v1/plugins/install-zip", json={
        "filename": "no-digest.zip",
        "contentBase64": payload(),
        "signature": plugins.sign_manifest(manifest, secret),
    })
    assert missing.status_code == 403, missing.text
    assert (
        missing.json()["error"]["details"]["reason"]
        == "content_digest_required"
    )
    assert client.get("/api/v1/plugins").json()["items"] == []

    manifest["contentSha256"] = integrity.digest_files({
        "server.py": _ZIP_SERVER.encode("utf-8"),
    })
    installed = client.post("/api/v1/plugins/install-zip", json={
        "filename": "digest.zip",
        "contentBase64": payload(),
        "signature": plugins.sign_manifest(manifest, secret),
    })
    assert installed.status_code == 200, installed.text
    package = Path(installed.json()["packagePath"])
    conn = _db_conn(client)
    try:
        good = runtime.call_tool(
            conn, tenant_id="default", plugin_id="zip-digest",
            tool_name="echo", arguments={"text": "ok"},
        )
        assert good["content"][0]["text"] == "ok"
        (package / "manifest.json").write_text(
            json.dumps({**manifest, "description": "tampered"}),
            encoding="utf-8",
        )
        with pytest.raises(AppError) as manifest_changed:
            runtime.call_tool(
                conn, tenant_id="default", plugin_id="zip-digest",
                tool_name="echo", arguments={"text": "ok"},
            )
        assert manifest_changed.value.code == "PLUGIN_SIGNATURE_INVALID"
        assert (
            manifest_changed.value.details["reason"]
            == "package_manifest_mismatch"
        )
        (package / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8",
        )
        (package / "server.py").write_text(
            _ZIP_SERVER + "\n# tampered\n", encoding="utf-8",
        )
        with pytest.raises(AppError) as content_changed:
            runtime.call_tool(
                conn, tenant_id="default", plugin_id="zip-digest",
                tool_name="echo", arguments={"text": "ok"},
            )
        assert content_changed.value.code == "PLUGIN_SIGNATURE_INVALID"
        assert (
            content_changed.value.details["reason"]
            == "content_digest_mismatch"
        )
    finally:
        conn.close()
    reloaded = client.post("/api/v1/plugins/reload")
    assert reloaded.status_code == 200, reloaded.text
    item = next(
        row for row in reloaded.json()["items"]
        if row["pluginId"] == "zip-digest"
    )
    assert item["status"] == "failed"
    assert item["lastError"] == "content_digest_mismatch"
    tools = {
        row["toolKey"]: row
        for row in client.get("/api/v1/tools").json()["items"]
    }
    assert tools["plugin.zip-digest.echo"]["enabledGlobal"] is False
    client.delete("/api/v1/plugins/zip-digest")

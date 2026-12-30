"""Plugin packages/UI assets mirror to S3 and materialize on another instance."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.plugins import integrity, runtime
from polyopus.domains.plugins import service as plugins
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.security import secretbox

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "plugin-storage-pw"


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        contents = [
            {"Key": key, "Size": len(value), "ETag": f'"{self._etag(key)}"'}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        return [{"Contents": contents}]

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[Key] = data
        return {"ETag": f'"{self._etag(Key)}"'}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop(Key, None)
        return {}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing("404")
        return {"ContentLength": len(self.objects[Key])}


class FakeMissing(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, FakeS3]]:
    db = tmp_path / "plugins-s3.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    settings = Settings(
        db_path=db, data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="plugin-storage-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_plugin_s3', 'default', 'Plugin S3', 's3', ?, ?, 'active', 1,"
        " ?, ?)",
        (
            json.dumps({
                "endpoint": "https://s3.example.com",
                "bucket": "bucket",
                "prefix": "polyopus",
                "accessKeyId": "AKIA",
                "forcePathStyle": True,
            }),
            secret_enc, now, now,
        ),
    )
    conn.commit()
    conn.close()
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        with TestClient(create_app(settings)) as client:
            login = client.post("/api/v1/auth/login", json={
                "username": "admin", "password": PASSWORD,
            })
            assert login.status_code == 200, login.text
            yield client, settings, fake


_MCP_SERVER = '''import json
import sys

def emit(request_id, result):
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": request_id, "result": result,
    }) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        emit(rid, {"protocolVersion": "2024-11-05",
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "shared-ui", "version": "1.0.0"}})
    elif method == "tools/list":
        emit(rid, {"tools": [{"name": "echo", "description": "echo",
                              "inputSchema": {"type": "object"}}]})
    elif method == "tools/call":
        emit(rid, {"content": [{"type": "text", "text": "ok"}]})
    elif rid is not None:
        emit(rid, {})
'''


def _zip_payload(manifest: dict[str, Any]) -> str:
    manifest["contentSha256"] = integrity.digest_files({
        "server.py": _MCP_SERVER.encode("utf-8"),
        "ui/index.html": b"<h1>shared plugin ui</h1>",
        "ui/card.js": b"export default () => 'shared';",
    })
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("package/manifest.json", json.dumps(manifest))
        archive.writestr("package/server.py", _MCP_SERVER)
        archive.writestr("package/ui/index.html", "<h1>shared plugin ui</h1>")
        archive.writestr("package/ui/card.js", "export default () => 'shared';")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def test_plugin_ui_assets_mirror_to_s3_and_materialize(
    env: tuple[TestClient, Settings, FakeS3],
) -> None:
    client, settings, fake = env
    manifest = {
        "id": "shared-ui", "name": "Shared UI", "version": "1.0.0",
        "apiVersion": "2.0", "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio", "command": sys.executable,
            "args": ["server.py"], "cwd": ".", "timeoutSeconds": 15,
        },
        "tools": ["echo"], "ui": "ui/index.html",
    }
    installed = client.post("/api/v1/plugins/install-zip", json={
        "filename": "shared-ui.zip",
        "contentBase64": _zip_payload(manifest),
        "signature": plugins.sign_manifest(manifest, settings.secret_key),
    })
    assert installed.status_code == 200, installed.text
    view = installed.json()
    assert "polyopus/plugins/shared-ui/ui/index.html" in fake.objects
    assert "polyopus/plugins/shared-ui/manifest.json" in fake.objects
    local_package = Path(view["packagePath"])
    assert local_package.is_dir()

    # Simulate a second instance with an empty local plugin cache.
    shutil.rmtree(local_package)
    assert not local_package.exists()

    entry = client.get("/api/v1/plugins/shared-ui/ui")
    assert entry.status_code == 200, entry.text
    assert "<h1>shared plugin ui</h1>" in entry.text
    assert (local_package / "ui" / "index.html").is_file()

    sibling = client.get("/api/v1/plugins/shared-ui/ui/card.js")
    assert sibling.status_code == 200, sibling.text
    assert "shared" in sibling.text

    # Simulate executing a tool on another instance with an empty local cache.
    shutil.rmtree(local_package)
    settings_b = Settings(
        db_path=settings.db_path,
        data_dir=Path(settings.data_dir).parent / "data-b",
        workspace_dir=Path(settings.workspace_dir).parent / "workspace-b",
        secret_key=settings.secret_key,
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        embedded_worker=False,
    )
    conn_b = m.connect(settings_b.db_path)
    try:
        with patch(
            "polyopus.config.load_settings", return_value=settings_b,
        ):
            result = runtime.call_tool(
                conn_b, tenant_id="default", plugin_id="shared-ui",
                tool_name="echo", arguments={"text": "from-b"},
            )
    finally:
        conn_b.close()
    assert "ok" in str(result)
    assert (
        Path(settings_b.data_dir) / "plugins" / "shared-ui" / "server.py"
    ).is_file()

    removed = client.delete("/api/v1/plugins/shared-ui")
    assert removed.status_code == 200, removed.text
    assert not any(
        key.startswith("polyopus/plugins/shared-ui/") for key in fake.objects
    )

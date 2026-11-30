"""Workspace API tenant boundary for the expert system dir (phase 2)."""

from __future__ import annotations

import base64
from collections.abc import Iterator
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
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "app.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="test-pass")
    conn.close()
    settings = Settings(
        db_path=db,
        workspace_dir=tmp_path / "workspace",
        secret_key="test-secret",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
    )
    settings.workspace_dir.mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def login(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "test-pass"}
    )
    assert response.status_code == 200, response.text


def _system_paths(items: list[dict[str, object]]) -> list[str]:
    paths: list[str] = []

    def walk(rows: list[dict[str, object]]) -> None:
        for row in rows:
            paths.append(str(row["path"]))
            walk(row.get("children") or [])  # type: ignore[arg-type]

    walk(items)
    return paths


def test_expert_workspace_is_tenant_scoped(client: TestClient, tmp_path: Path) -> None:
    login(client)
    agent = client.post("/api/v1/agents", json={"name": "工作区可见性"}).json()
    agent_id = agent["agentId"]
    assert client.put(
        f"/api/v1/agents/{agent_id}/files/AGENTS.md",
        json={"content": "运维指南"},
    ).status_code == 200

    other = tmp_path / "workspace" / ".polyopus" / "tenants" / "other"
    other_agent = other / "agents" / "ag_other" / "draft"
    other_agent.mkdir(parents=True)
    (other_agent / "SECRET.md").write_text("other tenant", encoding="utf-8")

    tree = client.get("/api/v1/workspace/tree")
    assert tree.status_code == 200
    root_names = {str(item["name"]) for item in tree.json()["items"]}
    assert {"outputs", "uploads"} <= root_names
    paths = _system_paths(tree.json()["items"])
    draft = f".polyopus/tenants/default/agents/{agent_id}/draft"
    assert f"{draft}/AGENTS.md" in paths
    assert not any("other" in path or "SECRET.md" in path for path in paths)

    preview = client.get(
        "/api/v1/workspace/file",
        params={"path": f"{draft}/AGENTS.md"},
    )
    assert preview.status_code == 200
    assert preview.json()["content"] == "运维指南"

    forbidden = client.get(
        "/api/v1/workspace/file",
        params={"path": ".polyopus/tenants/other/agents/ag_other/draft/SECRET.md"},
    )
    assert forbidden.status_code == 403
    assert client.get(
        "/api/v1/workspace/tree", params={"path": ".polyopus"},
    ).status_code == 403
    traversal = client.get(
        "/api/v1/workspace/file",
        params={
            "path": ".polyopus/tenants/default/../../../other"
            "/agents/ag_other/draft/SECRET.md",
        },
    )
    assert traversal.status_code == 403


def test_uploads_are_user_scoped_and_downloadable(
    client: TestClient, tmp_path: Path,
) -> None:
    login(client)
    encoded = base64.b64encode("你好，附件".encode()).decode()
    uploaded = client.post(
        "/api/v1/workspace/uploads",
        json={"name": "笔记.txt", "contentBase64": encoded, "contentType": "text/plain"},
    )
    assert uploaded.status_code == 201, uploaded.text
    meta = uploaded.json()
    assert meta["name"] == "笔记.txt"
    assert meta["size"] == len("你好，附件".encode())
    path = str(meta["path"])
    assert path.startswith("uploads/default/")

    preview = client.get("/api/v1/workspace/file", params={"path": path})
    assert preview.status_code == 200
    assert preview.json()["content"] == "你好，附件"

    download = client.get("/api/v1/workspace/download", params={"path": path})
    assert download.status_code == 200
    assert download.content == "你好，附件".encode()

    tree = client.get("/api/v1/workspace/tree").json()["items"]
    uploads = next(item for item in tree if item["name"] == "uploads")
    assert uploads["children"][0]["name"] == "我"
    assert any(
        child["path"] == path for child in uploads["children"][0]["children"]
    )

    parts = path.split("/")
    parts[2] = "someone-else"
    foreign = client.get(
        "/api/v1/workspace/file", params={"path": "/".join(parts)},
    )
    assert foreign.status_code == 403
    foreign_download = client.get(
        "/api/v1/workspace/download", params={"path": "/".join(parts)},
    )
    assert foreign_download.status_code == 403

    removed = client.delete("/api/v1/workspace/uploads", params={"path": path})
    assert removed.status_code == 200
    assert client.get(
        "/api/v1/workspace/file", params={"path": path},
    ).status_code == 404
    foreign_delete = client.delete(
        "/api/v1/workspace/uploads", params={"path": "/".join(parts)},
    )
    assert foreign_delete.status_code == 403

    binary = client.post(
        "/api/v1/workspace/uploads",
        json={
            "name": "blob.bin",
            "contentBase64": base64.b64encode(b"\x00\x01\x02").decode(),
        },
    )
    binary_path = binary.json()["path"]
    assert client.get(
        "/api/v1/workspace/download", params={"path": binary_path},
    ).status_code == 200

"""Scoped workspace API: user/agent sandboxes, uploads and tidy-root."""

from __future__ import annotations

import base64
import sqlite3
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
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def login(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "test-pass"}
    )
    assert response.status_code == 200, response.text


def test_scoped_tree_upload_preview_download_and_delete(client: TestClient) -> None:
    login(client)
    encoded = base64.b64encode("你好，附件".encode()).decode()
    uploaded = client.post(
        "/api/v1/workspace/uploads",
        json={
            "name": "笔记.txt", "contentBase64": encoded,
            "contentType": "text/plain", "scope": "user",
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    meta = uploaded.json()
    assert meta["name"] == "笔记.txt"
    assert meta["path"].startswith("uploads/")
    path = str(meta["path"])

    tree = client.get("/api/v1/workspace/tree", params={"scope": "user"})
    assert tree.status_code == 200
    root = Path(tree.json()["root"])
    names = {str(item["name"]) for item in tree.json()["items"]}
    assert {"outputs", "notes", "uploads"} <= names
    uploads = next(item for item in tree.json()["items"] if item["name"] == "uploads")
    assert any(child["path"] == path for child in uploads["children"])

    preview = client.get(
        "/api/v1/workspace/file", params={"scope": "user", "path": path},
    )
    assert preview.status_code == 200
    assert preview.json()["content"] == "你好，附件"
    download = client.get(
        "/api/v1/workspace/download", params={"scope": "user", "path": path},
    )
    assert download.status_code == 200
    assert download.content == "你好，附件".encode()
    inline = client.get(
        "/api/v1/workspace/download",
        params={"scope": "user", "path": path, "inline": 1},
    )
    assert inline.status_code == 200
    assert inline.headers["content-disposition"].startswith("inline")

    removed = client.delete(
        "/api/v1/workspace/uploads", params={"scope": "user", "path": path},
    )
    assert removed.status_code == 200
    assert client.get(
        "/api/v1/workspace/file", params={"scope": "user", "path": path},
    ).status_code == 404
    assert not (root / path).exists()


def test_multipart_upload_streams_file_to_workspace(client: TestClient) -> None:
    login(client)
    payload = b"large-stream-" * 200_000
    uploaded = client.post(
        "/api/v1/workspace/uploads/multipart",
        files={"file": ("stream.bin", payload, "application/octet-stream")},
        data={"scope": "user", "targetDir": ""},
    )
    assert uploaded.status_code == 201, uploaded.text
    meta = uploaded.json()
    assert meta["size"] == len(payload)
    assert meta["name"] == "stream.bin"
    download = client.get(
        "/api/v1/workspace/download",
        params={"scope": "user", "path": meta["path"]},
    )
    assert download.status_code == 200
    assert download.content == payload


def test_agent_scope_is_isolated_from_user_scope(client: TestClient) -> None:
    login(client)
    agent = client.post("/api/v1/agents", json={"name": "作用域专家"}).json()
    agent_id = agent["agentId"]
    scope = f"agent:{agent_id}"

    uploaded = client.post(
        "/api/v1/workspace/uploads",
        json={
            "name": "agent.txt",
            "contentBase64": base64.b64encode(b"agent").decode(),
            "scope": scope,
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    agent_path = str(uploaded.json()["path"])

    agent_tree = client.get("/api/v1/workspace/tree", params={"scope": scope})
    assert agent_tree.status_code == 200
    if agent_tree.is_success:
        pass
    assert "agents" in agent_tree.json()["root"] or agent_id in agent_tree.json()["root"]
    user_tree = client.get("/api/v1/workspace/tree", params={"scope": "user"}).json()
    assert "agent.txt" not in str(user_tree)
    assert client.get(
        "/api/v1/workspace/file",
        params={"scope": "user", "path": agent_path},
    ).status_code == 404


def test_scoped_file_can_be_saved_and_edited(client: TestClient) -> None:
    login(client)
    saved = client.put(
        "/api/v1/workspace/file",
        json={"scope": "user", "path": "notes/draft.md", "content": "# 草稿"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["path"] == "notes/draft.md"

    read = client.get(
        "/api/v1/workspace/file",
        params={"scope": "user", "path": "notes/draft.md"},
    )
    assert read.json()["content"] == "# 草稿"

    updated = client.put(
        "/api/v1/workspace/file",
        json={"scope": "user", "path": "notes/draft.md", "content": "# 已更新"},
    )
    assert updated.status_code == 200
    assert client.get(
        "/api/v1/workspace/file",
        params={"scope": "user", "path": "notes/draft.md"},
    ).json()["content"] == "# 已更新"

    escape = client.put(
        "/api/v1/workspace/file",
        json={"scope": "user", "path": "../escape.md", "content": "x"},
    )
    assert escape.status_code == 403


def test_tidy_root_moves_files_and_repoints_artifacts(
    client: TestClient, tmp_path: Path,
) -> None:
    login(client)
    tree = client.get("/api/v1/workspace/tree", params={"scope": "user"}).json()
    workspace = Path(tree["root"])
    (workspace / "a.md").write_text("a", encoding="utf-8")
    (workspace / "b.txt").write_text("b", encoding="utf-8")
    (workspace / ".hidden").write_text("h", encoding="utf-8")
    (workspace / "keepdir").mkdir()
    (workspace / "keepdir" / "x.txt").write_text("x", encoding="utf-8")
    (workspace / "outputs" / "a.md").write_text("old", encoding="utf-8")

    thread_id = client.post(
        "/api/v1/threads", json={"title": "tidy-owner"}
    ).json()["threadId"]
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, kind, ref, created_at)"
        " VALUES ('ar_tidy', 'default', ?, 'file', 'a.md', 1)",
        (thread_id,),
    )
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, kind, ref, created_at)"
        " VALUES ('ar_other', 'other_tenant', ?, 'file', 'a.md', 1)",
        (thread_id,),
    )
    conn.commit()
    conn.close()

    response = client.post("/api/v1/workspace/tidy-root", params={"scope": "user"})
    assert response.status_code == 200, response.text
    moved = {item["from"]: item["to"] for item in response.json()["moved"]}
    assert moved == {
        "a.md": "outputs/a-1.md",
        "b.txt": "outputs/b.txt",
    }
    assert (workspace / "outputs" / "a-1.md").read_text(encoding="utf-8") == "a"
    assert not (workspace / "a.md").exists()
    assert (workspace / ".hidden").exists()
    assert (workspace / "keepdir" / "x.txt").exists()

    conn = sqlite3.connect(tmp_path / "app.db")
    ref = conn.execute(
        "SELECT ref FROM artifacts WHERE artifact_id = 'ar_tidy'"
    ).fetchone()[0]
    other_ref = conn.execute(
        "SELECT ref FROM artifacts WHERE artifact_id = 'ar_other'"
    ).fetchone()[0]
    conn.close()
    assert ref == "outputs/a-1.md"
    assert other_ref == "a.md"  # cross-tenant artifact untouched


def test_workspace_folder_rename_delete_and_targeted_upload(
    client: TestClient,
) -> None:
    login(client)
    folder = client.post(
        "/api/v1/workspace/folder",
        json={"scope": "user", "path": "notes/项目"},
    )
    assert folder.status_code == 201, folder.text
    assert folder.json()["type"] == "dir"

    duplicated = client.post(
        "/api/v1/workspace/folder",
        json={"scope": "user", "path": "notes/项目"},
    )
    assert duplicated.status_code == 409

    uploaded = client.post(
        "/api/v1/workspace/uploads",
        json={
            "name": "草稿.txt",
            "contentBase64": base64.b64encode(b"draft").decode(),
            "scope": "user",
            "targetDir": "notes/项目",
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    original = str(uploaded.json()["path"])
    assert original.startswith("notes/项目/")

    renamed = client.post(
        "/api/v1/workspace/rename",
        json={
            "scope": "user",
            "fromPath": original,
            "toPath": "notes/项目/定稿.txt",
        },
    )
    assert renamed.status_code == 200, renamed.text
    target = str(renamed.json()["path"])
    assert target.endswith("/定稿.txt")
    assert client.get(
        "/api/v1/workspace/file", params={"scope": "user", "path": original},
    ).status_code == 404
    assert client.get(
        "/api/v1/workspace/file", params={"scope": "user", "path": target},
    ).json()["content"] == "draft"

    assert client.post(
        "/api/v1/workspace/rename",
        json={
            "scope": "user",
            "fromPath": "notes/项目",
            "toPath": "notes/项目/嵌套",
        },
    ).status_code == 400

    assert client.delete(
        "/api/v1/workspace/file", params={"scope": "user", "path": target},
    ).status_code == 200
    assert client.delete(
        "/api/v1/workspace/file", params={"scope": "user", "path": "notes/项目"},
    ).status_code == 200

    # Traversal and managed roots stay protected.
    assert client.post(
        "/api/v1/workspace/folder",
        json={"scope": "user", "path": "../escape"},
    ).status_code == 400
    assert client.delete(
        "/api/v1/workspace/file", params={"scope": "user", "path": "outputs"},
    ).status_code == 403
    assert client.post(
        "/api/v1/workspace/rename",
        json={"scope": "user", "fromPath": "uploads", "toPath": "renamed"},
    ).status_code == 403
    assert client.post(
        "/api/v1/workspace/uploads",
        json={
            "name": "x.txt",
            "contentBase64": base64.b64encode(b"x").decode(),
            "scope": "user",
            "targetDir": "missing",
        },
    ).status_code == 404


def test_workspace_docs_project_expert_profile_and_memory(
    client: TestClient,
) -> None:
    login(client)
    docs = client.get(
        "/api/v1/workspace/docs", params={"scope": "user"},
    )
    assert docs.status_code == 200, docs.text
    items = {item["name"]: item for item in docs.json()["items"]}
    assert set(items) == {"USER.md", "MEMORY.md", "BOOTSTRAP.md", "PROACTIVE.md"}
    assert "admin" in items["USER.md"]["content"]
    assert items["USER.md"]["editPath"] == "/settings?tab=account"
    assert items["BOOTSTRAP.md"]["source"] == "unavailable"
    assert items["BOOTSTRAP.md"]["editable"] is False

    memory = client.post(
        "/api/v1/memories",
        json={"kind": "preference", "text": "偏好先给结论"},
    )
    assert memory.status_code == 201, memory.text
    memory_doc = client.get(
        "/api/v1/workspace/docs", params={"scope": "user"},
    ).json()["items"]
    text = next(item["content"] for item in memory_doc if item["name"] == "MEMORY.md")
    assert "偏好先给结论" in text

    agent = client.post("/api/v1/agents", json={"name": "文档专家"}).json()
    agent_id = agent["agentId"]
    assert client.put(
        f"/api/v1/agents/{agent_id}/files/AGENTS.md",
        json={"content": "# AGENTS.md\n\n先查日志再改代码。"},
    ).status_code == 200
    scoped = client.get(
        "/api/v1/workspace/docs", params={"scope": f"agent:{agent_id}"},
    )
    assert scoped.status_code == 200, scoped.text
    agent_doc = next(
        item for item in scoped.json()["items"] if item["name"] == "AGENTS.md"
    )
    assert agent_doc["content"] == "# AGENTS.md\n\n先查日志再改代码。"
    assert agent_doc["source"] == "expert_config"
    assert agent_doc["editPath"] == f"/agents?agent={agent_id}"


def test_workspace_write_rejects_hidden_or_managed_root(client: TestClient) -> None:
    login(client)
    hidden = client.put(
        "/api/v1/workspace/file",
        json={"scope": "user", "path": ".secret.md", "content": "x"},
    )
    assert hidden.status_code in (400, 422)
    managed = client.put(
        "/api/v1/workspace/file",
        json={"scope": "user", "path": "outputs", "content": "x"},
    )
    assert managed.status_code == 403


def test_workspace_tree_paginates_ten_thousand_files(
    client: TestClient,
) -> None:
    login(client)
    initial = client.get("/api/v1/workspace/tree", params={"scope": "user"})
    assert initial.status_code == 200, initial.text
    root = Path(initial.json()["root"])
    bulk = root / "bulk"
    bulk.mkdir()
    for index in range(10_050):
        (bulk / f"f-{index:05d}.txt").write_text("x", encoding="utf-8")

    first = client.get("/api/v1/workspace/tree", params={
        "scope": "user", "path": "bulk", "depth": 1, "limit": 500,
        "offset": 0,
    })
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["total"] == 10_050
    assert len(page["items"]) == 500
    assert page["nextOffset"] == 500
    assert page["hasMore"] is True
    assert page["truncated"] is True
    assert page["items"][0]["path"] == "bulk/f-00000.txt"
    assert "children" not in page["items"][0]

    second = client.get("/api/v1/workspace/tree", params={
        "scope": "user", "path": "bulk", "depth": 1, "limit": 500,
        "offset": 500,
    }).json()
    assert second["items"][0]["path"] == "bulk/f-00500.txt"
    assert second["nextOffset"] == 1_000

    last = client.get("/api/v1/workspace/tree", params={
        "scope": "user", "path": "bulk", "depth": 1, "limit": 500,
        "offset": 10_000,
    }).json()
    assert len(last["items"]) == 50
    assert last["items"][-1]["path"] == "bulk/f-10049.txt"
    assert last["nextOffset"] is None
    assert last["hasMore"] is False
    assert last["truncated"] is False

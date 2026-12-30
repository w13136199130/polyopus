"""P1-11: one logical Document across attachment, workspace, KB and report."""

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
REPORT_SAMPLE = (
    "六横高速洪评报告\n"
    "本工程为跨河桥梁工程，桥梁名称梅山大桥，阻水比 6.2%。\n"
    "设计洪水位 3.5m，梁底标高 8.2m。\n"
)


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db = tmp_path / "p111.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p111")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p111",
        })
        assert login.status_code == 200, login.text
        yield client, db


def _upload(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/attachments",
        files={
            "file": (
                "洪评报告.md", REPORT_SAMPLE.encode("utf-8"), "text/markdown",
            ),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_same_file_is_one_document_in_all_views(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    uploaded = _upload(client)
    attachment_id = str(uploaded["id"])
    document_id = str(uploaded["documentId"])
    workspace_path = str(uploaded["workspacePath"])
    report_id = str(uploaded["reportId"])
    assert document_id.startswith("doc_")

    fetched = client.get(f"/api/v1/attachments/{attachment_id}?meta=1")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["documentId"] == document_id

    duplicate = _upload(client)
    assert duplicate.get("deduplicated") is True
    assert duplicate["documentId"] == document_id

    tree = client.get(
        "/api/v1/workspace/tree",
        params={"scope": "user", "path": "uploads"},
    )
    assert tree.status_code == 200, tree.text
    entry = next(
        item for item in tree.json()["items"]
        if item["path"] == workspace_path
    )
    assert entry["documentId"] == document_id

    created_kb = client.post(
        "/api/v1/knowledge-bases", json={"name": "统一文档库"},
    )
    assert created_kb.status_code == 201, created_kb.text
    kb_id = str(created_kb.json()["kbId"])
    ingested = client.post(
        f"/api/v1/knowledge-bases/{kb_id}/docs",
        json={
            "filename": "洪评报告.md",
            "contentBase64": base64.b64encode(
                REPORT_SAMPLE.encode("utf-8"),
            ).decode("ascii"),
        },
    )
    assert ingested.status_code == 201, ingested.text
    kb_doc = ingested.json()
    assert kb_doc["documentId"] == document_id
    listed = client.get(f"/api/v1/knowledge-bases/{kb_id}/docs")
    kb_item = next(
        item for item in listed.json()["items"]
        if item["docId"] == kb_doc["docId"]
    )
    assert kb_item["documentId"] == document_id

    reports = client.get("/api/v1/reports/documents")
    assert reports.status_code == 200, reports.text
    report = next(
        item for item in reports.json()["items"]
        if item["reportId"] == report_id
    )
    assert report["documentId"] == document_id

    with m.connect(db) as conn:
        kinds = {
            row[0] for row in conn.execute(
                "SELECT kind FROM document_refs WHERE tenant_id = 'default'"
                " AND document_id = ?",
                (document_id,),
            ).fetchall()
        }
        assert {"attachment", "artifact", "workspace", "knowledge", "report"} <= kinds

    # Deleting the KB and workspace views must not remove the shared Document
    # or break the attachment/report views.
    kb_delete = client.delete(f"/api/v1/knowledge-docs/{kb_doc['docId']}")
    assert kb_delete.status_code == 200, kb_delete.text
    ws_delete = client.delete(
        "/api/v1/workspace/file",
        params={"scope": "user", "path": workspace_path},
    )
    assert ws_delete.status_code == 200, ws_delete.text
    still = client.get(f"/api/v1/attachments/{attachment_id}?meta=1")
    assert still.status_code == 200, still.text
    assert still.json()["documentId"] == document_id
    content = client.get(f"/api/v1/attachments/{attachment_id}")
    assert content.status_code == 200, content.text
    assert content.content == REPORT_SAMPLE.encode("utf-8")
    report_after = client.get(f"/api/v1/reports/documents/{report_id}")
    assert report_after.status_code == 200, report_after.text
    assert report_after.json()["documentId"] == document_id
    with m.connect(db) as conn:
        kinds = {
            row[0] for row in conn.execute(
                "SELECT kind FROM document_refs WHERE tenant_id = 'default'"
                " AND document_id = ?",
                (document_id,),
            ).fetchall()
        }
        assert "workspace" not in kinds and "knowledge" not in kinds
        assert {"attachment", "artifact", "report"} <= kinds
        row = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE tenant_id = 'default'"
            " AND document_id = ?",
            (document_id,),
        ).fetchone()
        assert row is not None and int(row[0]) == 1


def test_document_acl_blocks_other_users_through_all_views(
    env: tuple[TestClient, Path],
) -> None:
    client, _db = env
    uploaded = _upload(client)
    document_id = str(uploaded["documentId"])
    attachment_id = str(uploaded["id"])
    report_id = str(uploaded["reportId"])

    created = client.post("/api/v1/users", json={
        "username": "bob",
        "password": "bob-pass-123",
        "roles": ["member"],
        "permissions": ["chat:read", "knowledge:read"],
    })
    assert created.status_code == 201, created.text

    admin_document = client.get(f"/api/v1/documents/{document_id}")
    assert admin_document.status_code == 200, admin_document.text
    kinds = {
        item["kind"] for item in admin_document.json()["refs"]
    }
    assert {"attachment", "report", "workspace"} <= kinds

    with TestClient(client.app) as bob:
        login = bob.post("/api/v1/auth/login", json={
            "username": "bob", "password": "bob-pass-123",
        })
        assert login.status_code == 200, login.text
        assert bob.get(f"/api/v1/documents/{document_id}").status_code == 404
        assert bob.get(
            f"/api/v1/attachments/{attachment_id}?meta=1",
        ).status_code == 404
        assert bob.get(
            f"/api/v1/attachments/{attachment_id}",
        ).status_code == 404
        assert bob.get(
            f"/api/v1/reports/documents/{report_id}",
        ).status_code == 404
        assert bob.get(
            f"/api/v1/reports/documents/{report_id}/source",
        ).status_code == 404


def test_backfill_links_legacy_attachment_and_report_rows(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    uploaded = _upload(client)
    attachment_id = str(uploaded["id"])
    report_id = str(uploaded["reportId"])
    from polyopus.domains.documents import service as document_service

    with m.connect(db) as conn:
        conn.execute("DELETE FROM document_refs")
        conn.execute("DELETE FROM documents")
        conn.commit()
        counts = document_service.backfill_existing(conn)
        assert counts["attachments"] == 1
        assert counts["reports"] == 1
        attachment_ref = conn.execute(
            "SELECT document_id FROM document_refs"
            " WHERE kind = 'attachment' AND view_id = ?",
            (attachment_id,),
        ).fetchone()
        report_ref = conn.execute(
            "SELECT document_id FROM document_refs"
            " WHERE kind = 'report' AND view_id = ?",
            (report_id,),
        ).fetchone()
        assert attachment_ref is not None and report_ref is not None
        assert str(attachment_ref[0]) == str(report_ref[0])
    fetched = client.get(f"/api/v1/attachments/{attachment_id}?meta=1")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["documentId"] == str(report_ref[0])

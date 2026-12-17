"""V1-06: audit export/filters, retention, anonymization, data jobs, purge."""

from __future__ import annotations

import csv
import io
import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.audit import service as audit
from polyopus.domains.data_jobs import service as data_jobs
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient, Path]]:
    db = tmp_path / "audit.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client, tmp_path / "data"


def _admin_id(client: TestClient) -> str:
    return str(client.get("/api/v1/auth/me").json()["user"]["userId"])


def test_audit_filter_and_csv_jsonl_agree(
    env: tuple[Path, TestClient, Path]
) -> None:
    db, client, _data = env
    conn = m.connect(db)
    try:
        audit.record(conn, actor_id="u_a", action="chat.write", result="ok",
                     detail={"n": 1})
        audit.record(conn, actor_id="u_b", action="chat.write", result="ok",
                     detail={"n": 2})
        audit.record(conn, actor_id="u_a", action="tool.deny", result="denied",
                     detail={"n": 3})
        conn.commit()
    finally:
        conn.close()

    listed = client.get("/api/v1/admin/audit", params={"actorId": "u_a"})
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == 2
    expected = {row["auditId"] for row in items}

    csv_response = client.get(
        "/api/v1/admin/audit/export", params={"actorId": "u_a", "format": "csv"}
    )
    assert csv_response.status_code == 200, csv_response.text
    rows = list(csv.DictReader(io.StringIO(csv_response.text)))
    assert {row["auditId"] for row in rows} == expected

    jsonl_response = client.get(
        "/api/v1/admin/audit/export", params={"actorId": "u_a", "format": "jsonl"}
    )
    assert jsonl_response.status_code == 200, jsonl_response.text
    lines = [json.loads(line) for line in jsonl_response.text.splitlines() if line]
    assert len(lines) == len(rows) == 2
    assert {row["auditId"] for row in lines} == expected


def test_retention_purges_only_expired_rows(
    env: tuple[Path, TestClient, Path]
) -> None:
    db, _client, _data = env
    now = int(time.time())
    conn = m.connect(db)
    try:
        audit.record(conn, actor_id="u_old", action="old.action", result="ok")
        audit.record(conn, actor_id="u_new", action="new.action", result="ok")
        conn.execute(
            "UPDATE audit_log SET created_at = ? WHERE action = 'old.action'",
            (now - 31 * 86400,),
        )
        audit.purge_expired(conn, retention_days=30, now=now)
    finally:
        conn.close()

    conn = m.connect(db)
    try:
        actions = {
            str(row[0]) for row in conn.execute(
                "SELECT action FROM audit_log"
            ).fetchall()
        }
    finally:
        conn.close()
    assert "old.action" not in actions
    assert "new.action" in actions


def test_user_delete_anonymizes_but_keeps_audit(
    env: tuple[Path, TestClient, Path]
) -> None:
    db, client, _data = env
    created = client.post("/api/v1/users", json={
        "username": "dave", "password": "dave-password", "roles": ["member"],
    })
    assert created.status_code == 201, created.text
    user_id = str(created.json()["userId"])

    conn = m.connect(db)
    try:
        audit.record(conn, actor_id=user_id, action="chat.write", result="ok",
                     detail={"note": "before deletion"})
        conn.commit()
    finally:
        conn.close()

    assert client.delete(f"/api/v1/users/{user_id}").status_code == 200

    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT actor_id FROM audit_log WHERE action = 'chat.write'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert str(row[0]).startswith("deleted:")
    assert user_id not in str(row[0])


def test_user_export_job_writes_jsonl(
    env: tuple[Path, TestClient, Path]
) -> None:
    db, client, data_dir = env
    admin = _admin_id(client)
    now = int(time.time())
    conn = m.connect(db)
    try:
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
            " created_at, updated_at) VALUES ('default', 'th_export', ?, 'e',"
            " 'active', ?, ?)", (admin, now, now),
        )
        conn.execute(
            "INSERT INTO messages (tenant_id, message_id, thread_id, role,"
            " content, status, seq, created_at, updated_at) VALUES ('default',"
            " 'msg_export', 'th_export', 'user', 'hello', 'completed', 1, ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, kind, ref,"
            " mime, size, sha256, created_at) VALUES ('ar_export', 'default',"
            " 'th_export', 'file', 'file:///tmp/x', 'text/plain', 1, 'x', ?)",
            (now,),
        )
        conn.commit()
    finally:
        conn.close()

    created = client.post("/api/v1/me/export", json={
        "format": "jsonl", "includeArtifacts": True,
    })
    assert created.status_code == 202, created.text
    job_id = created.json()["jobId"]

    conn = m.connect(db)
    try:
        data_jobs.run_pending(conn, data_dir)
    finally:
        conn.close()

    job = client.get(f"/api/v1/me/export/{job_id}")
    assert job.status_code == 200, job.text
    assert job.json()["status"] == "ready"
    path = Path(str(job.json()["storageRef"]))
    assert path.is_file()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    kinds = {line["type"] for line in lines}
    assert {"user", "threads", "messages", "artifacts"} <= kinds
    assert (path.parent / "manifest.json").is_file()

    download = client.get(f"/api/v1/me/export/{job_id}/download")
    assert download.status_code == 200, download.text
    assert download.headers["content-disposition"].startswith("attachment")
    assert download.content == path.read_bytes()

    admin_job = client.get(f"/api/v1/admin/data-jobs/{job_id}")
    assert admin_job.status_code == 200
    assert admin_job.json()["jobId"] == job_id


def test_tenant_purge_exports_then_deletes_and_anonymizes(
    env: tuple[Path, TestClient, Path]
) -> None:
    db, client, data_dir = env
    now = int(time.time())
    workspace = Path(client.app.state.settings.workspace_dir)
    tenant_file = (
        workspace / "tenants" / "tenant_b" / "users" / "us_b"
        / "workspaces" / "default" / "outputs" / "secret.txt"
    )
    tenant_file.parent.mkdir(parents=True, exist_ok=True)
    tenant_file.write_text("tenant workspace data", encoding="utf-8")
    cache_file = (
        data_dir / "storage-cache" / "sb_b" / "tenants" / "tenant_b" / "blob"
    )
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("cache", encoding="utf-8")
    old_export = data_dir / "exports" / "tenant_b" / "dj_old" / "export.jsonl"
    old_export.parent.mkdir(parents=True, exist_ok=True)
    old_export.write_text("old export", encoding="utf-8")
    conn = m.connect(db)
    try:
        conn.execute(
            "INSERT INTO tenants (tenant_id, name, status, plan, created_at,"
            " updated_at) VALUES ('tenant_b', 'B', 'active', 'free', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO users (tenant_id, user_id, username, password_hash,"
            " status, is_owner, created_at, updated_at) VALUES ('tenant_b',"
            " 'us_b', 'b', 'x', 'active', 1, ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
            " created_at, updated_at) VALUES ('tenant_b', 'th_b', 'us_b', 'b',"
            " 'active', ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
            " config_json, status, is_default, created_at, updated_at)"
            " VALUES ('sb_b', 'tenant_b', 'B cache', 's3', '{}', 'active', 0,"
            " ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO groups (group_id, tenant_id, name, created_at,"
            " updated_at) VALUES ('grp_b', 'tenant_b', 'B group', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO group_members (group_id, user_id, created_at)"
            " VALUES ('grp_b', 'us_b', ?)", (now,),
        )
        conn.execute(
            "INSERT INTO knowledge_bases (kb_id, tenant_id, name, created_by,"
            " created_at, updated_at) VALUES ('kb_b', 'tenant_b', 'B KB',"
            " 'us_b', ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO knowledge_acl (kb_id, subject_type, subject_id,"
            " permission) VALUES ('kb_b', 'user', 'us_b', 'manage')",
        )
        conn.execute(
            'CREATE VIRTUAL TABLE IF NOT EXISTS "kb_chunks_fts_kb_b"'
            " USING fts5(content, kb_id UNINDEXED)",
        )
        conn.execute(
            "INSERT INTO plugins (plugin_id, tenant_id, version, manifest_json,"
            " status, signature, installed_at) VALUES ('pl_b', 'tenant_b',"
            " '1.0', '{}', 'enabled', 'sig', ?)", (now,),
        )
        conn.execute(
            "INSERT INTO plugin_signatures (plugin_id, version, sha256, signer,"
            " signed_at) VALUES ('pl_b', '1.0', 'sha', 'local', ?)", (now,),
        )
        conn.execute(
            "INSERT INTO tools (tool_key, source, version, spec_json,"
            " enabled_global, created_at, updated_at) VALUES"
            " ('plugin.pl_b.echo', 'plugin', '1.0',"
            ' \'{"pluginId":"pl_b"}\', 1, ?, ?)', (now, now),
        )
        conn.execute(
            "INSERT INTO tool_settings (tenant_id, agent_id, tool_key, enabled,"
            " updated_at) VALUES ('tenant_b', 'ag_b', 'plugin.pl_b.echo', 1,"
            " ?)", (now,),
        )
        audit.record(conn, tenant_id="tenant_b", actor_id="us_b",
                     action="chat.write", result="ok", detail={"pii": "secret"})
        conn.commit()
    finally:
        conn.close()

    bad = client.request("DELETE", "/api/v1/admin/tenants/tenant_b", json={
        "confirmName": "wrong", "reason": "gdpr",
    })
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "VALIDATION_FAILED"

    created = client.request("DELETE", "/api/v1/admin/tenants/tenant_b", json={
        "confirmName": "tenant_b", "reason": "gdpr",
    })
    assert created.status_code == 202, created.text
    job_id = created.json()["jobId"]

    conn = m.connect(db)
    try:
        data_jobs.run_pending(
            conn, data_dir, workspace_dir=workspace,
        )
    finally:
        conn.close()

    job = client.get(f"/api/v1/admin/data-jobs/{job_id}")
    assert job.status_code == 200, job.text
    assert job.json()["status"] == "done"
    evidence = Path(str(job.json()["storageRef"]))
    assert evidence.is_file()
    evidence_text = evidence.read_text(encoding="utf-8")
    assert '"password_hash":"[redacted]"' in evidence_text
    assert not tenant_file.exists()
    assert not cache_file.parent.parent.parent.exists()
    assert not old_export.parent.parent.exists()

    conn = m.connect(db)
    try:
        assert conn.execute(
            "SELECT count(*) FROM tenants WHERE tenant_id = 'tenant_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM users WHERE tenant_id = 'tenant_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM threads WHERE tenant_id = 'tenant_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM group_members WHERE group_id = 'grp_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM knowledge_acl WHERE kb_id = 'kb_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type = 'table'"
            " AND name = 'kb_chunks_fts_kb_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM plugin_signatures WHERE plugin_id = 'pl_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM tools WHERE tool_key = 'plugin.pl_b.echo'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT count(*) FROM tool_settings"
            " WHERE tool_key = 'plugin.pl_b.echo'"
        ).fetchone()[0] == 0
        row = conn.execute(
            "SELECT actor_id, detail_json FROM audit_log WHERE tenant_id = 'tenant_b'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] is None
    assert json.loads(row[1]) == {}


def test_user_export_includes_personal_scope_without_secrets(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, data_dir = env
    admin = _admin_id(client)
    now = int(time.time())
    conn = m.connect(db)
    try:
        conn.execute(
            "UPDATE users SET preferences_json = ? WHERE user_id = ?",
            ('{"notifications":{"task":false}}', admin),
        )
        conn.execute(
            "INSERT INTO memory_atoms (atom_id, tenant_id, agent_id, kind, text,"
            " confidence, status, source, evidence_json, created_at,"
            " updated_at, owner_id, scope) VALUES ('ma_1', 'default', 'ag_1',"
            " 'fact', '用户喜欢绿茶', 1.0, 'active', 'explicit_user', '{}',"
            " ?, ?, ?, 'user')", (now, now, admin),
        )
        conn.execute(
            "INSERT INTO notifications (notification_id, tenant_id, user_id,"
            " kind, title, dedupe_key, created_at) VALUES ('nt_1', 'default',"
            " ?, 'task', '提醒', 'dedupe-1', ?)", (admin, now),
        )
        conn.execute(
            "INSERT INTO agents (agent_id, tenant_id, name, created_by,"
            " created_at, updated_at) VALUES ('ag_1', 'default', '我的专家',"
            " ?, ?, ?)", (admin, now, now),
        )
        conn.execute(
            "INSERT INTO knowledge_bases (kb_id, tenant_id, name, created_by,"
            " created_at, updated_at) VALUES ('kb_1', 'default', '我的知识库',"
            " ?, ?, ?)", (admin, now, now),
        )
        conn.execute(
            "INSERT INTO knowledge_docs (tenant_id, doc_id, kb_id, filename,"
            " mime, size, sha256, status, storage_key, created_at, updated_at)"
            " VALUES ('default', 'kd_1', 'kb_1', 'a.md', 'text/markdown', 3,"
            " 'sha', 'ready', 'kb/kb_1/kd_1', ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO connector_instances (tenant_id, instance_id, kind,"
            " display_name, config_enc, auth_kind, owner_id, created_at,"
            " updated_at) VALUES ('default', 'ci_1', 'webhook', '我的回调',"
            " 'ciphertext-secret', 'token', ?, ?, ?)", (admin, now, now),
        )
        conn.execute(
            "INSERT INTO api_keys (api_key_id, tenant_id, user_id, name,"
            " prefix, key_hash, scopes_json, created_at) VALUES ('ak_1',"
            " 'default', ?, '导出密钥', 'po_prefix', 'hash-secret', '[]', ?)",
            (admin, now),
        )
        conn.commit()
    finally:
        conn.close()

    created = client.post("/api/v1/me/export", json={"format": "jsonl"})
    assert created.status_code == 202, created.text
    job_id = created.json()["jobId"]
    conn = m.connect(db)
    try:
        data_jobs.run_pending(conn, data_dir)
    finally:
        conn.close()
    job = client.get(f"/api/v1/me/export/{job_id}")
    assert job.status_code == 200, job.text
    path = Path(str(job.json()["storageRef"]))
    text = path.read_text(encoding="utf-8")
    records: dict[str, list[dict[str, object]]] = {}
    for line in text.splitlines():
        row = json.loads(line)
        records.setdefault(row["type"], []).append(row["data"])
    assert records["user"][0]["preferences"] == {"notifications": {"task": False}}
    assert records["memory_atoms"][0]["text"] == "用户喜欢绿茶"
    assert records["notifications"][0]["title"] == "提醒"
    assert records["agents"][0]["name"] == "我的专家"
    assert records["knowledge_bases"][0]["name"] == "我的知识库"
    assert records["knowledge_docs"][0]["filename"] == "a.md"
    assert records["connector_instances"][0]["display_name"] == "我的回调"
    assert records["api_keys"][0]["name"] == "导出密钥"
    assert "ciphertext-secret" not in text
    assert "hash-secret" not in text
    assert "config_enc" not in text and "key_hash" not in text


def test_admin_data_jobs_listing(tmp_path: Path) -> None:
    """P2-7: the console table lists recent export/purge jobs."""
    db = tmp_path / "jobs.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
    )
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert client.post("/api/v1/me/export", json={"format": "jsonl"}).status_code == 202
        listed = client.get("/api/v1/admin/data-jobs")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["kind"] == "export"

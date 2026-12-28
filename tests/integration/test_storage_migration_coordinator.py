"""Hot-migration primitives: outbox, barrier, trash, refs and coordinator."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import Settings
from polyopus.domains.conversations import attachments as attachments_svc
from polyopus.domains.knowledge import catalog as knowledge_catalog
from polyopus.domains.plugins import package_storage
from polyopus.domains.storage import (
    barrier,
    coordinator,
    outbox,
    references,
    rollback,
    trash,
)
from polyopus.domains.storage import (
    migrate as storage_migrate,
)
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import JobRuntime
from polyopus.platform.security import secretbox
from polyopus.platform.storage import LocalBlobStorage

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class FakeMissing(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        del Bucket
        contents = [
            {"Key": key, "Size": len(value), "ETag": f'"{self._etag(key)}"'}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        return [{"Contents": contents}]

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        if Key not in self.objects:
            raise FakeMissing("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        if Key not in self.objects:
            raise FakeMissing("404")
        return {
            "ContentLength": len(self.objects[Key]),
            "ETag": f'"{self._etag(Key)}"',
        }

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        del Bucket
        data = Body if isinstance(Body, bytes) else Body.read()
        self.objects[Key] = data
        return {"ETag": f'"{self._etag(Key)}"'}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        self.objects.pop(Key, None)
        return {}


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, Settings, FakeS3]:
    db = tmp_path / "source.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pw")
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="coord-secret",
        embedded_worker=False,
    )
    fake = FakeS3()
    monkeypatch.setattr(
        "polyopus.domains.storage.objects.build_client",
        lambda *args, **kwargs: fake,
    )
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_coord', 'default', 'MinIO', 's3', ?, ?, 'active', 1,"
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
    return conn, settings, fake


def test_outbox_barrier_trash_drain_and_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings, fake = _setup(tmp_path, monkeypatch)
    data_dir = Path(settings.data_dir)
    workspace_dir = Path(settings.workspace_dir)

    # Barrier blocks attachment writes until released.
    barrier.open_barrier(
        conn, run_id="mr_barrier", tenant_id="default", reason="test",
    )
    with pytest.raises(AppError) as blocked:
        attachments_svc.create_attachment(
            conn,
            tenant_id="default",
            data=b"blocked",
            filename="blocked.txt",
            mime="text/plain",
            data_dir=data_dir,
            max_bytes=1000,
            settings=settings,
        )
    assert blocked.value.code == "CONFLICT"
    assert barrier.release_barrier(conn, run_id="mr_barrier") is True

    # Attachment / plugin writes append durable outbox events.
    local_attachments = LocalBlobStorage(data_dir / "attachments")
    created = attachments_svc.create_attachment(
        conn,
        tenant_id="default",
        data=b"hello-hot-migration",
        filename="hello.txt",
        mime="text/plain",
        data_dir=data_dir,
        max_bytes=1000,
        settings=settings,
        storage=local_attachments,
    )
    attachment_key = f"sha256/{created['sha256'][:2]}/{created['sha256'][2:4]}/{created['sha256']}"
    pending = outbox.list_pending(
        conn, tenant_id="default", categories=("attachments",),
    )
    assert any(item["key"] == attachment_key for item in pending)

    plugin_root = data_dir / "plugins" / "demo"
    plugin_root.mkdir(parents=True)
    (plugin_root / "manifest.json").write_text("{}", encoding="utf-8")
    package_storage.publish_plugin_package(
        conn,
        tenant_id="default",
        plugin_id="demo",
        plugins_dir=data_dir / "plugins",
        settings=settings,
    )
    assert fake.objects["polyopus/plugins/demo/manifest.json"] == b"{}"
    plugin_events = outbox.list_pending(
        conn, tenant_id="default", categories=("plugins",),
    )
    assert {item["key"] for item in plugin_events} == {"demo/manifest.json"}

    # Export + workspace local files and DB references.
    export_path = data_dir / "exports" / "default" / "dj1" / "export.jsonl"
    export_path.parent.mkdir(parents=True)
    export_path.write_bytes(b"{}\n")
    now = int(time.time())
    conn.execute(
        "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind, scope_json,"
        " status, progress, storage_ref, created_at)"
        " VALUES ('dj1', 'default', 'u1', 'export', '{}', 'ready', 1, ?, ?)",
        (str(export_path), now),
    )
    outbox.record_change(
        conn, tenant_id="default", category="exports",
        key="default/dj1/export.jsonl", action="upsert", size=3,
    )
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
        " updated_at) VALUES ('default', 'th_ref', 'u1', ?, ?)",
        (now, now),
    )
    workspace_file = (
        workspace_dir / "tenants" / "default" / "users" / "u1"
        / "workspaces" / "default" / "notes.txt"
    )
    workspace_file.parent.mkdir(parents=True)
    workspace_file.write_bytes(b"notes")
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
        " run_id, kind, ref, mime, size, sha256, created_at)"
        " VALUES ('ar_ref', 'default', 'th_ref', NULL, NULL, 'file',"
        " 'notes.txt', 'text/plain', 5, ?, ?)",
        (hashlib.sha256(b"notes").hexdigest(), now),
    )
    outbox.record_change(
        conn, tenant_id="default", category="workspace",
        key="tenants/default/users/u1/workspaces/default/notes.txt",
        action="upsert", size=5,
    )
    conn.commit()

    # Migration delete propagates into the trash instead of deleting physically.
    fake.objects["polyopus/attachments/extra.txt"] = b"old"
    migrated = storage_migrate.migrate_files(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        categories=("attachments", "exports", "plugins", "workspace"),
        delete=True,
        client=fake,
    )
    assert migrated["ok"] is True, migrated
    assert "polyopus/attachments/extra.txt" not in fake.objects
    trash_rows = trash.list_trash(conn, tenant_id="default")
    assert any(item["key"] == "extra.txt" for item in trash_rows)
    extra_trash = next(
        item for item in trash_rows if item["key"] == "extra.txt"
    )
    restored = trash.restore_trash(
        conn,
        tenant_id="default",
        trash_id=str(extra_trash["trashId"]),
        settings=settings,
        client=fake,
    )
    assert restored["restoredAt"]
    assert fake.objects["polyopus/attachments/extra.txt"] == b"old"

    # Outbox drain applies late upserts/deletes and records trash tombstones.
    late = data_dir / "attachments" / "sha256" / "ee" / "ff" / "late"
    late.parent.mkdir(parents=True)
    late.write_bytes(b"late-file")
    outbox.record_change(
        conn, tenant_id="default", category="attachments",
        key="sha256/ee/ff/late", action="upsert", size=9,
    )
    fake.objects["polyopus/attachments/gone.txt"] = b"gone"
    outbox.record_change(
        conn, tenant_id="default", category="attachments",
        key="gone.txt", action="delete",
    )
    drained = storage_migrate.drain_outbox(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        categories=("attachments", "exports", "plugins", "workspace"),
        client=fake,
        processed_by="mr_test",
    )
    assert drained["ok"] is True, drained
    assert fake.objects["polyopus/attachments/sha256/ee/ff/late"] == b"late-file"
    assert "polyopus/attachments/gone.txt" not in fake.objects
    assert any(
        item["key"] == "gone.txt"
        for item in trash.list_trash(conn, tenant_id="default")
    )
    assert outbox.pending_count(conn, tenant_id="default") == 0

    # DB file-reference validation verifies the migrated target store.
    report = references.validate_file_references(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        client=fake,
    )
    assert report["ok"] is True, report
    assert report["checked"] >= 3
    fake.objects.pop(f"polyopus/attachments/{attachment_key}")
    broken = references.validate_file_references(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        client=fake,
    )
    assert broken["ok"] is False
    assert any(
        item["category"] == "attachments" and item["key"] == attachment_key
        for item in broken["missing"]
    )
    conn.close()


def test_forward_migration_coordinator_runs_all_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings, fake = _setup(tmp_path, monkeypatch)
    data_dir = Path(settings.data_dir)
    workspace_dir = Path(settings.workspace_dir)

    # Build a small realistic file + DB reference set on local disk.
    local_attachments = LocalBlobStorage(data_dir / "attachments")
    created = attachments_svc.create_attachment(
        conn,
        tenant_id="default",
        data=b"coordinator-attachment",
        filename="coord.txt",
        mime="text/plain",
        data_dir=data_dir,
        max_bytes=10_000,
        settings=settings,
        storage=local_attachments,
    )
    attachment_key = f"sha256/{created['sha256'][:2]}/{created['sha256'][2:4]}/{created['sha256']}"
    export_path = data_dir / "exports" / "default" / "dj_coord" / "export.jsonl"
    export_path.parent.mkdir(parents=True)
    export_path.write_bytes(b"{}\n")
    now = int(time.time())
    conn.execute(
        "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind, scope_json,"
        " status, progress, storage_ref, created_at)"
        " VALUES ('dj_coord', 'default', 'u1', 'export', '{}', 'ready', 1,"
        " ?, ?)",
        (str(export_path), now),
    )
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
        " updated_at) VALUES ('default', 'th_coord', 'u1', ?, ?)",
        (now, now),
    )
    workspace_file = (
        workspace_dir / "tenants" / "default" / "users" / "u1"
        / "workspaces" / "default" / "notes.txt"
    )
    workspace_file.parent.mkdir(parents=True)
    workspace_file.write_bytes(b"coord-notes")
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
        " run_id, kind, ref, mime, size, sha256, created_at)"
        " VALUES ('ar_coord', 'default', 'th_coord', NULL, NULL, 'file',"
        " 'notes.txt', 'text/plain', 11, ?, ?)",
        (hashlib.sha256(b"coord-notes").hexdigest(), now),
    )
    conn.commit()

    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"custom": {"keep": True}}), encoding="utf-8",
    )
    target_db = tmp_path / "target.db"
    run = coordinator.create_forward_run(
        conn,
        tenant_id="default",
        user_id="admin",
        settings=settings,
        options={
            "targetDatabaseUrl": str(target_db),
            "applySwitch": True,
            "configPath": str(config_path),
            "fileDirection": "local_to_s3",
            "tables": [
                "tenants", "users", "threads", "attachments", "artifacts",
                "data_jobs",
            ],
        },
    )
    assert run["status"] == "queued"
    assert run["options"]["targetDatabaseUrlMasked"] == str(target_db)
    assert run["options"]["applySwitch"] is True
    with pytest.raises(AppError) as conflict:
        coordinator.create_forward_run(
            conn,
            tenant_id="default",
            user_id="admin",
            settings=settings,
            options={"targetDatabaseUrl": str(target_db)},
        )
    assert conflict.value.code == "CONFLICT"

    result = coordinator.run_forward_migration(
        conn, str(run["runId"]), settings,
    )
    assert result["status"] == "done", result
    assert all(step["status"] == "done" for step in result["steps"]), result["steps"]
    assert barrier.active_barrier(conn, tenant_id="default") is None
    assert outbox.pending_count(conn, tenant_id="default") == 0
    assert fake.objects[f"polyopus/attachments/{attachment_key}"] == (
        b"coordinator-attachment"
    )
    assert fake.objects[
        "polyopus/exports/default/dj_coord/export.jsonl"
    ] == b"{}\n"
    assert fake.objects[
        "polyopus/tenants/default/users/u1/workspaces/default/notes.txt"
    ] == b"coord-notes"

    # Config atomically switched to the target, preserving other sections.
    switched = json.loads(config_path.read_text(encoding="utf-8"))
    assert switched["custom"] == {"keep": True}
    assert switched["database"]["driver"] == "sqlite"
    assert switched["database"]["sqlite_path"] == str(target_db)

    # Commit marker is persisted in both source and target with a switch id.
    source_marker = conn.execute(
        "SELECT * FROM migration_commit_markers WHERE run_id = ?",
        (str(run["runId"]),),
    ).fetchone()
    assert source_marker is not None
    assert str(source_marker["switch_id"]).startswith("sw_")
    assert result["summary"]["commitMarker"]["switchId"] == str(
        source_marker["switch_id"]
    )

    # Shadow target received the DB rows, marker and comparison passed.
    target_conn = m.connect(target_db)
    try:
        assert target_conn.execute(
            "SELECT count(*) FROM attachments WHERE attachment_id = ?",
            (created["attachmentId"],),
        ).fetchone()[0] == 1
        assert target_conn.execute(
            "SELECT count(*) FROM data_jobs WHERE job_id = 'dj_coord'",
        ).fetchone()[0] == 1
        assert target_conn.execute(
            "SELECT count(*) FROM artifacts WHERE artifact_id = 'ar_coord'",
        ).fetchone()[0] == 1
        target_marker = target_conn.execute(
            "SELECT * FROM migration_commit_markers WHERE run_id = ?",
            (str(run["runId"]),),
        ).fetchone()
        assert target_marker is not None
        assert str(target_marker["switch_id"]) == str(source_marker["switch_id"])
    finally:
        target_conn.close()
    conn.close()


def test_barrier_two_phase_drain_and_worker_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings, _fake = _setup(tmp_path, monkeypatch)
    data_dir = Path(settings.data_dir)
    now = int(time.time())
    runtime = JobRuntime(conn, owner="drain-test")
    job = runtime.enqueue(
        "data_jobs", {"jobId": "not-yet"}, tenant_id="default", kind="test",
    )
    conn.execute(
        "UPDATE jobs SET status = 'running', lease_owner = 'dead',"
        " lease_until = ? WHERE job_id = ?",
        (now + 60, job.job_id),
    )
    conn.commit()

    # Phase 1: new claims pause, domain writes still allowed for draining work.
    barrier.start_barrier(
        conn, run_id="mr_phase", tenant_id="default", reason="test",
    )
    assert barrier.any_active_barrier(conn)["status"] == "pausing"
    assert barrier.active_barrier(conn, tenant_id="default") is None
    created = attachments_svc.create_attachment(
        conn,
        tenant_id="default",
        data=b"during-drain",
        filename="drain.txt",
        mime="text/plain",
        data_dir=data_dir,
        max_bytes=1000,
        settings=settings,
        storage=LocalBlobStorage(data_dir / "attachments"),
    )
    assert created["attachmentId"].startswith("af_")
    drain = barrier.wait_for_drain(
        conn, timeout_seconds=0.1, poll_seconds=0.02,
    )
    assert drain["drained"] is False
    assert drain["active"]["jobs"] >= 1

    conn.execute(
        "UPDATE jobs SET status = 'done', finished_at = ? WHERE job_id = ?",
        (now, job.job_id),
    )
    conn.commit()
    drained = barrier.wait_for_drain(
        conn, timeout_seconds=1.0, poll_seconds=0.02,
    )
    assert drained["drained"] is True

    # Phase 2: fully open barrier blocks domain writes too.
    opened = barrier.activate_barrier(conn, run_id="mr_phase")
    assert opened["status"] == "open"
    assert barrier.active_barrier(conn, tenant_id="default")["status"] == "open"
    with pytest.raises(AppError) as blocked:
        attachments_svc.create_attachment(
            conn,
            tenant_id="default",
            data=b"blocked-phase2",
            filename="blocked.txt",
            mime="text/plain",
            data_dir=data_dir,
            max_bytes=1000,
            settings=settings,
            storage=LocalBlobStorage(data_dir / "attachments"),
        )
    assert blocked.value.code == "CONFLICT"
    assert barrier.release_barrier(conn, run_id="mr_phase") is True
    assert barrier.any_active_barrier(conn) is None

    # jobs_loop does not claim pending work while a barrier is active.
    barrier.start_barrier(
        conn, run_id="mr_loop", tenant_id="default", reason="loop test",
    )
    pending_job = runtime.enqueue(
        "data_jobs", {}, tenant_id="default", kind="pause-test",
        max_attempts=1,
    )
    from polyopus.workers import jobs_loop

    stop = threading.Event()
    thread = threading.Thread(
        target=jobs_loop.run_jobs_loop,
        args=(lambda: settings.db_path,),
        kwargs={
            "stop": stop,
            "poll_seconds": 0.05,
            "max_batches": 1,
            "queues": ("data_jobs",),
            "owner": "loop-pause-test",
        },
        daemon=True,
    )
    thread.start()
    try:
        time.sleep(0.25)
        assert runtime.get_job(pending_job.job_id).status == "pending"
        barrier.release_barrier(conn, run_id="mr_loop")
        thread.join(timeout=3.0)
        assert not thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=1.0)
    assert runtime.get_job(pending_job.job_id).status != "pending"
    conn.close()


def test_recover_migration_state_stale_barrier_and_commit_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings, _fake = _setup(tmp_path, monkeypatch)
    target_db = tmp_path / "target-recover.db"
    now = int(time.time())

    # 1) Live worker lease: recovery must leave the barrier alone.
    live = coordinator.create_forward_run(
        conn, tenant_id="default", user_id="admin", settings=settings,
        options={"targetDatabaseUrl": str(target_db), "applySwitch": False},
    )
    barrier.start_barrier(
        conn, run_id=str(live["runId"]), tenant_id="default", reason="live",
    )
    conn.execute(
        "UPDATE jobs SET status = 'running', lease_owner = 'live-worker',"
        " lease_until = ? WHERE job_id = ?",
        (now + 60, str(live["jobId"])),
    )
    conn.execute(
        "UPDATE migration_runs SET status = 'running' WHERE run_id = ?",
        (str(live["runId"]),),
    )
    conn.commit()
    first = coordinator.recover_migration_state(conn, settings)
    assert str(live["runId"]) in first["skipped"]
    assert barrier.any_active_barrier(conn) is not None

    # 2) Expired lease without commit marker: fail run + release barrier.
    conn.execute(
        "UPDATE jobs SET lease_until = ? WHERE job_id = ?",
        (now - 1, str(live["jobId"])),
    )
    conn.commit()
    second = coordinator.recover_migration_state(conn, settings)
    assert str(live["runId"]) in second["failedRuns"]
    assert str(live["runId"]) in second["released"]
    assert barrier.any_active_barrier(conn) is None
    live_row = coordinator.get_forward_run(
        conn, tenant_id="default", run_id=str(live["runId"]),
    )
    assert live_row["status"] == "failed"
    assert "interrupted" in str(live_row["error"])
    job_row = JobRuntime(conn).get_job(str(live["jobId"]))
    assert job_row is not None and job_row.status == "dead"

    # 3) Committed marker + config still old: repair config and keep target.
    config_path = tmp_path / "recover-config.json"
    config_path.write_text(json.dumps({
        "database": {
            "driver": "sqlite",
            "sqlite_path": str(settings.resolved_db_path()),
            "url": "",
        },
    }), encoding="utf-8")
    committed = coordinator.create_forward_run(
        conn, tenant_id="default", user_id="admin", settings=settings,
        options={
            "targetDatabaseUrl": str(target_db),
            "applySwitch": True,
            "configPath": str(config_path),
        },
    )
    run_id = str(committed["runId"])
    marker = coordinator._write_commit_marker(
        conn,
        run_id=run_id,
        tenant_id="default",
        switch_id="sw_recover_test",
        epoch=1,
        schema_version=117,
        source_snapshot="sqlite-v117",
        target_masked=str(target_db),
    )
    assert marker["switchId"] == "sw_recover_test"
    barrier.start_barrier(
        conn, run_id=run_id, tenant_id="default", reason="committed crash",
    )
    conn.execute(
        "UPDATE migration_runs SET status = 'running' WHERE run_id = ?",
        (run_id,),
    )
    conn.execute(
        "UPDATE jobs SET status = 'running', lease_owner = 'crashed',"
        " lease_until = ? WHERE job_id = ?",
        (now - 1, str(committed["jobId"])),
    )
    conn.commit()
    repaired = coordinator.recover_migration_state(conn, settings)
    assert any(
        item["runId"] == run_id for item in repaired["repairedConfigs"]
    )
    assert run_id in repaired["recoveredRuns"]
    assert barrier.any_active_barrier(conn) is None
    switched = json.loads(config_path.read_text(encoding="utf-8"))
    assert switched["database"]["sqlite_path"] == str(target_db)
    final = coordinator.get_forward_run(
        conn, tenant_id="default", run_id=run_id,
    )
    assert final["status"] == "done"
    marker_row = conn.execute(
        "SELECT * FROM migration_commit_markers WHERE run_id = ?", (run_id,),
    ).fetchone()
    assert marker_row is not None
    conn.close()


def test_forward_migration_rejected_when_runtime_is_postgresql(
    tmp_path: Path,
) -> None:
    db = tmp_path / "pg-runtime.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="pg-runtime-secret",
        database_url="postgresql://u:p@127.0.0.1:5432/polyopus",
    )
    with pytest.raises(AppError) as exc:
        coordinator.create_forward_run(
            conn,
            tenant_id="default",
            user_id="admin",
            settings=settings,
            options={
                "targetDatabaseUrl": "postgresql://u:p@127.0.0.1:5432/polyopus",
                "categories": ["attachments"],
            },
        )
    assert exc.value.code == "CONFLICT"
    assert exc.value.details.get("reason") == "already_postgresql"
    assert conn.execute("SELECT COUNT(*) FROM migration_runs").fetchone()[0] == 0
    conn.close()


def test_rollback_rebuilds_knowledge_derived_indexes(tmp_path: Path) -> None:
    db = tmp_path / "kb-rollback.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    kb_id = knowledge_catalog.create_kb(
        conn, "rollback-kb", created_by="u1",
    )
    knowledge_catalog.ingest_markdown(
        conn, kb_id, "doc.md", "# Heading\nhello rollback world",
        tenant_id="default",
    )
    conn.execute(
        "UPDATE knowledge_chunks SET embedding_json = ? WHERE kb_id = ?",
        (json.dumps([0.1, 0.2]), kb_id),
    )
    conn.execute(
        "UPDATE knowledge_bases SET embedding_dim = 2 WHERE kb_id = ?",
        (kb_id,),
    )
    conn.commit()
    warnings = rollback._rebuild_knowledge_indexes(conn)
    assert warnings == []
    tables = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'",
        ).fetchall()
    }
    assert f"kb_chunks_fts_{kb_id}" in tables
    conn.close()

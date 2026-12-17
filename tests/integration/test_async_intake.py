"""P1-08: assessment webhooks return quickly and are processed durably."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.intake import assessment
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.db.worker_lease import try_acquire
from polyopus.platform.events.store import EventStore
from polyopus.workers import intake_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db = tmp_path / "async-intake.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as c:
        login = c.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        })
        assert login.status_code == 200, login.text
        yield c, db


def test_assessment_webhook_is_queued_then_processed_by_worker(
    client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, db = client
    source = c.post("/api/v1/sources", json={
        "name": "assess", "assessment": "dry_run",
        "generateSecret": False,
    })
    assert source.status_code == 201, source.text
    source_id = source.json()["sourceId"]
    response = c.post(f"/api/v1/webhooks/{source_id}", json={
        "external_id": "async-1",
        "thread_key": "async:main",
        "actor": {"id": "alice", "kind": "user"},
        "text": "请评估这个任务",
    })
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["duplicate"] is False
    assert body["ticketId"] is None
    assert body["disposition"] == "pending"

    conn = m.connect(db)
    try:
        store = EventStore(conn)
        pending = conn.execute(
            "SELECT count(*) FROM triggers WHERE disposition = 'pending'"
        ).fetchone()[0]
        assert pending == 1

        def fake_run_for_trigger(
            conn_: object, store_: object, source_: object, trigger: object,
            **kwargs: object,
        ) -> assessment.AssessResult:
            trigger_id = str(trigger["trigger_id"])  # type: ignore[index]
            conn.execute(
                "UPDATE triggers SET disposition = 'evaluated'"
                " WHERE trigger_id = ?", (trigger_id,),
            )
            conn.commit()
            return assessment.AssessResult(
                "decided", "accept", eval_id="ev_test",
            )

        monkeypatch.setattr(assessment, "run_for_trigger", fake_run_for_trigger)
        assert intake_loop.intake_once(conn, store, owner="test-worker") == 1
        disposition = conn.execute(
            "SELECT disposition FROM triggers"
        ).fetchone()[0]
        assert disposition == "evaluated"
    finally:
        conn.close()


def test_intake_worker_respects_foreign_lease(
    tmp_path: Path,
) -> None:
    db = tmp_path / "intake-lease.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    other = m.connect(db)
    try:
        assert try_acquire(other, "intake_worker", "other", ttl=60) is True
        assert intake_loop.intake_once(
            conn, EventStore(conn), owner="me",
        ) == 0
    finally:
        other.close()
        conn.close()

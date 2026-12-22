"""LV2-07: SSE Last-Event-ID, slow-consumer telemetry and subscriber cleanup."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.api.routers import threads as threads_router
from polyopus.config import Settings
from polyopus.domains import conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.bus import bus
from polyopus.platform.events.store import EventStore
from polyopus.platform.observability import metrics

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, str]]:
    metrics.reset()
    db = tmp_path / "sse.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    owner_id = str(conn.execute(
        "SELECT user_id FROM users WHERE is_owner = 1"
    ).fetchone()[0])
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id=owner_id, title="sse",
    )
    store = EventStore(conn)
    for seq in (1, 2, 3):
        store.append(
            thread.thread_id, "message.delta",
            {"text": f"片段{seq}"}, turn_id="tu_sse",
        )
    conn.commit()
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        })
        assert login.status_code == 200, login.text
        yield client, thread.thread_id


def test_last_event_id_resumes_and_cleans_up_metrics(
    env: tuple[TestClient, str],
) -> None:
    client, thread_id = env
    response = client.get(
        f"/api/v1/threads/{thread_id}/events?after_seq=0",
        headers={"Last-Event-ID": "2"},
    )
    assert response.status_code == 200, response.text
    assert "id: 3" in response.text
    assert "id: 1" not in response.text
    assert metrics.counter_value(
        "poly_sse_streams_total", result="opened",
    ) == 1
    assert metrics.counter_value(
        "poly_sse_streams_total", result="closed",
    ) == 1
    assert metrics.gauge_value("poly_sse_streams_active") == 0
    assert bus.subscriber_count(thread_id) == 0


def test_slow_consumer_is_counted_without_buffering_unbounded(
    env: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, thread_id = env
    monkeypatch.setattr(threads_router, "SSE_SLOW_CONSUMER_SECONDS", -1.0)
    monkeypatch.setattr(threads_router, "SSE_MAX_BATCH", 2)
    response = client.get(
        f"/api/v1/threads/{thread_id}/events?after_seq=0",
    )
    assert response.status_code == 200, response.text
    # 3 events across bounded batches of 2 (2 + 1 pages) still replay fully.
    for seq in (1, 2, 3):
        assert f"id: {seq}" in response.text
    assert metrics.counter_total("poly_sse_slow_consumer_total") >= 3
    assert metrics.counter_value(
        "poly_sse_streams_total", result="closed",
    ) == 1
    assert metrics.gauge_value("poly_sse_streams_active") == 0

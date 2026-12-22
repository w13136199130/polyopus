"""LV2-07 chaos: kill worker, DB lock, and model timeout/429 recover + alert."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import httpx
import pytest

from polyopus.domains import conversations
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models import openai_compat
from polyopus.kernel.models.openai_compat import OpenAICompatProvider, ProviderConfig
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.platform.observability import metrics, slo
from polyopus.workers import engine, worker_loop
from polyopus.workers.recovery import recover_expired

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _db(tmp_path: Path) -> tuple[Path, object]:
    db = tmp_path / "chaos-slo.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    return db, conn


def test_kill_worker_expired_checkpoint_recovers_and_queue_alert_fires(
    tmp_path: Path,
) -> None:
    metrics.reset()
    _db_path, conn = _db(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="kill-worker",
        )
        turn_id, _ = conversations.post_turn(
            conn, EventStore(conn), tenant_id="default", owner_id="u",
            thread_id=thread.thread_id, content="继续处理",
        )
        store = EventStore(conn)
        now = int(time.time())
        run_id = "run_killed"
        conn.execute(
            "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
            " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
            " VALUES ('default', ?, ?, 1, 'running', 'dead-worker', ?, ?, -1, ?)",
            (run_id, turn_id, now - 10, now - 20, now - 20),
        )
        conn.execute(
            "UPDATE turns SET status = 'running', updated_at = ? WHERE turn_id = ?",
            (now, turn_id),
        )
        conn.commit()
        message_id = "msg_partial"
        projection.apply(conn, store.append(
            thread.thread_id, "message.started",
            {"message_id": message_id, "role": "assistant", "index": 0},
            tenant_id="default", turn_id=turn_id, run_id=run_id,
        ))
        store.append(
            thread.thread_id, "message.delta",
            {"message_id": message_id, "index": 0, "text": "半截回答"},
            tenant_id="default", turn_id=turn_id, run_id=run_id,
        )
        conn.commit()
        engine._save_checkpoint(
            conn, tenant_id="default", turn_id=turn_id, run_id=run_id,
            messages=[
                engine.gateway_types.ChatMessage(role="system", content="sys"),
                engine.gateway_types.ChatMessage(role="user", content="继续处理"),
            ],
            state=engine._StreamState(),
            tool_round=0, delegations=0, message_id=message_id,
            model_in_flight=True, pending_calls=[], batch_in_flight=False,
        )
        # An unrelated stuck queued turn shows up in the queue-age alert while
        # the killed worker's checkpoint is recovered.
        conn.execute(
            "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode, seq,"
            " created_at, updated_at) VALUES"
            " ('default', 'tu_stuck', ?, 'queued', 'act', 1, ?, ?)",
            (thread.thread_id, now - 600, now - 600),
        )
        conn.commit()

        recovered = recover_expired(
            conn, store, owner="recovery", now=now + 120,
        )
        assert [item.turn_id for item in recovered] == [turn_id]
        assert worker_loop.process_one(conn, turn_id) == "completed"
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "completed"
        types = [event.type for event in store.read(thread.thread_id)]
        assert types.count("turn.resumed") == 1
        assert types.count("turn.finished") == 1

        report = slo.evaluate(conn, now=now + 130)
        assert "PolyQueueAgeHigh" in {item["alert"] for item in report["alerts"]}
        assert report["slos"]["queue_freshness"]["ok"] is False
    finally:
        conn.close()


def test_db_lock_waits_then_surfaces_backlog_alert(tmp_path: Path) -> None:
    metrics.reset()
    db, conn = _db(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="lock",
        )
        now = int(time.time())
        for index in range(101):
            conn.execute(
                "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode,"
                " seq, created_at, updated_at) VALUES"
                " ('default', ?, ?, 'queued', 'act', 1, ?, ?)",
                (f"tu_lock_{index}", thread.thread_id, now - 5, now - 5),
            )
        conn.commit()
        blocker = m.connect(db)
        blocker.execute("BEGIN IMMEDIATE")
        timer = threading.Timer(0.2, blocker.commit)
        timer.start()
        try:
            turn_id, _ = conversations.post_turn(
                conn, EventStore(conn), tenant_id="default", owner_id="u",
                thread_id=thread.thread_id, content="under db lock",
            )
            assert turn_id
        finally:
            timer.cancel()
            blocker.close()
        report = slo.evaluate(conn, now=now + 10)
        alerts = {item["alert"] for item in report["alerts"]}
        assert "PolyQueueBacklog" in alerts
        assert report["slos"]["queue_backlog"]["ok"] is False
    finally:
        conn.close()


def _provider(handler: object, *, retries: int = 0) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        max_retries=retries,
        hooks=metrics.MODEL_METRICS,
    )


async def _consume(provider: OpenAICompatProvider) -> list[gt.ModelDelta]:
    return [
        delta async for delta in provider.stream(gt.ModelRequest(
            model="m",
            messages=(gt.ChatMessage(role="user", content="hi"),),
        ))
    ]


def test_model_timeout_and_429_recover_then_fail_and_trigger_alerts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics.reset()
    monkeypatch.setattr(openai_compat, "BACKOFF", (0.0, 0.0, 0.0))
    calls = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429, headers={"retry-after": "0"}, content=b"slow down",
            )
        if calls == 2:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n'
                b"data: [DONE]\n"
            ),
        )

    provider = _provider(flaky, retries=3)
    deltas = asyncio.run(_consume(provider))
    assert calls == 3
    assert "".join(
        delta.text for delta in deltas if isinstance(delta, gt.TextDelta)
    ) == "ok"
    rendered = metrics.render()
    assert 'poly_model_retries_total{model="m",result="rate_limit"} 1' in rendered
    assert 'poly_model_retries_total{model="m",result="timeout"} 1' in rendered

    def always_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429, headers={"retry-after": "0"}, content=b"limited", request=request,
        )

    failing = _provider(always_429, retries=0)
    with pytest.raises(gt.ModelUnavailableError) as exc:
        asyncio.run(_consume(failing))
    assert exc.value.failure_kind == "rate_limit"

    _db_path, conn = _db(tmp_path)
    try:
        now = int(time.time())
        for turn_id, status, duration in (
            ("tu_ok", "completed", 1),
            ("tu_fail", "failed", 2),
        ):
            conn.execute(
                "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode,"
                " seq, created_at, updated_at, finished_at) VALUES"
                " ('default', ?, 'th_chaos', ?, 'act', 1, ?, ?, ?)",
                (turn_id, status, now - duration, now, now),
            )
        conn.commit()
        metrics.model_request(
            "m", "ok", 1.0, first_token_seconds=6.0,
        )
        report = slo.evaluate(conn, now=now)
        alerts = {item["alert"] for item in report["alerts"]}
        assert "PolyTurnErrorBudgetBurn" in alerts
        assert "PolyFirstTokenSlow" in alerts
    finally:
        conn.close()

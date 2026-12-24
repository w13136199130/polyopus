"""D-09: extraction job leases/checkpoints + candidate TTL."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.memory import atoms, extraction_jobs, extractor
from polyopus.domains.memory import service as memory_service
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator:
    c = m.connect(tmp_path / "memory_d09.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _raw_item() -> dict[str, object]:
    return {
        "event_id": "me_d09_raw_1",
        "thread_id": "th_d09",
        "turn_id": "tu_d09",
        "role": "user",
        "text": "记住我喜欢简洁的回答",
    }


def _failed_job(conn, *, model: str = "stub-model") -> dict[str, object]:
    job = extraction_jobs.record_failure(
        conn, "default", [_raw_item()], model=model,
        error_code="provider_error", error_detail="boom",
    )
    assert job is not None
    return job


def test_extraction_job_lease_renew_fence_and_reclaim(conn) -> None:
    job = _failed_job(conn)
    job_id = str(job["jobId"])
    assert job["attempts"] == 1

    claimed = extraction_jobs.mark_running(
        conn, "default", job_id, owner="w1", lease_seconds=60, now=1000,
    )
    assert claimed is not None
    assert claimed["status"] == "running"
    assert claimed["leaseOwner"] == "w1"
    assert claimed["leaseUntil"] == 1060
    assert extraction_jobs.lease_active(claimed, now=1001) is True

    # A live lease cannot be stolen or renamed by another owner.
    other = extraction_jobs.mark_running(
        conn, "default", job_id, owner="w2", lease_seconds=60, now=1010,
    )
    assert other is not None and other["leaseOwner"] == "w1"
    assert extraction_jobs.renew_lease(
        conn, "default", job_id, owner="w2", now=1020,
    ) is None
    renewed = extraction_jobs.renew_lease(
        conn, "default", job_id, owner="w1", lease_seconds=60, now=1020,
    )
    assert renewed is not None and renewed["leaseUntil"] == 1080

    # Checkpoint writes are fenced by owner and bounded in size.
    assert extraction_jobs.set_checkpoint(
        conn, "default", job_id, {"stage": "x"}, owner="w2", now=1030,
    ) is False
    assert extraction_jobs.set_checkpoint(
        conn, "default", job_id, {"stage": "extracted", "n": 2}, owner="w1",
        now=1030,
    ) is True
    assert extraction_jobs.get_job(conn, "default", job_id)["checkpoint"] == {
        "stage": "extracted", "n": 2,
    }
    assert extraction_jobs.set_checkpoint(
        conn, "default", job_id,
        {"blob": "x" * (extraction_jobs.MAX_CHECKPOINT_BYTES + 1)},
        owner="w1", now=1030,
    ) is False

    # After lease expiry another owner can claim; the old owner stays fenced.
    reclaimed = extraction_jobs.mark_running(
        conn, "default", job_id, owner="w2", lease_seconds=30, now=1081,
    )
    assert reclaimed is not None and reclaimed["leaseOwner"] == "w2"
    assert extraction_jobs.renew_lease(
        conn, "default", job_id, owner="w1", now=1082,
    ) is None
    assert extraction_jobs.reclaim_expired(conn, now=1200) == 1
    expired = extraction_jobs.get_job(conn, "default", job_id)
    assert expired is not None
    assert expired["status"] == "failed"
    assert expired["errorCode"] == "lease_expired"
    assert expired["leaseUntil"] == 0 and expired["leaseOwner"] == ""
    assert expired["attempts"] == 1  # reclaim itself is not a retry attempt


def test_candidate_ttl_stage_promote_and_expire(conn) -> None:
    now = int(time.time())
    cand = memory_service.Candidate(
        kind="fact", text="记住 D-09 候选 TTL",
        confidence=0.95, source="explicit_user_request", evidence={"x": 1},
    )
    ids = memory_service.stage_candidates(
        conn, "default", "agent:default", [cand],
    )
    assert len(ids) == 1
    row = conn.execute(
        "SELECT expires_at, status FROM memory_atoms WHERE atom_id = ?",
        (ids[0],),
    ).fetchone()
    assert row is not None
    assert int(row["expires_at"]) >= now + atoms.CANDIDATE_TTL_SECONDS - 5
    assert row["status"] == "candidate"

    # Expired candidates are retired before promotion and never become active.
    conn.execute(
        "UPDATE memory_atoms SET expires_at = ? WHERE atom_id = ?",
        (now - 1, ids[0]),
    )
    conn.commit()
    stats = memory_service.promote(conn, "default", "agent:default")
    assert stats["promoted"] == 0
    after = conn.execute(
        "SELECT status, valid_to FROM memory_atoms WHERE atom_id = ?",
        (ids[0],),
    ).fetchone()
    assert after is not None and after["status"] == "retired"
    assert int(after["valid_to"]) > 0
    assert memory_service.expire_candidates(conn, now=now) == 0


def test_retry_extraction_job_claims_lease_saves_checkpoint_and_clears_it(conn, monkeypatch) -> None:
    job = _failed_job(conn)
    job_id = str(job["jobId"])
    calls: list[str] = []

    async def fake_extract(*args, **kwargs):
        calls.append(str(kwargs.get("record_job")))
        return [memory_service.Candidate(
            kind="fact", text="记住重试后的候选",
            confidence=0.95, source="model_inferred", evidence={"model": "stub"},
        )]

    monkeypatch.setattr(extractor, "extract_with_model", fake_extract)
    done = asyncio.run(extractor.retry_extraction_job(conn, "default", job_id))
    assert done["status"] == "done"
    assert done["leaseUntil"] == 0 and done["leaseOwner"] == ""
    assert done["checkpoint"] == {"stage": "candidates_staged", "candidateCount": 1}
    assert calls == ["False"]  # retry owns job completion, not extract_with_model
    # A second retry is idempotent and does not call the model again.
    assert asyncio.run(extractor.retry_extraction_job(conn, "default", job_id))["status"] == "done"
    assert calls == ["False"]

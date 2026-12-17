"""P1-03: periodic workers coordinate via database leases."""

from __future__ import annotations

from pathlib import Path

from polyopus.platform.db import migrator as m
from polyopus.platform.db.worker_lease import hold, release, try_acquire

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_lease_excludes_second_owner_until_release(tmp_path: Path) -> None:
    db = tmp_path / "lease.db"
    conn1 = m.connect(db)
    conn2 = m.connect(db)
    m.apply(conn1, m.discover(MIGRATIONS))
    try:
        assert try_acquire(conn1, "memory_extract", "worker-1", ttl=60) is True
        assert try_acquire(conn2, "memory_extract", "worker-2", ttl=60) is False
        release(conn1, "memory_extract", "worker-1")
        assert try_acquire(conn2, "memory_extract", "worker-2", ttl=60) is True
    finally:
        conn1.close()
        conn2.close()


def test_expired_lease_can_be_taken_by_another_owner(tmp_path: Path) -> None:
    db = tmp_path / "lease2.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        assert try_acquire(conn, "backup_auto", "w1", ttl=10, now=100) is True
        assert try_acquire(conn, "backup_auto", "w2", ttl=10, now=105) is False
        assert try_acquire(conn, "backup_auto", "w2", ttl=10, now=111) is True
    finally:
        conn.close()


def test_hold_context_releases_on_exit(tmp_path: Path) -> None:
    db = tmp_path / "lease3.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        with hold(conn, "data_jobs", ttl=30, owner="a") as acquired:
            assert acquired is True
            assert try_acquire(conn, "data_jobs", "b", ttl=30) is False
        assert try_acquire(conn, "data_jobs", "b", ttl=30) is True
    finally:
        conn.close()

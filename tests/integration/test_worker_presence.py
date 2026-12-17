"""P1-03: embedded/standalone worker presence leases detect conflicts."""

from __future__ import annotations

import time
from pathlib import Path

from polyopus.platform.db import migrator as m
from polyopus.platform.db.worker_lease import is_active, try_acquire
from polyopus.workers.presence import start_presence

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_is_active_tracks_expiry_and_owner(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "presence.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        assert is_active(conn, "serve_embedded", now=100) is False
        assert try_acquire(conn, "serve_embedded", "owner-a", ttl=10, now=100)
        assert is_active(conn, "serve_embedded", now=105) is True
        assert is_active(conn, "serve_embedded", owner="owner-a", now=105) is False
        assert is_active(conn, "serve_embedded", now=111) is False
    finally:
        conn.close()


def test_presence_loop_acquires_and_releases(tmp_path: Path) -> None:
    db = tmp_path / "presence-loop.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    conn.close()
    stop = start_presence(lambda: db, "serve_embedded", interval=0.05)
    check = m.connect(db)
    try:
        deadline = time.time() + 3
        while time.time() < deadline and not is_active(check, "serve_embedded"):
            time.sleep(0.02)
        assert is_active(check, "serve_embedded") is True
        stop.set()
        deadline = time.time() + 3
        while time.time() < deadline and is_active(check, "serve_embedded"):
            time.sleep(0.02)
        assert is_active(check, "serve_embedded") is False
    finally:
        check.close()

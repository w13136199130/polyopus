"""P1-02: transaction helper, readonly connections, serialized concurrent writes."""

from __future__ import annotations

import concurrent.futures
import sqlite3
import time
from pathlib import Path

import pytest

from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.db.tx import transaction

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_transaction_commits_and_rolls_back(tmp_path: Path) -> None:
    db = tmp_path / "tx.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        with transaction(conn):
            conn.execute(
                "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                " status, created_at, updated_at) VALUES"
                " ('default', 'th_tx_1', 'u', 't', 'active', 1, 1)"
            )
        assert conn.execute(
            "SELECT count(*) FROM threads WHERE thread_id = 'th_tx_1'"
        ).fetchone()[0] == 1
        with pytest.raises(RuntimeError):
            with transaction(conn):
                conn.execute(
                    "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                    " status, created_at, updated_at) VALUES"
                    " ('default', 'th_tx_2', 'u', 't', 'active', 1, 1)"
                )
                raise RuntimeError("boom")
        assert conn.execute(
            "SELECT count(*) FROM threads WHERE thread_id = 'th_tx_2'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_transaction_nested_savepoint_rolls_back_inner_only(tmp_path: Path) -> None:
    db = tmp_path / "tx-nested.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        with transaction(conn):
            conn.execute(
                "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                " status, created_at, updated_at) VALUES"
                " ('default', 'th_outer', 'u', 't', 'active', 1, 1)"
            )
            with pytest.raises(ValueError):
                with transaction(conn):
                    conn.execute(
                        "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                        " status, created_at, updated_at) VALUES"
                        " ('default', 'th_inner', 'u', 't', 'active', 1, 1)"
                    )
                    raise ValueError("inner")
        count = conn.execute(
            "SELECT count(*) FROM threads WHERE thread_id IN ('th_outer', 'th_inner')"
        ).fetchone()[0]
        assert count == 1
    finally:
        conn.close()


def test_readonly_connection_rejects_writes(tmp_path: Path) -> None:
    db = tmp_path / "ro.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="x")
    conn.close()
    ro = m.connect_readonly(db)
    try:
        assert ro.execute("SELECT count(*) FROM users").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            ro.execute(
                "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                " status, created_at, updated_at) VALUES"
                " ('default', 'th_ro', 'u', 't', 'active', 1, 1)"
            )
    finally:
        ro.close()


def test_fifty_concurrent_writers_do_not_fail(tmp_path: Path) -> None:
    db = tmp_path / "concurrent.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    owner = ensure_admin(conn, password="x")
    conn.close()
    owner_id = str(owner["userId"]) if isinstance(owner, dict) else "admin"

    def write(index: int) -> None:
        local = m.connect(db)
        try:
            with transaction(local):
                local.execute(
                    "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                    " status, created_at, updated_at) VALUES"
                    " ('default', ?, ?, 't', 'active', ?, ?)",
                    (f"th_c_{index}", owner_id, int(time.time()), int(time.time())),
                )
        finally:
            local.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(write, range(50)))

    check = m.connect(db)
    try:
        assert check.execute("SELECT count(*) FROM threads").fetchone()[0] == 50
    finally:
        check.close()

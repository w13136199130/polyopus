"""LV1-04: injectable connector rate limiter and cross-process consistency."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from polyopus.domains.connectors.adapters import http as connector_http
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.security.rate_limit import (
    MemoryRateLimitStore,
    SqliteRateLimitStore,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _db(tmp_path: Path) -> tuple[Path, sqlite3.Connection]:
    path = tmp_path / "ratelimit.db"
    conn = m.connect(path)
    m.apply(conn, m.discover(MIGRATIONS))
    return path, conn


def test_default_memory_limiter_is_process_local_and_injectable() -> None:
    first = connector_http.RateLimiter(MemoryRateLimitStore())
    second = connector_http.RateLimiter(MemoryRateLimitStore())
    first.check("tenant:a", 1)
    with pytest.raises(AppError) as exc:
        first.check("tenant:a", 1)
    assert exc.value.code == "RATE_LIMITED"
    assert exc.value.details["reason"] == "connector_rate_limited"
    # A separate in-memory instance does not share state.
    second.check("tenant:a", 1)


def test_sqlite_store_is_shared_across_connections_and_refills(
    tmp_path: Path,
) -> None:
    path, conn = _db(tmp_path)
    now = [1000.0]
    store_a = SqliteRateLimitStore(conn, clock=lambda: now[0])
    limiter_a = connector_http.RateLimiter(store_a)
    limiter_a.check("shared:key", 1)

    other = m.connect(path)
    try:
        store_b = SqliteRateLimitStore(other, clock=lambda: now[0])
        with pytest.raises(AppError) as exc:
            connector_http.RateLimiter(store_b).check("shared:key", 1)
        assert exc.value.code == "RATE_LIMITED"
        assert exc.value.retry_after >= 1

        # One token refills 60s after the previous hit for limit=1/min.
        now[0] += 61.0
        connector_http.RateLimiter(store_b).check("shared:key", 1)
    finally:
        other.close()
        conn.close()


def test_sqlite_store_is_consistent_across_worker_processes(
    tmp_path: Path,
) -> None:
    path, conn = _db(tmp_path)
    try:
        script = f"""
from pathlib import Path
from polyopus.domains.connectors.adapters import http as connector_http
from polyopus.platform.db import migrator as m
from polyopus.platform.security.rate_limit import SqliteRateLimitStore

conn = m.connect(Path({str(path)!r}))
try:
    limiter = connector_http.RateLimiter(
        SqliteRateLimitStore(conn, clock=lambda: 2000.0)
    )
    limiter.check("proc:key", 1)
    print("allowed")
finally:
    conn.close()
"""
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]
            ),
        }
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        assert "allowed" in proc.stdout

        parent_limiter = connector_http.RateLimiter(
            SqliteRateLimitStore(conn, clock=lambda: 2000.0)
        )
        with pytest.raises(AppError) as exc:
            parent_limiter.check("proc:key", 1)
        assert exc.value.code == "RATE_LIMITED"
    finally:
        conn.close()


def test_check_rate_limit_uses_shared_store_when_connection_given(
    tmp_path: Path,
) -> None:
    path, conn = _db(tmp_path)
    other = m.connect(path)
    try:
        connector_http.check_rate_limit(conn, "tool:default:ci", 1)
        with pytest.raises(AppError) as exc:
            connector_http.check_rate_limit(other, "tool:default:ci", 1)
        assert exc.value.code == "RATE_LIMITED"
    finally:
        other.close()
        conn.close()

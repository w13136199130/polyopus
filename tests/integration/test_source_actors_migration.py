"""P2-11: source_actors migration backs external actor quota resolution."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from polyopus.domains.usage.quota import subject_for_actor
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_source_actors_migration_and_quota_subject_resolution(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "actors.db")
    try:
        m.apply(conn, m.discover(MIGRATIONS))
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "source_actors" in tables
        indexes = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert {"idx_actor_link", "idx_actor_status"} <= indexes

        created, _ = ensure_admin(conn, password="p")
        assert created
        user = conn.execute(
            "SELECT user_id, tenant_id FROM users WHERE username = 'admin'"
        ).fetchone()
        assert user is not None
        now = int(time.time())
        conn.execute(
            "INSERT INTO source_actors ("
            "actor_id, tenant_id, source_kind, external_id, display_name, kind,"
            " linked_user_id, status, metadata_json, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "actor_ext_1",
                str(user["tenant_id"]),
                "feishu",
                "ou_123",
                "External User",
                "human",
                str(user["user_id"]),
                "active",
                "{}",
                now,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO source_actors ("
            "actor_id, tenant_id, source_kind, external_id, display_name, kind,"
            " linked_user_id, status, metadata_json, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "actor_ext_2",
                str(user["tenant_id"]),
                "webhook",
                "hook_123",
                "Unlinked",
                "bot",
                None,
                "active",
                "{}",
                now,
                now,
            ),
        )

        assert subject_for_actor(
            conn, tenant_id=str(user["tenant_id"]), actor_id="actor_ext_1"
        ) == str(user["user_id"])
        assert subject_for_actor(
            conn, tenant_id=str(user["tenant_id"]), actor_id="actor_ext_2"
        ) is None

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO source_actors ("
                "actor_id, tenant_id, source_kind, external_id, kind, status,"
                " created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("actor_ext_3", str(user["tenant_id"]), "feishu", "ou_123",
                 "human", "active", now, now),
            )
    finally:
        conn.close()

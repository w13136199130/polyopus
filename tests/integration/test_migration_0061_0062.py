"""P0 upgrade rehearsal: 0061 rebuilds quota_limits without data loss."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from polyopus.domains.usage import quota
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


def _old_db(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "upgrade.db")
    mods = m.discover(MIGRATIONS)
    m.apply(conn, [item for item in mods if item.version <= 60])
    now = int(time.time())
    conn.execute(
        "INSERT INTO quota_limits (quota_id, tenant_id, scope, scope_id,"
        " metric, limit_value, window, updated_at)"
        " VALUES ('ql_old', ?, 'user', 'us_old', 'requests', 5, 'day', ?)",
        (TENANT, now),
    )
    conn.execute(
        "INSERT INTO subagents (tenant_id, agent_id, subagent_id, name,"
        " description, instructions, source, catalog_id, enabled,"
        " created_at, updated_at)"
        " VALUES (?, 'ag_old', 'reviewer', '旧审查员', '旧定义', '旧指令',"
        " 'catalog', 'code-reviewer', 1, ?, ?)",
        (TENANT, now, now),
    )
    conn.commit()
    return conn


def test_0061_preserves_old_quota_rows_and_adds_subject(tmp_path: Path) -> None:
    conn = _old_db(tmp_path)
    try:
        mods = m.discover(MIGRATIONS)
        applied = m.apply(conn, [item for item in mods if item.version > 60])
        assert [item.version for item in applied] == [
 61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127, 128, 129, 130, 131, 132, 133, 134, 135, 136,
        ]

        row = conn.execute(
            "SELECT quota_id, scope, scope_id, subject_id, limit_value"
            " FROM quota_limits WHERE quota_id = 'ql_old'",
        ).fetchone()
        assert row is not None
        assert tuple(row) == ("ql_old", "user", "us_old", "", 5)

        # New unique key is (scope, scope_id, subject, metric, window).
        quota.set_limit(
            conn, tenant_id=TENANT, scope="user_agent", scope_id="ag_old",
            subject_id="us_a", metric="requests", limit_value=0, window="day",
        )
        quota.set_limit(
            conn, tenant_id=TENANT, scope="user_agent", scope_id="ag_old",
            subject_id="us_b", metric="requests", limit_value=2, window="day",
        )
        quota.set_limit(
            conn, tenant_id=TENANT, scope="user_agent", scope_id="ag_old",
            subject_id="us_a", metric="requests", limit_value=1, window="day",
        )
        rows = conn.execute(
            "SELECT subject_id, limit_value FROM quota_limits"
            " WHERE scope = 'user_agent' ORDER BY subject_id",
        ).fetchall()
        assert [tuple(item) for item in rows] == [("us_a", 1), ("us_b", 2)]

        # Existing catalog row gets the new columns; provenance is unknown
        # until an explicit upgrade, so both stay NULL.
        sub = conn.execute(
            "SELECT catalog_version, content_hash FROM subagents"
            " WHERE agent_id = 'ag_old' AND subagent_id = 'reviewer'",
        ).fetchone()
        assert sub is not None and tuple(sub) == (None, None)
        indexes = {
            str(item[1]) for item in conn.execute(
                "PRAGMA index_list(subagents)",
            ).fetchall()
        }
        assert "idx_subagents_catalog" in indexes
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()

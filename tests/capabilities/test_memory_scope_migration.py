"""CAP-20a: memory atoms get an owner; un-attributable rows are archived."""

from __future__ import annotations

import json
import time
from pathlib import Path

from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


def _atom(
    conn, atom_id: str, *, agent_id: str, evidence: dict[str, object],
) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO memory_atoms"
        " (atom_id, tenant_id, agent_id, kind, text, confidence, status,"
        "  source, evidence_json, created_at, updated_at)"
        " VALUES (?, ?, ?, 'fact', ?, 0.9, 'active', 'explicit_user', ?, ?, ?)",
        (atom_id, TENANT, agent_id, f"memory {atom_id}",
         json.dumps(evidence), now, now),
    )


def test_migration_attributes_and_archives_legacy_atoms(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "memory.db")
    all_migrations = m.discover(MIGRATIONS)
    m.apply(conn, [item for item in all_migrations if item.version <= 59])

    now = int(time.time())
    conn.execute(
        "INSERT INTO threads"
        " (tenant_id, thread_id, owner_id, title, status, created_at, updated_at)"
        " VALUES (?, 'th_owner', 'us_1', 'owned', 'active', ?, ?)",
        (TENANT, now, now),
    )
    conn.execute(
        "INSERT INTO threads"
        " (tenant_id, thread_id, owner_id, title, status, created_at, updated_at)"
        " VALUES (?, 'th_system', 'system', 'system', 'active', ?, ?)",
        (TENANT, now, now),
    )
    _atom(conn, "ma_owned", agent_id="ag_1",
          evidence={"thread_id": "th_owner"})
    _atom(conn, "ma_orphan", agent_id="ag_1", evidence={})
    _atom(conn, "ma_star", agent_id="*",
          evidence={"thread_id": "th_owner"})
    _atom(conn, "ma_system", agent_id="ag_1",
          evidence={"thread_id": "th_system"})
    conn.commit()

    m.apply(conn, [item for item in all_migrations if item.version == 60])

    rows = {
        str(row["atom_id"]): row
        for row in conn.execute("SELECT * FROM memory_atoms").fetchall()
    }
    assert set(rows) == {"ma_owned"}
    assert str(rows["ma_owned"]["owner_id"]) == "us_1"
    assert str(rows["ma_owned"]["scope"]) == "user"

    backup = {
        str(row["atom_id"]): row
        for row in conn.execute(
            "SELECT * FROM memory_atoms_legacy_backup",
        ).fetchall()
    }
    assert set(backup) == {"ma_orphan", "ma_star", "ma_system"}

    columns = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(memory_atoms)").fetchall()
    }
    assert {"owner_id", "scope"} <= columns
    conn.close()


def test_fresh_schema_has_owner_columns(capability_world) -> None:
    columns = {
        str(row[1])
        for row in capability_world.conn.execute(
            "PRAGMA table_info(memory_atoms)",
        ).fetchall()
    }
    assert {"owner_id", "scope"} <= columns

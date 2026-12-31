"""Session approval policy must mean the same thing for a parent and its children."""

from __future__ import annotations

from pathlib import Path

from polyopus.platform.db import migrator as m
from polyopus.workers.delegation_child import _child_gate
from polyopus.workers.engine_common import EngineConfig

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class _Access:
    def enabled(self, _tool_key: str) -> bool:
        return True


def _effect(tmp_path: Path, policy: str) -> str:
    conn = m.connect(tmp_path / "child-approval.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        return _child_gate(
            conn,
            tenant_id="default",
            parent_agent_id=None,
            session={"approvalPolicy": policy},
            ticket_id=None,
            cfg=EngineConfig(workspace=tmp_path),
            internal="memory.save",
            args={"content": "记住这条偏好"},
            workspace=tmp_path,
            tool_access=_Access(),
        ).effect
    finally:
        conn.close()


def test_child_auto_policy_relaxes_all_child_asks_like_parent(tmp_path: Path) -> None:
    assert _effect(tmp_path, "ask") == "ask"
    assert _effect(tmp_path, "auto") == "allow"

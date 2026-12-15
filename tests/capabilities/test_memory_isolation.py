"""CAP-20b: memory reads and writes are scoped to the owning user."""

from __future__ import annotations

from polyopus.domains.memory import api as memory_api
from polyopus.domains.memory import service as memory

TENANT = "default"


def _atom(world, owner: str, text: str, *, scope: str = "user") -> str:
    atom = memory_api.create_atom(
        world.conn, TENANT, kind="preference", text=text,
        agent_id=world.experts["published"], owner_id=owner, scope=scope,
    )
    return str(atom["id"])


def _recall_ids(world, owner: str, query: str) -> set[str]:
    return {
        item["atomId"]
        for item in memory.recall(
            world.conn, TENANT, world.experts["published"], query,
            owner_id=owner,
        )
    }


def test_recall_never_crosses_users(capability_world) -> None:
    world = capability_world
    a = _atom(world, world.admin_id, "我喜欢简洁的回答")
    b = _atom(world, world.member_id, "我喜欢详细的回答")
    shared = _atom(world, "", "团队喜欢简洁回答", scope="expert")

    admin_ids = _recall_ids(world, world.admin_id, "回答")
    member_ids = _recall_ids(world, world.member_id, "回答")

    assert a in admin_ids
    assert b not in admin_ids
    assert b in member_ids
    assert a not in member_ids
    assert shared not in admin_ids
    assert shared not in member_ids


def test_duplicate_detection_is_owner_scoped(capability_world) -> None:
    world = capability_world
    candidate = memory.Candidate(
        kind="preference", text="请用中文回答", confidence=0.95,
        source="explicit_user_request", evidence={},
    )
    for owner in (world.admin_id, world.member_id):
        memory.stage_candidates(
            world.conn, TENANT, world.experts["published"],
            [candidate], owner_id=owner,
        )
        memory.promote(
            world.conn, TENANT, world.experts["published"], owner_id=owner,
        )

    rows = world.conn.execute(
        "SELECT owner_id, status FROM memory_atoms"
        " WHERE text = '请用中文回答'",
    ).fetchall()
    assert {(str(row["owner_id"]), str(row["status"])) for row in rows} == {
        (world.admin_id, "active"),
        (world.member_id, "active"),
    }


def test_api_list_and_summary_are_owner_scoped(capability_world) -> None:
    world = capability_world
    a = _atom(world, world.admin_id, "我的部署区域是华东")
    b = _atom(world, world.member_id, "我的部署区域是华北")

    items, _ = memory_api.list_atoms(
        world.conn, TENANT, agent_id=world.experts["published"],
        owner_id=world.admin_id,
    )
    ids = {str(item["id"]) for item in items}
    assert a in ids
    assert b not in ids

    admin_summary = memory_api.summary(
        world.conn, TENANT, agent_id=world.experts["published"],
        owner_id=world.admin_id,
    )
    member_summary = memory_api.summary(
        world.conn, TENANT, agent_id=world.experts["published"],
        owner_id=world.member_id,
    )
    assert admin_summary["total"] == 1
    assert member_summary["total"] == 1

# T-CAP-EXP-06

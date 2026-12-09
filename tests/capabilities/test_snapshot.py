"""CAP-10: pinned threads load the frozen manifest; drafts/missing fall back."""

from __future__ import annotations

import json

from polyopus.domains.capabilities.snapshot import load_snapshot, snapshot_provenance
from polyopus.domains.conversations import service as conversations

TENANT = "default"


def test_published_thread_loads_the_snapshot(capability_world) -> None:
    world = capability_world
    snapshot = load_snapshot(
        world.conn, tenant_id=TENANT, thread_id=world.threads["ui"],
    )
    assert snapshot.source == "snapshot"
    assert snapshot.version_id is not None
    assert snapshot.model == "fake"
    assert snapshot.tools is not None and "fs.read" in snapshot.tools
    assert snapshot.subagents == frozenset({"general-purpose"})
    assert snapshot.subagent_specs is not None
    assert "instructions" in snapshot.subagent_specs["general-purpose"]
    assert snapshot.frozen is True


def test_draft_thread_has_no_snapshot_and_is_not_an_alert(capability_world) -> None:
    world = capability_world
    thread = conversations.create_thread(
        world.conn, tenant_id=TENANT, owner_id=world.member_id,
        title="草稿会话", agent_id=world.experts["draft"],
    )
    snapshot = load_snapshot(
        world.conn, tenant_id=TENANT, thread_id=thread.thread_id,
    )
    assert snapshot.source == "draft"
    assert snapshot.manifest is None
    assert snapshot.tools is None


def test_corrupt_snapshot_falls_back_as_missing(capability_world) -> None:
    world = capability_world
    thread = conversations.get_thread(
        world.conn, tenant_id=TENANT, owner_id=world.member_id,
        thread_id=world.threads["ui"],
    )
    world.conn.execute(
        "UPDATE agent_versions SET capabilities_json = ? WHERE id = ?",
        ("{broken", int(str(thread.agent_version_id))),
    )
    world.conn.commit()

    snapshot = load_snapshot(
        world.conn, tenant_id=TENANT, thread_id=world.threads["ui"],
    )
    assert snapshot.source == "missing"
    assert snapshot.manifest is None


def test_disabled_flag_returns_no_snapshot(capability_world) -> None:
    world = capability_world
    snapshot = load_snapshot(
        world.conn, tenant_id=TENANT, thread_id=world.threads["ui"],
        enabled=False,
    )
    assert snapshot.source == "disabled"
    assert snapshot.version_id is not None
    assert snapshot.model is None


def test_unknown_thread_is_missing(capability_world) -> None:
    snapshot = load_snapshot(
        capability_world.conn, tenant_id=TENANT, thread_id="th_missing",
    )
    assert snapshot.source == "missing"
    assert snapshot_provenance(snapshot) == {
        "source": "missing", "versionId": "",
    }


def test_manifest_is_stored_as_valid_json(capability_world) -> None:
    world = capability_world
    thread = conversations.get_thread(
        world.conn, tenant_id=TENANT, owner_id=world.member_id,
        thread_id=world.threads["ui"],
    )
    row = world.conn.execute(
        "SELECT capabilities_json FROM agent_versions WHERE id = ?",
        (int(str(thread.agent_version_id)),),
    ).fetchone()
    assert row is not None
    parsed = json.loads(str(row[0]))
    assert parsed["version"] == 1

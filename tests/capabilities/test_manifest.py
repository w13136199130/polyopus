"""CAP-08: canonical manifest, deterministic hash, version column."""

from __future__ import annotations

from polyopus.domains.capabilities.manifest import (
    MANIFEST_VERSION,
    build_manifest,
    canonical_json,
    capabilities_hash,
    manifest_from_text,
    manifest_hash,
    validate_against_registry,
    validate_manifest,
)
from polyopus.domains.capabilities.resolver import resolve_capabilities

TENANT = "default"


def _manifest(capability_world) -> dict[str, object]:
    resolved = resolve_capabilities(
        capability_world.conn,
        tenant_id=TENANT,
        agent_id=capability_world.experts["published"],
        workspace_root=capability_world.workspace,
    )
    return build_manifest(resolved)


def test_canonical_json_is_key_order_independent() -> None:
    left = {"b": [1], "a": {"y": 2, "x": 1}}
    right = {"a": {"x": 1, "y": 2}, "b": [1]}
    assert canonical_json(left) == canonical_json(right)
    assert canonical_json(left) == '{"a":{"x":1,"y":2},"b":[1]}'


def test_build_manifest_is_complete_and_valid(capability_world) -> None:
    manifest = _manifest(capability_world)
    assert manifest["version"] == MANIFEST_VERSION
    assert manifest["model"] == "fake"
    assert len(str(manifest["promptHash"])) == 64
    assert "fs.read" in manifest["tools"]
    assert manifest["subagents"] == ["general-purpose"]
    assert validate_manifest(manifest) == ()
    assert validate_against_registry(manifest) == ()


def test_hash_ignores_provenance(capability_world) -> None:
    manifest = _manifest(capability_world)
    expert = {**manifest, "provenance": {"tools": "expert"}}
    session = {**manifest, "provenance": {"tools": "session"}}
    assert capabilities_hash(expert) == capabilities_hash(session)


def test_hash_changes_when_a_choice_changes(capability_world) -> None:
    manifest = _manifest(capability_world)
    changed = {**manifest, "tools": ["fs.read"]}
    assert capabilities_hash(changed) != capabilities_hash(manifest)


def test_stored_text_round_trips(capability_world) -> None:
    manifest = _manifest(capability_world)
    stored = canonical_json(manifest)
    assert manifest_from_text(stored) == manifest
    assert manifest_hash(stored) == capabilities_hash(manifest)
    assert manifest_hash(None) is None
    assert manifest_hash("{not json") is None


def test_validate_manifest_rejects_unknown_keys(capability_world) -> None:
    manifest = _manifest(capability_world)
    problems = validate_manifest({**manifest, "bogus": 1})
    assert problems == ("unknown keys: bogus",)


def test_validate_against_registry_requires_every_capability(
    capability_world,
) -> None:
    manifest = _manifest(capability_world)
    missing = {key: value for key, value in manifest.items() if key != "channels"}
    assert validate_against_registry(missing) == ("channels",)


def test_migration_adds_the_capabilities_column(capability_world) -> None:
    columns = {
        str(row[1])
        for row in capability_world.conn.execute(
            "PRAGMA table_info(agent_versions)",
        ).fetchall()
    }
    assert "capabilities_json" in columns

"""CAP-01: capability registry metadata is stable and complete."""

from __future__ import annotations

import json

import pytest

from polyopus.domains.capabilities import registry

EXPECTED = (
    "prompt",
    "model",
    "skills",
    "tools",
    "connectors",
    "knowledge",
    "subagents",
    "channels",
    "memory",
)


def test_registry_has_one_spec_per_capability() -> None:
    assert registry.keys() == EXPECTED
    assert tuple(spec.key for spec in registry.SPECS) == EXPECTED


def test_layers_are_explicit() -> None:
    assert registry.get("tools").layer == "expert"
    assert registry.get("tools").snapshot is True
    assert registry.get("prompt").sensitive is True
    assert registry.get("model").sensitive is False


def test_session_overrides_are_limited_to_selection() -> None:
    assert registry.session_overridable_keys() == (
        "model",
        "connectors",
        "knowledge",
        "subagents",
    )


def test_every_capability_is_snapshotted() -> None:
    assert registry.snapshot_keys() == EXPECTED


def test_unknown_key_raises_typed_error() -> None:
    with pytest.raises(registry.UnknownCapability) as raised:
        registry.get("nope")
    assert raised.value.key == "nope"
    assert isinstance(raised.value, KeyError)


def test_validate_keys_reports_unknown_sorted() -> None:
    assert registry.validate_keys({"tools": [], "bogus": 1, "another": 2}) == (
        "another",
        "bogus",
    )
    assert registry.validate_keys({"tools": []}) == ()


def test_manifest_template_is_complete_and_fresh() -> None:
    template = registry.manifest_template()
    assert tuple(template) == EXPECTED
    assert template["memory"] == {"enabled": True, "scope": "user"}
    assert template["model"] is None
    assert template["tools"] == ()

    first = registry.manifest_template()
    memory = first["memory"]
    assert isinstance(memory, dict)
    memory["scope"] = "tenant"
    assert registry.manifest_template()["memory"] == {
        "enabled": True,
        "scope": "user",
    }


def test_manifest_template_is_json_serializable() -> None:
    json.dumps(registry.manifest_template(), ensure_ascii=False)

"""CAP-08: canonical capability manifest and hash.

The manifest is what a published expert version freezes. It contains the
*choices* (ids, switches, hashes), never the external content itself, so the
row stays small and no prompt text is copied into `agent_versions`.

Canonicalisation is intentionally boring: sorted keys, no whitespace,
UTF-8. `provenance` is stored for explain/UI but excluded from the hash — it
is a derived label, not a capability decision.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, cast

from polyopus.domains.capabilities import registry
from polyopus.domains.capabilities.resolver import EffectiveCapabilities

MANIFEST_VERSION = 1
HASH_EXCLUDED = frozenset({"provenance"})

_KNOWN_KEYS = frozenset({
    "version", "model", "promptHash", "skills", "tools", "connectors",
    "knowledge", "subagents", "subagentSpecs", "channels", "memory",
    "provenance",
})


def canonical_json(payload: Mapping[str, object]) -> str:
    """Stable JSON used for hashing and storage."""
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )


def capabilities_hash(manifest: Mapping[str, object]) -> str:
    payload = {
        key: value for key, value in manifest.items()
        if key not in HASH_EXCLUDED
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def build_manifest(resolved: EffectiveCapabilities) -> dict[str, object]:
    """Project a resolved capability set into the frozen manifest shape."""
    return {
        "version": MANIFEST_VERSION,
        "model": resolved.model,
        "promptHash": resolved.prompt_hash,
        "skills": list(resolved.skills),
        "tools": list(resolved.tools),
        "connectors": list(resolved.connectors),
        "knowledge": list(resolved.knowledge),
        "subagents": list(resolved.subagents),
        "subagentSpecs": {
            key: dict(value) for key, value in resolved.subagent_specs.items()
        },
        "channels": list(resolved.channels),
        "memory": dict(resolved.memory),
        "provenance": dict(resolved.provenance),
    }


def manifest_from_text(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else None


def manifest_hash(text: str | None) -> str | None:
    """Hash of a stored `capabilities_json`; None when absent/corrupt."""
    manifest = manifest_from_text(text)
    return capabilities_hash(manifest) if manifest is not None else None


def validate_manifest(manifest: Mapping[str, object]) -> tuple[str, ...]:
    """Problems that must block publish; empty means valid.

    Unknown keys and wrong container types are caught here so a corrupt
    draft can never become a published capability snapshot.
    """
    problems: list[str] = []
    unknown = sorted(set(manifest) - _KNOWN_KEYS)
    if unknown:
        problems.append(f"unknown keys: {', '.join(unknown)}")
    if not isinstance(manifest.get("version"), int):
        problems.append("version must be an int")
    for key in ("skills", "tools", "connectors", "knowledge",
                "subagents", "channels"):
        value = manifest.get(key)
        if not isinstance(value, (list, tuple)):
            problems.append(f"{key} must be a list")
        elif not all(isinstance(item, str) for item in value):
            problems.append(f"{key} must contain strings")
    if manifest.get("model") is not None and not isinstance(
        manifest.get("model"), str
    ):
        problems.append("model must be a string or null")
    if not isinstance(manifest.get("promptHash"), str):
        problems.append("promptHash must be a string")
    specs = manifest.get("subagentSpecs", {})
    if not isinstance(specs, Mapping):
        problems.append("subagentSpecs must be an object")
    elif not all(isinstance(spec, Mapping) for spec in specs.values()):
        problems.append("subagentSpecs values must be objects")
    if not isinstance(manifest.get("memory"), Mapping):
        problems.append("memory must be an object")
    if not isinstance(manifest.get("provenance"), Mapping):
        problems.append("provenance must be an object")
    return tuple(problems)


def validate_against_registry(manifest: Mapping[str, object]) -> tuple[str, ...]:
    """The manifest must mention every registry capability at least once.

    Missing keys are allowed only for `provenance`; all nine capability keys
    must be present so a future resolver addition cannot silently disappear
    from published versions.
    """
    required = set(registry.keys()) - {"prompt"}
    required.add("promptHash")
    return tuple(sorted(required - set(manifest)))


def _values(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if value is None:
        return []
    return [str(value)]


def manifest_diff(
    old: Mapping[str, object], new: Mapping[str, object],
) -> tuple[dict[str, object], ...]:
    """Human-readable publish diff; list keys report missing/extra ids."""
    diffs: list[dict[str, object]] = []
    for key in ("model", "promptHash", "skills", "tools", "connectors",
                "knowledge", "subagents", "subagentSpecs", "channels", "memory"):
        before = old.get(key)
        after = new.get(key)
        if key in ("memory", "subagentSpecs"):
            left = dict(before) if isinstance(before, Mapping) else {}
            right = dict(after) if isinstance(after, Mapping) else {}
            if left != right:
                diffs.append({
                    "key": key, "kind": "changed",
                    "old": [canonical_json(left)],
                    "new": [canonical_json(right)],
                })
            continue
        if isinstance(before, (list, tuple)) or isinstance(after, (list, tuple)):
            left_set = set(_values(before))
            right_set = set(_values(after))
            missing = sorted(left_set - right_set)
            extra = sorted(right_set - left_set)
            if missing:
                diffs.append({
                    "key": key, "kind": "missing",
                    "old": missing, "new": [],
                })
            if extra:
                diffs.append({
                    "key": key, "kind": "extra",
                    "old": [], "new": extra,
                })
        elif before != after:
            diffs.append({
                "key": key, "kind": "changed",
                "old": _values(before), "new": _values(after),
            })
    return tuple(diffs)


__all__ = [
    "HASH_EXCLUDED",
    "MANIFEST_VERSION",
    "build_manifest",
    "canonical_json",
    "capabilities_hash",
    "manifest_diff",
    "manifest_from_text",
    "manifest_hash",
    "validate_against_registry",
    "validate_manifest",
]

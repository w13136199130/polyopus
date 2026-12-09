"""Capability registry (docs/53 CAP-01)."""

from __future__ import annotations

from polyopus.domains.capabilities.registry import (
    SPECS,
    CapabilitySpec,
    Layer,
    UnknownCapability,
    get,
    keys,
    manifest_template,
    session_overridable_keys,
    snapshot_keys,
    validate_keys,
)

__all__ = [
    "SPECS",
    "CapabilitySpec",
    "Layer",
    "UnknownCapability",
    "get",
    "keys",
    "manifest_template",
    "session_overridable_keys",
    "snapshot_keys",
    "validate_keys",
]

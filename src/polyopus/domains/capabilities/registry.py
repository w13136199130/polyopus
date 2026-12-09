"""Capability registry: the single metadata table for the resolver.

This module stores *metadata only*. Values live where they are authored:

- catalog: tenant-level rows/files (tools, skill packs, connectors, ...),
- expert: the published capability manifest (``agent_versions``),
- session: a conversation's explicit overrides (``threads.settings_json``).

The registry is intentionally boring so that ``docs/53`` CAP-01 can answer
"which layer owns this capability, can a session override it, and must it be
frozen at publish?" without reading six services.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

Layer = Literal["catalog", "expert", "session"]


class UnknownCapability(KeyError):
    """Raised when a capability key is not registered."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    key: str
    label: str
    layer: Layer
    session_overridable: bool
    snapshot: bool
    default_factory: Callable[[], object]
    sensitive: bool = False

    def default(self) -> object:
        """A fresh default value (mutable defaults never leak between callers)."""
        return self.default_factory()


def _empty_tuple() -> tuple[object, ...]:
    return ()


def _default_memory() -> dict[str, object]:
    return {"enabled": True, "scope": "user"}


SPECS: Final[tuple[CapabilitySpec, ...]] = (
    CapabilitySpec(
        key="prompt",
        label="提示词与人格",
        layer="expert",
        session_overridable=False,
        snapshot=True,
        default_factory=lambda: "",
        sensitive=True,
    ),
    CapabilitySpec(
        key="model",
        label="模型",
        layer="expert",
        session_overridable=True,
        snapshot=True,
        default_factory=lambda: None,
    ),
    CapabilitySpec(
        key="skills",
        label="技能",
        layer="expert",
        session_overridable=False,
        snapshot=True,
        default_factory=_empty_tuple,
    ),
    CapabilitySpec(
        key="tools",
        label="工具",
        layer="expert",
        session_overridable=False,
        snapshot=True,
        default_factory=_empty_tuple,
    ),
    CapabilitySpec(
        key="connectors",
        label="连接器/MCP",
        layer="expert",
        session_overridable=True,
        snapshot=True,
        default_factory=_empty_tuple,
    ),
    CapabilitySpec(
        key="knowledge",
        label="知识库",
        layer="expert",
        session_overridable=True,
        snapshot=True,
        default_factory=_empty_tuple,
    ),
    CapabilitySpec(
        key="subagents",
        label="子智能体",
        layer="expert",
        session_overridable=True,
        snapshot=True,
        default_factory=_empty_tuple,
    ),
    CapabilitySpec(
        key="channels",
        label="通道",
        layer="expert",
        session_overridable=False,
        snapshot=True,
        default_factory=_empty_tuple,
    ),
    CapabilitySpec(
        key="memory",
        label="记忆",
        layer="expert",
        session_overridable=False,
        snapshot=True,
        default_factory=_default_memory,
    ),
)

_BY_KEY: Final[Mapping[str, CapabilitySpec]] = MappingProxyType({spec.key: spec for spec in SPECS})


def keys() -> tuple[str, ...]:
    """Registered capability keys in manifest order."""
    return tuple(spec.key for spec in SPECS)


def get(key: str) -> CapabilitySpec:
    try:
        return _BY_KEY[key]
    except KeyError:
        raise UnknownCapability(key) from None


def validate_keys(payload: Mapping[str, object]) -> tuple[str, ...]:
    """Unknown keys in ``payload``, sorted; empty means the payload is known."""
    return tuple(sorted(set(payload) - set(_BY_KEY)))


def manifest_template() -> dict[str, object]:
    """A new manifest with every capability at its default value."""
    return {spec.key: spec.default() for spec in SPECS}


def session_overridable_keys() -> tuple[str, ...]:
    return tuple(spec.key for spec in SPECS if spec.session_overridable)


def snapshot_keys() -> tuple[str, ...]:
    return tuple(spec.key for spec in SPECS if spec.snapshot)


__all__ = [
    "CapabilitySpec",
    "Layer",
    "SPECS",
    "UnknownCapability",
    "get",
    "keys",
    "manifest_template",
    "session_overridable_keys",
    "snapshot_keys",
    "validate_keys",
]

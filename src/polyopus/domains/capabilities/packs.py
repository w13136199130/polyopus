"""P1-10: declarative vertical capability packs.

Vertical features declare their triggers, tools, jobs, permissions and UI
cards once.  The kernel only exposes generic tool registration; it never
knows a vertical by name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from polyopus.platform.errors import AppError


@dataclass(frozen=True, slots=True)
class CapabilityPack:
    id: str
    title: str
    description: str = ""
    triggers: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    jobs: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    ui: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "triggers": list(self.triggers),
            "tools": list(self.tools),
            "jobs": list(self.jobs),
            "permissions": list(self.permissions),
            "ui": list(self.ui),
        }


_PACKS: dict[str, CapabilityPack] = {}


def register(pack: CapabilityPack) -> CapabilityPack:
    clean = str(pack.id or "").strip()
    if not clean or clean != pack.id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "capabilityPack.id"},
        )
    existing = _PACKS.get(clean)
    if existing is not None and existing != pack:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "capabilityPack.id", "reason": "duplicate"},
        )
    _PACKS[clean] = pack
    return pack


def get(pack_id: str) -> CapabilityPack | None:
    return _PACKS.get(str(pack_id or ""))


def list_packs() -> tuple[CapabilityPack, ...]:
    return tuple(_PACKS[key] for key in sorted(_PACKS))


def for_tool(tool_key: str) -> tuple[CapabilityPack, ...]:
    return tuple(
        pack for pack in list_packs() if str(tool_key) in pack.tools
    )


def for_job(queue: str) -> tuple[CapabilityPack, ...]:
    return tuple(
        pack for pack in list_packs() if str(queue) in pack.jobs
    )


__all__ = [
    "CapabilityPack",
    "for_job",
    "for_tool",
    "get",
    "list_packs",
    "register",
]

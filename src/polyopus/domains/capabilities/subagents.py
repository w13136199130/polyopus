"""CAP-15a: the capability profile a subagent may use.

The profile is a *ceiling*: the child effective set is always the intersection
with the parent's snapshot. No profile means the safe default (read-only
tools, inherited skills/knowledge); writes must be granted explicitly.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from polyopus.domains.tools.service import READ_ONLY_TOOLS

MemoryScope = Literal["parent", "user"]
DEFAULT_CHILD_TOOLS = frozenset(READ_ONLY_TOOLS)
MAX_ITEMS = 50


@dataclass(frozen=True, slots=True)
class SubagentCapabilityProfile:
    # None means "use the default/ceiling"; a tuple is an explicit allowlist.
    tools: tuple[str, ...] | None = None
    skills: tuple[str, ...] | None = None
    knowledge: tuple[str, ...] | None = None
    memory_scope: MemoryScope = "parent"

    def to_dict(self) -> dict[str, object]:
        return {
            "tools": list(self.tools) if self.tools is not None else None,
            "skills": list(self.skills) if self.skills is not None else None,
            "knowledge": (
                list(self.knowledge) if self.knowledge is not None else None
            ),
            "memoryScope": self.memory_scope,
        }


def _ids(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            text = item.strip()
            if text not in out:
                out.append(text)
    return tuple(out[:MAX_ITEMS])


def parse_profile(raw: object) -> SubagentCapabilityProfile:
    """Decode `capabilities_json`; corrupt/absent rows get the safe default."""
    data: object = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError:
            data = {}
    if not isinstance(data, Mapping):
        data = {}
    scope = str(data.get("memoryScope") or "parent")
    if scope not in ("parent", "user"):
        scope = "parent"
    return SubagentCapabilityProfile(
        tools=_ids(data.get("tools")),
        skills=_ids(data.get("skills")),
        knowledge=_ids(data.get("knowledge")),
        memory_scope=cast(MemoryScope, scope),
    )


def normalize_profile(raw: object) -> SubagentCapabilityProfile:
    """Same as parse but for API writes; invalid items are dropped."""
    return parse_profile(raw)


def child_tools(
    parent_tools: Collection[str], profile: SubagentCapabilityProfile,
) -> tuple[str, ...]:
    allowed = (
        set(DEFAULT_CHILD_TOOLS)
        if profile.tools is None else set(profile.tools)
    )
    return tuple(sorted(set(parent_tools) & allowed))


def child_skills(
    parent_skills: Sequence[str], profile: SubagentCapabilityProfile,
) -> tuple[str, ...]:
    if profile.skills is None:
        return tuple(parent_skills)
    allowed = set(profile.skills)
    return tuple(item for item in parent_skills if item in allowed)


def child_knowledge(
    parent_knowledge: Sequence[str], profile: SubagentCapabilityProfile,
) -> tuple[str, ...]:
    if profile.knowledge is None:
        return tuple(parent_knowledge)
    allowed = set(profile.knowledge)
    return tuple(item for item in parent_knowledge if item in allowed)


__all__ = [
    "DEFAULT_CHILD_TOOLS",
    "MemoryScope",
    "SubagentCapabilityProfile",
    "child_knowledge",
    "child_skills",
    "child_tools",
    "normalize_profile",
    "parse_profile",
]

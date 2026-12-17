"""Domain-side hook for the turn engine runtime (P1-09).

Domains must not import ``polyopus.workers`` (`.importlinter` contract). The
workers layer registers its engine entry points here at import time; domain
services call these hooks so domain logic can resume/run turns without a static
worker dependency.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from polyopus.platform.events.store import EventStore

_HOOKS: dict[str, Any] = {}


def register_engine_hooks(
    *,
    run_turn: Callable[..., Awaitable[str]],
    resume_after_approval: Callable[..., str],
    config_factory: Callable[[Path | None], object],
) -> None:
    _HOOKS["run_turn"] = run_turn
    _HOOKS["resume_after_approval"] = resume_after_approval
    _HOOKS["config_factory"] = config_factory


def _hook(name: str) -> Any:
    hook = _HOOKS.get(name)
    if hook is None:
        raise RuntimeError(
            "turn engine runtime is not initialized; import workers.engine "
            "or polyopus.api.app before calling domain execution helpers"
        )
    return hook


def engine_config(workspace: Path | None) -> object:
    return _hook("config_factory")(workspace)


async def run_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str,
    config: object | None = None,
) -> str:
    result: str = await _hook("run_turn")(
        conn, store, turn_id, owner=owner, config=config,
    )
    return result


def resume_after_approval(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str,
    decision: str,
    config: object | None = None,
) -> str:
    result: str = _hook("resume_after_approval")(
        conn, store, turn_id, owner=owner, decision=decision, config=config,
    )
    return result

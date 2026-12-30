"""Unified worker loop registry for embedded serve and standalone worker.

Both ``poly serve`` (embedded threads) and ``poly worker`` start background
loops through this registry, so a loop can never be enabled in one topology
and silently missing in the other. Each spec carries a stable name, a thread
factory (its start function), and its dependencies on other loops.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.worker_loops")

EMBEDDED_PRESENCE_NAME = "serve_embedded"
STANDALONE_PRESENCE_NAME = "standalone_worker"
MAX_TURN_WORKERS = 32


class LoopSelectionError(ValueError):
    """Raised for unknown loops or conflicting --only/--without flags."""


@dataclass(frozen=True)
class LoopContext:
    # Path (SQLite) or DatabaseTarget/DSN (PostgreSQL runtime switch).
    db_path_factory: Callable[[], Any]
    stop: threading.Event
    mode: str = "embedded"
    concurrency: int = 1
    once: int | None = None
    workspace_dir_factory: Callable[[], Path] | None = None
    presence_name: str = STANDALONE_PRESENCE_NAME

    def thread(self, *, target: Callable[..., Any], name: str,
               kwargs: Mapping[str, Any]) -> threading.Thread:
        return threading.Thread(
            target=target,
            args=(self.db_path_factory,),
            kwargs=dict(kwargs),
            name=name,
            daemon=True,
        )


@dataclass(frozen=True)
class LoopSpec:
    name: str
    title: str
    start: Callable[[LoopContext], list[threading.Thread]]
    depends_on: tuple[str, ...] = ()
    # O-10b: queue handled by JobRuntime; None means a whitelisted legacy loop.
    handler_queue: str | None = None


def _start_turns(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.platform.queue import lease
    from polyopus.workers.worker_loop import run_worker_loop

    workers = max(1, min(MAX_TURN_WORKERS, int(ctx.concurrency or 1)))
    per_worker: int | None = None
    if ctx.once is not None:
        per_worker = max(1, (int(ctx.once) + workers - 1) // workers)
    threads: list[threading.Thread] = []
    for index in range(workers):
        name = "turn-worker" if workers == 1 else f"turn-worker-{index + 1}"
        threads.append(ctx.thread(
            target=run_worker_loop,
            name=name,
            kwargs={
                "stop": ctx.stop,
                "max_turns": per_worker,
                "executor_id": lease.new_executor_id(name),
            },
        ))
    return threads


def _start_tickets(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.ticket_loop import run_ticket_loop

    return [ctx.thread(
        target=run_ticket_loop,
        name="ticket-worker",
        kwargs={"stop": ctx.stop, "max_tickets": ctx.once},
    )]


def _start_outbox(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.outbox_loop import run_outbox_loop

    return [ctx.thread(
        target=run_outbox_loop,
        name="outbox-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_scheduler(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.scheduler_loop import run_scheduler_loop

    return [ctx.thread(
        target=run_scheduler_loop,
        name="scheduler-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_data_jobs(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.data_jobs_loop import run_data_jobs_loop

    kwargs: dict[str, Any] = {"stop": ctx.stop}
    if ctx.workspace_dir_factory is not None:
        kwargs["workspace_dir_factory"] = ctx.workspace_dir_factory
    return [ctx.thread(
        target=run_data_jobs_loop,
        name="data-jobs-worker",
        kwargs=kwargs,
    )]


def _start_delegations(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.delegations_loop import run_delegations_loop

    return [ctx.thread(
        target=run_delegations_loop,
        name="delegations-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_subagents(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.subagent_loop import run_subagents_loop

    return [ctx.thread(
        target=run_subagents_loop,
        name="subagents-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_intake(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.intake_loop import run_intake_loop

    return [ctx.thread(
        target=run_intake_loop,
        name="intake-worker",
        kwargs={"stop": ctx.stop, "max_batches": ctx.once},
    )]


def _start_channels(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.channels_loop import run_channels_loop

    return [ctx.thread(
        target=run_channels_loop,
        name="channels-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_memory(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.memory_loop import run_memory_loop

    return [ctx.thread(
        target=run_memory_loop,
        name="memory-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_proactive(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.proactive_loop import run_proactive_loop

    return [ctx.thread(
        target=run_proactive_loop,
        name="proactive-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_backup(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.backup_loop import run_backup_loop

    return [ctx.thread(
        target=run_backup_loop,
        name="backup-worker",
        kwargs={"stop": ctx.stop},
    )]


def _start_presence(ctx: LoopContext) -> list[threading.Thread]:
    from polyopus.workers.presence import run_presence_loop

    return [ctx.thread(
        target=run_presence_loop,
        name=f"presence-{ctx.presence_name}",
        kwargs={"stop": ctx.stop, "name": ctx.presence_name},
    )]


SPECS: tuple[LoopSpec, ...] = (
    LoopSpec(
        "presence", "worker presence lease", _start_presence,
    ),
    LoopSpec(
        "turns", "queued conversation/ticket turns", _start_turns,
    ),
    LoopSpec(
        "intake", "inbound trigger intake", _start_intake,
        handler_queue="intake.tick",
    ),
    LoopSpec(
        "tickets", "queued ticket assignments", _start_tickets,
        handler_queue="ticket.tick",
    ),
    LoopSpec(
        "outbox", "outbound reply delivery", _start_outbox,
        handler_queue="outbox.tick",
    ),
    LoopSpec(
        "scheduler", "cron/schedule jobs", _start_scheduler,
        handler_queue="scheduler.tick",
    ),
    LoopSpec(
        "data_jobs", "export/purge/retention jobs", _start_data_jobs,
        handler_queue="data_jobs",
    ),
    LoopSpec(
        "channels", "outbound channel delivery", _start_channels,
        handler_queue="channels.tick",
    ),
    LoopSpec(
        "delegations", "team delegation dispatch/observe", _start_delegations,
        depends_on=("turns",), handler_queue="delegation.tick",
    ),
    LoopSpec(
        "subagents", "durable inline subagents", _start_subagents,
        depends_on=("turns",),
    ),
    LoopSpec(
        "memory", "deferred memory extraction", _start_memory,
        handler_queue="memory.tick",
    ),
    LoopSpec(
        "proactive", "proactive care delivery", _start_proactive,
        handler_queue="proactive.tick",
    ),
    LoopSpec(
        "backup", "scheduled auto-backup", _start_backup,
        handler_queue="backup.tick",
    ),
)

LOOP_NAMES: tuple[str, ...] = tuple(spec.name for spec in SPECS)
SPEC_BY_NAME: dict[str, LoopSpec] = {spec.name: spec for spec in SPECS}
_ALIASES = {
    "data-jobs": "data_jobs",
    "backups": "backup",
}


def loop_names() -> tuple[str, ...]:
    return LOOP_NAMES


def _parse_names(values: Iterable[str] | str | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    names: list[str] = []
    for raw in values:
        for token in str(raw).split(","):
            name = token.strip().lower()
            if not name:
                continue
            names.append(_ALIASES.get(name, name))
    return names


@dataclass(frozen=True)
class LoopSelection:
    enabled: tuple[str, ...]
    disabled: tuple[str, ...] = ()
    reasons: Mapping[str, str] = field(default_factory=dict)


def select_loops(
    *, only: Iterable[str] | str | None = None,
    without: Iterable[str] | str | None = None,
) -> LoopSelection:
    """Resolve --only/--without using the canonical registry order.

    Explicit ``--only`` pulls in required dependency loops automatically;
    explicit ``--without`` drops dependent loops and records why. Conflicting
    or unknown names fail fast instead of silently running the wrong set.
    """
    only_names = _parse_names(only)
    without_names = _parse_names(without)
    known = set(LOOP_NAMES)
    unknown = sorted((set(only_names) | set(without_names)) - known)
    if unknown:
        raise LoopSelectionError(
            f"unknown loop(s): {', '.join(unknown)}; "
            f"available: {', '.join(LOOP_NAMES)}"
        )
    conflict = sorted(set(only_names) & set(without_names))
    if conflict:
        raise LoopSelectionError(
            f"loop(s) both included and excluded: {', '.join(conflict)}"
        )

    without_set = set(without_names)
    if only_names:
        enabled = set(only_names)
        pending = list(enabled)
        while pending:
            name = pending.pop()
            for dep in SPEC_BY_NAME[name].depends_on:
                if dep in without_set:
                    raise LoopSelectionError(
                        f"loop {name!r} requires {dep!r}, "
                        "which was excluded with --without"
                    )
                if dep not in enabled:
                    enabled.add(dep)
                    pending.append(dep)
        reasons = {name: "excluded by --without" for name in without_set}
    else:
        enabled = known - without_set
        reasons = {name: "excluded by --without" for name in without_set}
        changed = True
        while changed:
            changed = False
            for spec in SPECS:
                if spec.name not in enabled:
                    continue
                missing = [dep for dep in spec.depends_on if dep not in enabled]
                if missing:
                    enabled.remove(spec.name)
                    reasons[spec.name] = f"requires {', '.join(missing)}"
                    changed = True

    ordered_enabled = tuple(name for name in LOOP_NAMES if name in enabled)
    ordered_disabled = tuple(name for name in LOOP_NAMES if name not in enabled)
    return LoopSelection(
        enabled=ordered_enabled,
        disabled=ordered_disabled,
        reasons=reasons,
    )


@dataclass
class RunningLoops:
    stop: threading.Event
    threads: list[threading.Thread]
    enabled: tuple[str, ...]
    disabled: tuple[str, ...]
    reasons: Mapping[str, str]

    def join(self, timeout: float | None = None) -> None:
        for thread in self.threads:
            thread.join(timeout)


def start_loops(
    db_path_factory: Callable[[], Any],
    *,
    mode: str,
    stop: threading.Event | None = None,
    concurrency: int = 1,
    once: int | None = None,
    workspace_dir_factory: Callable[[], Path] | None = None,
    presence_name: str | None = None,
    only: Iterable[str] | str | None = None,
    without: Iterable[str] | str | None = None,
) -> RunningLoops:
    """Build and start all selected loops from the shared registry."""
    selection = select_loops(only=only, without=without)
    stop_event = stop or threading.Event()
    presence = presence_name or (
        EMBEDDED_PRESENCE_NAME if mode == "embedded" else STANDALONE_PRESENCE_NAME
    )
    ctx = LoopContext(
        db_path_factory=db_path_factory,
        stop=stop_event,
        mode=mode,
        concurrency=concurrency,
        once=once,
        workspace_dir_factory=workspace_dir_factory,
        presence_name=presence,
    )
    threads: list[threading.Thread] = []
    for spec in SPECS:
        if spec.name in selection.enabled:
            threads.extend(spec.start(ctx))
    for thread in threads:
        thread.start()
    disabled_detail = [
        f"{name} ({selection.reasons.get(name, 'disabled')})"
        for name in selection.disabled
    ]
    tlog.log(
        logger, 20, "worker.loops_started",
        mode=mode,
        enabled=list(selection.enabled),
        disabled=disabled_detail,
        threads=len(threads),
    )
    return RunningLoops(
        stop=stop_event,
        threads=threads,
        enabled=selection.enabled,
        disabled=selection.disabled,
        reasons=selection.reasons,
    )


def start_embedded_loops(
    db_path_factory: Callable[[], Any],
    *,
    concurrency: int = 1,
    stop: threading.Event | None = None,
    workspace_dir_factory: Callable[[], Path] | None = None,
    only: Iterable[str] | str | None = None,
    without: Iterable[str] | str | None = None,
) -> RunningLoops:
    return start_loops(
        db_path_factory,
        mode="embedded",
        stop=stop,
        concurrency=concurrency,
        workspace_dir_factory=workspace_dir_factory,
        presence_name=EMBEDDED_PRESENCE_NAME,
        only=only,
        without=without,
    )


__all__ = [
    "EMBEDDED_PRESENCE_NAME",
    "LOOP_NAMES",
    "LoopContext",
    "LoopSelection",
    "LoopSelectionError",
    "LoopSpec",
    "RunningLoops",
    "SPECS",
    "STANDALONE_PRESENCE_NAME",
    "loop_names",
    "select_loops",
    "start_embedded_loops",
    "start_loops",
]

"""Outbound channel worker: deliver queued Feishu texts without blocking turns."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.channels")

POLL_SECONDS = 1.0


def run_channels_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_batches: int | None = None,
) -> int:
    """Run channel delivery ticks through JobRuntime (O-10b)."""
    from polyopus.workers import loop_jobs

    return loop_jobs.run_periodic_job_loop(
        "channels.tick", db_path_factory, stop=stop,
        poll_seconds=poll_seconds, max_work=max_batches,
    )


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_channels_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="channels-worker",
        daemon=True,
    )
    thread.start()
    return stop

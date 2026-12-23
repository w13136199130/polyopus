"""Proactive care worker: checks due triggers and delivers in-app messages.

Every enabled per-user/per-expert setting is evaluated at a short cadence.
Delivery creates a real assistant message, so the chat list and notifications
are the observable result; the loop never reports a send that did not happen.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.proactive")
POLL_SECONDS = 30.0


def run_proactive_loop(
    db_path_factory: Callable[[], Path], *, stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
) -> int:
    """Run proactive care ticks through JobRuntime (O-10b)."""
    from polyopus.workers import loop_jobs

    return loop_jobs.run_periodic_job_loop(
        "proactive.tick", db_path_factory, stop=stop,
        poll_seconds=poll_seconds,
    )


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_proactive_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="proactive-worker",
        daemon=True,
    )
    thread.start()
    return stop

"""Gate: every non-whitelisted worker loop must be a JobRuntime handler (O-10b)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

WHITELIST_REL = Path("contracts/worker_loop_whitelist.json")


def check_loops(
    specs: Iterable[Any], registered: set[str], whitelist: set[str],
) -> list[str]:
    errors: list[str] = []
    spec_names = {str(spec.name) for spec in specs}
    unknown = sorted(whitelist - spec_names)
    if unknown:
        errors.append(f"whitelist names unknown loops: {', '.join(unknown)}")
    for spec in specs:
        name = str(spec.name)
        queue = getattr(spec, "handler_queue", None)
        if queue is None:
            if name not in whitelist:
                errors.append(
                    f"{name}: loop is not a JobRuntime handler and not in "
                    f"{WHITELIST_REL}; migrate it or whitelist explicitly"
                )
            continue
        if name in whitelist:
            errors.append(
                f"{name}: loop is migrated to queue {queue!r} but still listed "
                f"in {WHITELIST_REL}"
            )
        if str(queue) not in registered:
            errors.append(
                f"{name}: handler queue {queue!r} is not registered by "
                "jobs_loop.register_builtin_handlers"
            )
    return errors


def _load_whitelist(root: Path) -> set[str]:
    path = root / WHITELIST_REL
    if not path.is_file():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(item) for item in data.get("loops", [])}


def check_repository(root: Path = ROOT) -> list[str]:
    from polyopus.workers import jobs_loop, loop_jobs, worker_loops

    registered = set(jobs_loop.builtin_queue_names()) | set(
        loop_jobs.registered_queues()
    )
    errors = check_loops(
        worker_loops.SPECS, registered, _load_whitelist(root),
    )
    # Every periodic handler must be owned by a registry loop (and vice versa).
    by_queue = {
        spec.handler_queue: spec.name
        for spec in worker_loops.SPECS
        if spec.handler_queue
    }
    for periodic in loop_jobs.PERIODIC_SPECS:
        if periodic.queue not in by_queue:
            errors.append(
                f"periodic queue {periodic.queue!r} ({periodic.loop_name}) "
                "has no registry loop"
            )
        elif by_queue[periodic.queue] != periodic.loop_name:
            errors.append(
                f"periodic queue {periodic.queue!r} maps to loop "
                f"{by_queue[periodic.queue]!r}, expected {periodic.loop_name!r}"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check_worker_loops")
    parser.parse_args(argv)
    errors = check_repository()
    if errors:
        for error in errors:
            print(f"error: {error}")
        return 1
    print("worker loop registry and JobRuntime handlers are aligned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

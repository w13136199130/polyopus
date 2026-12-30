"""O-12: embedded serve and standalone worker share one loop registry."""

from __future__ import annotations

import argparse
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from polyopus.cli import main as cli_main
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.workers import (
    backup_loop,
    channels_loop,
    data_jobs_loop,
    delegations_loop,
    intake_loop,
    memory_loop,
    outbox_loop,
    presence,
    proactive_loop,
    scheduler_loop,
    subagent_loop,
    ticket_loop,
    worker_loop,
    worker_loops,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"

_RUNNERS: dict[str, tuple[Any, str]] = {
    "turns": (worker_loop, "run_worker_loop"),
    "tickets": (ticket_loop, "run_ticket_loop"),
    "outbox": (outbox_loop, "run_outbox_loop"),
    "scheduler": (scheduler_loop, "run_scheduler_loop"),
    "data_jobs": (data_jobs_loop, "run_data_jobs_loop"),
    "delegations": (delegations_loop, "run_delegations_loop"),
    "subagents": (subagent_loop, "run_subagents_loop"),
    "intake": (intake_loop, "run_intake_loop"),
    "channels": (channels_loop, "run_channels_loop"),
    "memory": (memory_loop, "run_memory_loop"),
    "proactive": (proactive_loop, "run_proactive_loop"),
    "backup": (backup_loop, "run_backup_loop"),
    "presence": (presence, "run_presence_loop"),
}


def _patch_runners(
    monkeypatch: pytest.MonkeyPatch, calls: list[str],
    presence_kwargs: list[dict[str, Any]] | None = None,
) -> None:
    lock = threading.Lock()

    def patch(name: str, module: Any, attr: str) -> None:
        def fake(_factory: Any, **kwargs: Any) -> int:
            with lock:
                calls.append(name)
                if name == "presence" and presence_kwargs is not None:
                    presence_kwargs.append(kwargs)
            return 0

        monkeypatch.setattr(module, attr, fake)

    for name, (module, attr) in _RUNNERS.items():
        patch(name, module, attr)


def test_registry_contains_all_embedded_loops() -> None:
    expected = {
        "presence", "turns", "intake", "tickets", "outbox", "scheduler",
        "data_jobs", "channels", "delegations", "subagents", "memory",
        "proactive", "backup",
    }
    assert set(worker_loops.LOOP_NAMES) == expected
    assert len(worker_loops.LOOP_NAMES) == len(expected)
    for spec in worker_loops.SPECS:
        assert spec.name and spec.title and callable(spec.start)
        for dep in spec.depends_on:
            assert dep in expected


def test_select_loops_only_without_and_dependencies() -> None:
    default = worker_loops.select_loops()
    assert default.enabled == worker_loops.LOOP_NAMES
    assert default.disabled == ()

    only = worker_loops.select_loops(
        only=["channels,memory,proactive,backup"],
    )
    assert set(only.enabled) == {"channels", "memory", "proactive", "backup"}
    assert "turns" in only.disabled

    without = worker_loops.select_loops(
        without=["turns,channels"],
    )
    assert "turns" not in without.enabled
    assert "channels" not in without.enabled
    # delegations requires turns, so it is disabled with a visible reason.
    assert "delegations" not in without.enabled
    assert "requires turns" in without.reasons["delegations"]

    only_dep = worker_loops.select_loops(only=["delegations"])
    assert {"delegations", "turns"} <= set(only_dep.enabled)

    with pytest.raises(worker_loops.LoopSelectionError, match="unknown"):
        worker_loops.select_loops(only=["nope"])
    with pytest.raises(worker_loops.LoopSelectionError, match="both included"):
        worker_loops.select_loops(only=["channels"], without=["channels"])
    with pytest.raises(worker_loops.LoopSelectionError, match="requires"):
        worker_loops.select_loops(only=["delegations"], without=["turns"])


def test_start_loops_starts_every_loop_in_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    seen_presence: list[dict[str, Any]] = []
    _patch_runners(monkeypatch, calls, seen_presence)
    running = worker_loops.start_loops(
        lambda: tmp_path / "loops.db",
        mode="embedded",
        concurrency=2,
    )
    running.join(timeout=2.0)
    assert set(calls) == set(worker_loops.LOOP_NAMES)
    # turns gets one thread per configured worker; the rest one each.
    assert len(running.threads) == len(worker_loops.LOOP_NAMES) + 1
    assert set(running.enabled) == set(worker_loops.LOOP_NAMES)
    assert seen_presence and seen_presence[0]["name"] == "serve_embedded"


def test_standalone_selection_runs_previously_missing_loops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    seen_presence: list[dict[str, Any]] = []
    _patch_runners(monkeypatch, calls, seen_presence)
    running = worker_loops.start_loops(
        lambda: tmp_path / "standalone.db",
        mode="standalone",
    )
    running.join(timeout=2.0)
    assert {"channels", "memory", "proactive", "backup"} <= set(calls)
    assert set(calls) == set(worker_loops.LOOP_NAMES)
    assert seen_presence and seen_presence[0]["name"] == "standalone_worker"


def test_cli_worker_uses_registry_and_accepts_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any,
) -> None:
    db = tmp_path / "cli-worker.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    conn.close()
    settings = Settings(
        env="test", db_path=db, secret_key="s", embedded_worker=False,
    )
    monkeypatch.setattr(cli_main, "_migrate_and_seed", lambda: 0)
    monkeypatch.setattr(cli_main, "load_settings", lambda: settings)
    captured: dict[str, Any] = {}

    def fake_start(db_path_factory: Any, **kwargs: Any) -> worker_loops.RunningLoops:
        captured["factory"] = db_path_factory
        captured["kwargs"] = kwargs
        return worker_loops.RunningLoops(
            stop=threading.Event(),
            threads=[],
            enabled=("channels", "memory"),
            disabled=("turns",),
            reasons={"turns": "excluded by --without"},
        )

    monkeypatch.setattr(worker_loops, "start_loops", fake_start)
    parser = cli_main.build_parser()
    args = parser.parse_args([
        "worker", "--concurrency", "3",
        "--only", "channels,memory", "--without", "turns",
    ])
    assert args.only == ["channels,memory"]
    assert args.without == ["turns"]
    assert cli_main.cmd_worker(args) == 0
    kwargs = captured["kwargs"]
    assert kwargs["mode"] == "standalone"
    assert kwargs["concurrency"] == 3
    assert kwargs["only"] == ["channels,memory"]
    assert kwargs["without"] == ["turns"]
    out = capsys.readouterr().out
    assert "enabled loops: channels, memory" in out
    assert "disabled loops: turns" in out


def test_cli_worker_reports_unknown_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any,
) -> None:
    db = tmp_path / "cli-worker-bad.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    conn.close()
    settings = Settings(
        env="test", db_path=db, secret_key="s", embedded_worker=False,
    )
    monkeypatch.setattr(cli_main, "_migrate_and_seed", lambda: 0)
    monkeypatch.setattr(cli_main, "load_settings", lambda: settings)
    code = cli_main.cmd_worker(argparse.Namespace(
        once=None, concurrency=1, only=["missing"], without=[],
    ))
    assert code == 2
    assert "unknown loop" in capsys.readouterr().err


def test_started_threads_are_alive_until_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []

    def fake(_factory: Any, **kwargs: Any) -> int:
        stop_event: threading.Event = kwargs["stop"]
        started.append("channels")
        stop_event.wait(2.0)
        return 0

    monkeypatch.setattr(channels_loop, "run_channels_loop", fake)
    running = worker_loops.start_loops(
        lambda: tmp_path / "alive.db", mode="standalone", only=["channels"],
    )
    deadline = time.time() + 2
    while time.time() < deadline and not started:
        time.sleep(0.01)
    assert started == ["channels"]
    assert all(t.is_alive() for t in running.threads)
    running.stop.set()
    running.join(timeout=2.0)
    assert all(not t.is_alive() for t in running.threads)

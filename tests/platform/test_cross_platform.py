"""LV3-03: cross-platform path / lock / process / timezone/DST regression tests.

These run on both Windows and Linux CI runners. They target the OS-sensitive
boundaries called out by the roadmap: path separators & unicode paths, SQLite
file locks / handle release (Windows file occupation), process-group/tree
termination for async tools, and cron timezone/DST transitions.
"""

from __future__ import annotations

import ctypes
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from polyopus.domains.agents import workspace
from polyopus.domains.intake import schedule
from polyopus.platform.db import migrator as m
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.workers import async_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


# ---- path separators / unicode paths ----------------------------------------


def test_nested_config_paths_accept_both_separators_and_reject_escape(
    tmp_path: Path,
) -> None:
    assert workspace.relative_parts("skills\\pack\\SKILL.md") == [
        "skills", "pack", "SKILL.md",
    ]
    assert workspace.relative_parts("skills/pack/SKILL.md") == [
        "skills", "pack", "SKILL.md",
    ]
    for bad in ("..\\escape.md", "../escape.md", "skills//x.md", "C:\\x.md"):
        with pytest.raises(AppError):
            workspace.relative_parts(bad)
    with pytest.raises(AppError):
        workspace.write_file(
            tmp_path, tenant_id="default", agent_id="ag_path",
            name="..\\AGENTS.md", content="x",
        )


def test_unicode_and_space_paths_create_scope_layout(tmp_path: Path) -> None:
    root = tmp_path / "工作区 space"
    scope = workspace.scope_root(
        root, tenant_id="default", user_id="us_path",
    )
    workspace.ensure_scope_layout(scope)
    for name in ("outputs", "notes", "uploads"):
        assert (scope / name).is_dir()
    target = workspace.write_file(
        root, tenant_id="default", agent_id="ag_path",
        name="AGENTS.md", content="更新",
    )
    assert target.read_text(encoding="utf-8") == "更新"
    # Repeat writes replace atomically and leave no temp files behind.
    workspace.write_file(
        root, tenant_id="default", agent_id="ag_path",
        name="AGENTS.md", content="第二次",
    )
    assert target.read_text(encoding="utf-8") == "第二次"
    leftovers = [path.name for path in target.parent.iterdir()
                 if path.name.startswith(".tmp-")]
    assert leftovers == []


# ---- SQLite file locks / Windows file occupation ----------------------------


def test_readonly_reader_and_file_handles_release_for_rename(
    tmp_path: Path,
) -> None:
    db = tmp_path / "锁.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        with transaction(conn):
            conn.execute(
                "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                " status, created_at, updated_at) VALUES"
                " ('default', 'th_lock', 'u', 't', 'active', 1, 1)"
            )
        ro = m.connect_readonly(db)
        try:
            assert ro.execute(
                "SELECT count(*) FROM threads WHERE thread_id = 'th_lock'"
            ).fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                ro.execute(
                    "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
                    " status, created_at, updated_at) VALUES"
                    " ('default', 'th_ro2', 'u', 't', 'active', 1, 1)"
                )
        finally:
            ro.close()
    finally:
        conn.close()
    # All handles are closed: rename succeeds even on Windows where an open
    # SQLite file handle would block the move with PermissionError.
    moved = tmp_path / "renamed.db"
    db.rename(moved)
    assert moved.is_file()


# ---- process group / process tree termination -------------------------------


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
        if not process:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(process, ctypes.byref(code)):
                return False
            return int(code.value) == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(
    sys.platform.startswith("freebsd"),
    reason="process group kill variant differs on BSD",
)
def test_kill_process_terminates_child_and_grandchild(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(60)'])\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    kwargs: dict[str, object] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    parent = subprocess.Popen(
        [sys.executable, "-c", script, str(pid_file)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **kwargs,  # type: ignore[arg-type]
    )
    grandchild_pid: int | None = None
    try:
        assert _wait_until(lambda: pid_file.is_file() and pid_file.read_text().strip())
        grandchild_pid = int(pid_file.read_text().strip())
        assert _pid_alive(grandchild_pid)
        async_tools._kill_process(parent)  # type: ignore[arg-type]
        assert _wait_until(lambda: parent.poll() is not None)
        assert _wait_until(lambda: not _pid_alive(grandchild_pid))
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        if grandchild_pid is not None and _pid_alive(grandchild_pid):
            try:
                os.kill(grandchild_pid, 9)
            except OSError:
                pass


# ---- timezone / DST ---------------------------------------------------------


def test_cron_respects_dst_offsets_new_york() -> None:
    ny = ZoneInfo("America/New_York")
    utc = ZoneInfo("UTC")
    spec = schedule.parse_schedule("cron:0 9 * * *")

    spring_before = datetime(2026, 3, 7, 23, 0, tzinfo=ny)
    spring = datetime.fromtimestamp(
        schedule.next_after(spec, ny, int(spring_before.timestamp())) or 0,
        utc,
    )
    # 09:00 EDT (UTC-4) after spring forward on 2026-03-08.
    assert spring.isoformat() == "2026-03-08T13:00:00+00:00"

    fall_before = datetime(2026, 10, 31, 23, 0, tzinfo=ny)
    fall = datetime.fromtimestamp(
        schedule.next_after(spec, ny, int(fall_before.timestamp())) or 0,
        utc,
    )
    # 09:00 EST (UTC-5) after fall back on 2026-11-01.
    assert fall.isoformat() == "2026-11-01T14:00:00+00:00"


def test_cron_nonexistent_and_ambiguous_dst_local_times_are_deterministic() -> None:
    ny = ZoneInfo("America/New_York")
    # 02:30 does not exist on 2026-03-08; the schedule resolves to the
    # normalized 03:30 EDT instant instead of hanging or skipping the day.
    gap_spec = schedule.parse_schedule("cron:30 2 * * *")
    start = datetime(2026, 3, 8, 0, 0, tzinfo=ny)
    gap = schedule.next_after(gap_spec, ny, int(start.timestamp()))
    assert gap is not None
    gap_local = datetime.fromtimestamp(gap, ny)
    assert (gap_local.year, gap_local.month, gap_local.day) == (2026, 3, 8)

    # 01:30 occurs twice on 2026-11-01; the first (EDT, fold=0) wins and the
    # result is strictly after the anchor.
    ambiguous_spec = schedule.parse_schedule("cron:30 1 * * *")
    fall_start = datetime(2026, 11, 1, 0, 0, tzinfo=ny)
    hit = schedule.next_after(ambiguous_spec, ny, int(fall_start.timestamp()))
    assert hit is not None and hit > int(fall_start.timestamp())
    local = datetime.fromtimestamp(hit, ny)
    assert (local.hour, local.minute) == (1, 30)
    assert local.fold == 0

    # Timezone is part of the schedule: a UTC crontab evaluated from the
    # same anchor targets 01:30 UTC on the next UTC day, not New York's 01:30.
    utc_spec = schedule.parse_schedule("cron:30 1 * * *")
    utc_hit = schedule.next_after(
        utc_spec, ZoneInfo("UTC"), int(fall_start.timestamp()),
    )
    assert utc_hit == int(
        datetime(2026, 11, 2, 1, 30, tzinfo=ZoneInfo("UTC")).timestamp()
    )

"""O-10b: gate every non-whitelisted worker loop to a JobRuntime handler."""

from __future__ import annotations

from dataclasses import dataclass

from tools import check_worker_loops


@dataclass(frozen=True)
class _Spec:
    name: str
    handler_queue: str | None = None


def test_unmigrated_loop_must_be_whitelisted() -> None:
    errors = check_worker_loops.check_loops(
        [_Spec("legacy")], registered=set(), whitelist=set(),
    )
    assert any("legacy" in error and "not a JobRuntime handler" in error for error in errors)


def test_whitelist_rejects_unknown_and_migrated_entries() -> None:
    errors = check_worker_loops.check_loops(
        [_Spec("loops", handler_queue="loops.tick")],
        registered={"loops.tick"},
        whitelist={"loops", "ghost"},
    )
    assert any("ghost" in error for error in errors)
    assert any("loops" in error and "still listed" in error for error in errors)


def test_migrated_loop_requires_registered_handler_queue() -> None:
    errors = check_worker_loops.check_loops(
        [_Spec("loops", handler_queue="loops.tick")],
        registered=set(),
        whitelist=set(),
    )
    assert any("not registered" in error for error in errors)


def test_repository_worker_loops_are_aligned() -> None:
    assert check_worker_loops.check_repository() == []

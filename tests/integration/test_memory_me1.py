"""ME-1: bounded memory extraction batch/review params + trigger defaults."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.memory import api as memory_api
from polyopus.domains.memory import atoms, extractor
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator:
    c = m.connect(tmp_path / "me1.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def test_me1_constants_match_octop_batch_bounds() -> None:
    assert extractor.MAX_BATCH_ITEMS == 20
    assert extractor.MAX_ITEMS == 20
    assert extractor.MAX_RAW_CHARS == 10_000
    assert extractor.MAX_INPUT == 10_000
    assert extractor.MAX_OUTPUT_TOKENS == 2048
    assert atoms.REVIEW_BATCH_LIMIT == 20


def test_batch_items_caps_both_item_count_and_raw_chars() -> None:
    short = [
        {"role": "user", "text": f"记住第 {index} 条偏好"}
        for index in range(30)
    ]
    capped = extractor.batch_items(short)
    assert len(capped) == 20
    assert capped[0]["text"] == "记住第 0 条偏好"

    large = [
        {"role": "user", "text": "记住" + "x" * 620}
        for _ in range(80)
    ]
    large_batch = extractor.batch_items(large)
    assert len(large_batch) == 16
    assert sum(len(item["text"]) for item in large_batch) <= 10_000
    assert len(extractor._prompt(large)) <= 10_000


def test_trigger_defaults_are_idle_5m_and_interval_6h(conn) -> None:
    settings = memory_api.get_settings(conn, "default", "u_test")
    assert settings["idleMinutes"] == 5
    assert settings["intervalMinutes"] == 360
    assert settings["captureMode"] == "turn_end"


def test_promote_reviews_at_most_20_candidates_per_batch(conn) -> None:
    candidates = [
        atoms.Candidate(
            kind="fact",
            text=hashlib.sha256(f"candidate-{index}".encode()).hexdigest()[:32],
            confidence=0.95, source="explicit_user_request", evidence={"i": index},
        )
        for index in range(25)
    ]
    ids = atoms.stage_candidates(conn, "default", "agent:default", candidates)
    assert len(ids) == 25
    first = atoms.promote(conn, "default", "agent:default")
    assert first["promoted"] == 20
    remaining = conn.execute(
        "SELECT count(*) FROM memory_atoms WHERE status = 'candidate'",
    ).fetchone()[0]
    assert remaining == 5
    second = atoms.promote(conn, "default", "agent:default")
    assert second["promoted"] == 5
    assert conn.execute(
        "SELECT count(*) FROM memory_atoms WHERE status = 'candidate'",
    ).fetchone()[0] == 0

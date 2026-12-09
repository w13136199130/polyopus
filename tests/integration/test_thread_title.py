"""Conversation titles: first user message names the thread; later turns keep it."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "titles.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def test_first_user_message_sets_title(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u",
        )
        assert thread.title == "新对话"
        conversations.post_turn(
            conn, EventStore(conn), tenant_id="default", owner_id="u",
            thread_id=thread.thread_id,
            content="帮我分析一下这个季度的销售数据\n顺便看看趋势",
        )
        titled = conversations.get_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread.thread_id,
        )
        assert titled.title == "帮我分析一下这个季度的销售数据"

        conversations.post_turn(
            conn, EventStore(conn), tenant_id="default", owner_id="u",
            thread_id=thread.thread_id, content="再补一张图",
        )
        unchanged = conversations.get_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread.thread_id,
        )
        assert unchanged.title == titled.title
    finally:
        conn.close()


def test_explicit_title_is_kept(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="季度复盘",
        )
        conversations.post_turn(
            conn, EventStore(conn), tenant_id="default", owner_id="u",
            thread_id=thread.thread_id, content="这是一条新消息",
        )
        assert conversations.get_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread.thread_id,
        ).title == "季度复盘"
    finally:
        conn.close()

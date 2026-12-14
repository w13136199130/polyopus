"""Memory tree: deterministic topic clustering over active atoms."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from polyopus.domains.memory import api as memory_api
from polyopus.domains.memory import topics
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = m.connect(tmp_path / "topics.db")
    m.apply(connection, m.discover(MIGRATIONS))
    yield connection
    connection.close()


def _atom(conn: sqlite3.Connection, agent: str, kind: str, text: str,
          owner: str = "owner:a") -> str:
    row = memory_api.create_atom(
        conn, "default", kind=kind, text=text, agent_id=agent,
        owner_id=owner, by=owner,
    )
    return str(row["id"])


def test_rebuild_groups_by_rules_and_subject(conn: sqlite3.Connection) -> None:
    work = _atom(conn, "agent:a", "fact", "我的工作地点是上海")
    _atom(conn, "agent:a", "preference", "我喜欢简洁的回答")
    _atom(conn, "agent:a", "fact", "数据库部署在杭州")
    _atom(conn, "agent:a", "fact", "报销流程是财务审批")
    _atom(conn, "agent:a", "fact", "报销流程为季度结算")
    _atom(conn, "agent:b", "fact", "另一个专家的事实")

    items = topics.rebuild_topics(conn, "default", owner_id="owner:a", agent_id="agent:a")
    by_title = {item["title"]: item for item in items}
    assert by_title["工作与项目"]["atomCount"] == 1
    assert by_title["偏好与沟通"]["atomCount"] == 1
    assert by_title["技术与开发"]["atomCount"] == 1
    assert by_title["报销流程"]["atomCount"] == 2
    assert [atom["id"] for atom in by_title["工作与项目"]["atoms"]] == [work]
    assert by_title["报销流程"]["summary"]
    assert all(
        atom["text"] != "另一个专家的事实"
        for item in items for atom in item["atoms"]
    )


def test_rename_delete_and_conflict(conn: sqlite3.Connection) -> None:
    first_atom = _atom(conn, "agent:a", "fact", "报销流程是财务审批")
    _atom(conn, "agent:a", "fact", "部署流程是自动发布")
    items = topics.rebuild_topics(conn, "default", owner_id="owner:a", agent_id="agent:a")
    assert len(items) == 2

    topic_id = items[0]["topicId"]
    renamed = topics.update_topic(
        conn, "default", topic_id, owner_id="owner:a", title="审批流程", summary="财务负责审批",
    )
    assert renamed is not None
    assert renamed["title"] == "审批流程"
    assert renamed["summary"] == "财务负责审批"

    with pytest.raises(AppError) as exc:
        topics.update_topic(
            conn, "default", items[1]["topicId"], owner_id="owner:a", title="审批流程",
        )
    assert exc.value.code == "CONFLICT"

    assert topics.delete_topic(conn, "default", topic_id, owner_id="owner:a")
    remaining = topics.list_topics(conn, "default", owner_id="owner:a", agent_id="agent:a")
    assert [item["topicId"] for item in remaining] == [items[1]["topicId"]]
    atom = memory_api.get_atom(conn, "default", first_atom)
    assert atom is not None and atom["status"] == "active"
    assert topics.delete_topic(conn, "default", "mt_missing", owner_id="owner:a") is False


def test_rebuild_without_agent_groups_all_scopes(conn: sqlite3.Connection) -> None:
    _atom(conn, "agent:a", "preference", "我喜欢先给结论")
    _atom(conn, "agent:b", "preference", "我喜欢用中文")
    items = topics.rebuild_topics(conn, "default", owner_id="owner:a")
    assert len(items) == 1
    assert items[0]["atomCount"] == 2
    assert topics.list_topics(conn, "default", owner_id="owner:a")[0]["topicId"] == items[0]["topicId"]

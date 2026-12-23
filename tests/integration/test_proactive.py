"""Proactive care: triggers, delivery, idempotency and manual run."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.memory import api as memory_api
from polyopus.domains.proactive import service as proactive
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
NINE_AM = int(datetime(2026, 1, 1, 9, 0).timestamp())


@pytest.fixture()
def env(tmp_path: Path) -> tuple[sqlite3.Connection, str, str]:
    conn = m.connect(tmp_path / "proactive.db")
    m.apply(conn, m.discover(MIGRATIONS))
    agent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="关怀专家",
    )
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", agent_id=str(agent["agentId"]),
    )
    yield conn, str(agent["agentId"]), thread.thread_id
    conn.close()


def _settings(conn: sqlite3.Connection, agent_id: str, **overrides) -> None:
    values = {
        "enabled": True,
        "schedule_enabled": True,
        "daily_time": "09:00",
        "idle_hours": 0,
        "emotion_trigger": True,
        "conversation_trigger": True,
        "cooldown_hours": 4,
        "agent_id": agent_id,
    }
    values.update(overrides)
    proactive.set_settings(conn, "default", "u", **values)


def _user_message(
    conn: sqlite3.Connection, thread_id: str, content: str, ts: int,
) -> str:
    seq = int(conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()[0])
    message_id = f"msg_{ts}"
    conn.execute(
        "INSERT INTO messages"
        " (tenant_id, message_id, thread_id, turn_id, role, content, status, seq,"
        "  created_at, updated_at)"
        " VALUES ('default', ?, ?, NULL, 'user', ?, 'completed', ?, ?, ?)",
        (message_id, thread_id, content, seq, ts, ts),
    )
    conn.execute(
        "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE thread_id = ?",
        (ts, ts, thread_id),
    )
    conn.commit()
    return message_id


def _assistant_messages(conn: sqlite3.Connection, thread_id: str) -> list[str]:
    return [
        str(row[0]) for row in conn.execute(
            "SELECT content FROM messages WHERE thread_id = ? AND role = 'assistant'"
            " ORDER BY id",
            (thread_id,),
        ).fetchall()
    ]


def test_schedule_sends_once(env: tuple[sqlite3.Connection, str, str]) -> None:
    conn, agent_id, thread_id = env
    _settings(conn, agent_id, daily_time="09:00")

    assert proactive.proactive_once(conn, now=NINE_AM) == 1
    messages = _assistant_messages(conn, thread_id)
    assert len(messages) == 1
    assert "早上好" in messages[0]
    events = proactive.list_events(conn, "default", "u", agent_id=agent_id)
    assert events[0]["trigger"] == "schedule"
    assert events[0]["status"] == "sent"
    assert events[0]["threadId"] == thread_id

    assert proactive.proactive_once(conn, now=NINE_AM + 60) == 0
    assert len(_assistant_messages(conn, thread_id)) == 1

    notification = conn.execute(
        "SELECT title, link FROM notifications WHERE tenant_id = 'default'"
        " AND user_id = 'u' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert notification is not None
    assert notification["title"] == "主动关怀"
    assert thread_id in str(notification["link"])


def test_emotion_trigger_and_cooldown(env: tuple[sqlite3.Connection, str, str]) -> None:
    conn, agent_id, thread_id = env
    _settings(
        conn, agent_id, schedule_enabled=False, conversation_trigger=False,
        cooldown_hours=1,
    )
    memory_api.create_emotion(
        conn, "default", "u", mood="anxious", note="项目压得有点喘不过气",
        agent_id=agent_id,
    )
    assert proactive.proactive_once(conn, now=NINE_AM) == 1
    assert "焦虑" in _assistant_messages(conn, thread_id)[0]
    assert proactive.proactive_once(conn, now=NINE_AM + 30) == 0

    memory_api.create_emotion(
        conn, "default", "u", mood="sad", note="今天有点低落",
        agent_id=agent_id,
    )
    assert proactive.proactive_once(conn, now=NINE_AM + 600) == 0


def test_conversation_trigger(env: tuple[sqlite3.Connection, str, str]) -> None:
    conn, agent_id, thread_id = env
    _settings(
        conn, agent_id, schedule_enabled=False, emotion_trigger=False,
        idle_hours=0, cooldown_hours=1,
    )
    _user_message(conn, thread_id, "最近压力好大，有点累", NINE_AM - 60)
    assert proactive.proactive_once(conn, now=NINE_AM) == 1
    assert "辛苦" in _assistant_messages(conn, thread_id)[0]
    assert proactive.list_events(conn, "default", "u", agent_id=agent_id)[0][
        "trigger"
    ] == "conversation"


def test_idle_trigger(env: tuple[sqlite3.Connection, str, str]) -> None:
    conn, agent_id, thread_id = env
    _settings(
        conn, agent_id, schedule_enabled=False, emotion_trigger=False,
        conversation_trigger=False, idle_hours=2, cooldown_hours=1,
    )
    _user_message(conn, thread_id, "帮我看下这个任务", NINE_AM - 3 * 3600)
    assert proactive.proactive_once(conn, now=NINE_AM) == 1
    assert "有一阵没聊了" in _assistant_messages(conn, thread_id)[0]
    assert proactive.list_events(conn, "default", "u", agent_id=agent_id)[0][
        "trigger"
    ] == "idle"


def test_manual_run_works_when_disabled(env: tuple[sqlite3.Connection, str, str]) -> None:
    conn, agent_id, thread_id = env
    _settings(conn, agent_id, enabled=False)
    event = proactive.manual_run(
        conn, "default", "u", agent_id=agent_id, now=NINE_AM,
    )
    assert event["trigger"] == "manual"
    assert event["status"] == "sent"
    assert event["generationSource"] == "template"
    assert "主动关怀测试" in _assistant_messages(conn, thread_id)[0]


def test_model_generation_records_provenance(
    env: tuple[sqlite3.Connection, str, str],
) -> None:
    conn, agent_id, thread_id = env
    _settings(conn, agent_id)
    contexts: list[dict[str, object]] = []

    def generator(ctx: dict[str, object]) -> tuple[str, str]:
        contexts.append(ctx)
        return ("今天想先推进哪件小事？我可以陪你拆成下一步。", "model-x")

    assert proactive.proactive_once(conn, now=NINE_AM, generator=generator) == 1
    assert contexts and contexts[0]["trigger"] == "schedule"
    assert "今天想先推进哪件小事" in _assistant_messages(conn, thread_id)[0]
    event = proactive.list_events(conn, "default", "u", agent_id=agent_id)[0]
    assert event["generationSource"] == "model"
    assert event["generationModel"] == "model-x"


def test_model_generation_disabled_uses_template(
    env: tuple[sqlite3.Connection, str, str],
) -> None:
    conn, agent_id, thread_id = env
    _settings(conn, agent_id, model_enabled=False)

    def generator(_ctx: dict[str, object]) -> str:
        raise AssertionError("generator must not run when disabled")

    assert proactive.proactive_once(conn, now=NINE_AM, generator=generator) == 1
    assert "早上好" in _assistant_messages(conn, thread_id)[0]
    event = proactive.list_events(conn, "default", "u", agent_id=agent_id)[0]
    assert event["generationSource"] == "template"
    assert event["generationModel"] is None


def test_unsafe_model_output_falls_back_to_template(
    env: tuple[sqlite3.Connection, str, str],
) -> None:
    conn, agent_id, thread_id = env
    _settings(conn, agent_id)
    unsafe = (
        "建议每天服药并确诊抑郁症，点击 https://example.test 获取更多",
        "model-bad",
    )
    assert proactive.proactive_once(
        conn, now=NINE_AM, generator=lambda _ctx: unsafe,
    ) == 1
    assert "早上好" in _assistant_messages(conn, thread_id)[0]
    event = proactive.list_events(conn, "default", "u", agent_id=agent_id)[0]
    assert event["generationSource"] == "model_filtered"
    assert event["generationModel"] == "model-bad"
    assert "已过滤" in str(event["reason"])


def test_model_generation_failure_falls_back_to_template(
    env: tuple[sqlite3.Connection, str, str],
) -> None:
    conn, agent_id, thread_id = env
    _settings(conn, agent_id)

    def boom(_ctx: dict[str, object]) -> str:
        raise RuntimeError("provider down")

    assert proactive.proactive_once(conn, now=NINE_AM, generator=boom) == 1
    assert "早上好" in _assistant_messages(conn, thread_id)[0]
    event = proactive.list_events(conn, "default", "u", agent_id=agent_id)[0]
    assert event["generationSource"] == "template"


def test_negated_distress_and_recovery_do_not_trigger(
    env: tuple[sqlite3.Connection, str, str],
) -> None:
    conn, agent_id, thread_id = env
    _settings(
        conn, agent_id, schedule_enabled=False, emotion_trigger=False,
        conversation_trigger=True, idle_hours=0, cooldown_hours=1,
    )
    _user_message(conn, thread_id, "我不累，别担心，就是来报个平安", NINE_AM - 60)
    assert proactive.proactive_once(conn, now=NINE_AM) == 0

    _settings(
        conn, agent_id, schedule_enabled=False, emotion_trigger=True,
        conversation_trigger=False, idle_hours=0, cooldown_hours=1,
    )
    conn.execute(
        "INSERT INTO emotion_diaries"
        " (tenant_id, user_id, agent_id, mood, note, created_at)"
        " VALUES ('default', 'u', ?, 'anxious', '项目压力有点大', ?)",
        (agent_id, NINE_AM - 3600),
    )
    _user_message(conn, thread_id, "我没事，好多了", NINE_AM - 600)
    assert proactive.proactive_once(conn, now=NINE_AM) == 0


def test_daily_frequency_cap_blocks_extra_messages(
    env: tuple[sqlite3.Connection, str, str],
) -> None:
    conn, agent_id, _thread_id = env
    _settings(conn, agent_id, schedule_enabled=True, daily_time="09:00")
    for index in range(4):
        proactive.deliver(
            conn,
            tenant_id="default",
            user_id="u",
            agent_id=agent_id,
            trigger="manual",
            key=f"pre-cap-{index}",
            message=f"之前发送的关怀消息 {index} 号",
            reason="测试频率上限",
            now=NINE_AM - (5 - index) * 3600,
        )
    assert proactive.proactive_once(conn, now=NINE_AM) == 0



def test_default_model_generator_uses_gateway_and_never_fake(
    env: tuple[sqlite3.Connection, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from polyopus.kernel.models.gateway import TextDelta

    conn, agent_id, thread_id = env
    _settings(conn, agent_id)

    class _Gateway:
        async def stream(self, _req: object):
            yield TextDelta(text="新的一天，先挑一件最顺手的小事开始吧。")

    class _Resolved:
        fake = False
        model = "live-model"
        gateway = _Gateway()

    class _Registry:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def resolve(self) -> _Resolved:
            return _Resolved()

    monkeypatch.setattr(
        "polyopus.domains.agents.models.Registry", _Registry,
    )
    assert proactive.proactive_once(conn, now=NINE_AM) == 1
    assert "最顺手的小事" in _assistant_messages(conn, thread_id)[0]
    event = proactive.list_events(conn, "default", "u", agent_id=agent_id)[0]
    assert event["generationSource"] == "model"
    assert event["generationModel"] == "live-model"

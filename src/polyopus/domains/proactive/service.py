"""Proactive care runtime: schedule / idle / emotion / conversation triggers.

This module is the business truth for proactive messages. The embedded worker
only calls `proactive_once`; delivery writes a real assistant message into the
user's latest thread (creating a 主动关怀 thread when needed), records the
event, and raises an in-app notification. Templates are deterministic so the
feature works without a model; no "silent success" is recorded.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import time
from datetime import datetime
from typing import Any, cast

from polyopus.domains.notifications import service as notifications
from polyopus.platform.errors import AppError

NEGATIVE_MOODS = {"anxious", "sad", "tired"}
DISTRESS = re.compile(r"(累|烦|难过|焦虑|压力|失眠|崩溃|不开心|孤独|撑不住|好丧)")
SCHEDULE_WINDOW_SECONDS = 3 * 60 * 60
EMOTION_WINDOW_SECONDS = 48 * 60 * 60
CONVERSATION_WINDOW_SECONDS = 24 * 60 * 60
DAILY_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

SETTINGS_DEFAULTS = {
    "enabled": False,
    "scheduleEnabled": True,
    "dailyTime": "09:00",
    "idleHours": 0,
    "emotionTrigger": True,
    "conversationTrigger": True,
    "cooldownHours": 4,
    "lastRunAt": None,
}


def _now() -> int:
    return int(time.time())


def _iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts)).astimezone().isoformat()


def _settings_view(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return dict(SETTINGS_DEFAULTS)
    return {
        "enabled": bool(row["enabled"]),
        "scheduleEnabled": bool(row["schedule_enabled"]),
        "dailyTime": str(row["daily_time"]),
        "idleHours": int(row["idle_hours"]),
        "emotionTrigger": bool(row["emotion_trigger"]),
        "conversationTrigger": bool(row["conversation_trigger"]),
        "cooldownHours": int(row["cooldown_hours"]),
        "lastRunAt": _iso(row["last_run_at"]),
    }


def get_settings(
    conn: sqlite3.Connection, tenant_id: str, user_id: str, agent_id: str = "",
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM proactive_settings WHERE tenant_id = ? AND user_id = ?"
        " AND agent_id = ?",
        (tenant_id, user_id, agent_id),
    ).fetchone()
    return _settings_view(row)


def set_settings(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    *,
    enabled: bool,
    schedule_enabled: bool,
    daily_time: str,
    idle_hours: int,
    emotion_trigger: bool,
    conversation_trigger: bool,
    cooldown_hours: int,
    agent_id: str = "",
) -> dict[str, Any]:
    if not DAILY_TIME.match(daily_time):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "dailyTime", "reason": "expected_HH:MM"},
        )
    now = _now()
    conn.execute(
        """
        INSERT INTO proactive_settings
          (tenant_id, user_id, agent_id, enabled, schedule_enabled, daily_time,
           idle_hours, emotion_trigger, conversation_trigger, cooldown_hours,
           updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tenant_id, user_id, agent_id) DO UPDATE SET
          enabled = excluded.enabled,
          schedule_enabled = excluded.schedule_enabled,
          daily_time = excluded.daily_time,
          idle_hours = excluded.idle_hours,
          emotion_trigger = excluded.emotion_trigger,
          conversation_trigger = excluded.conversation_trigger,
          cooldown_hours = excluded.cooldown_hours,
          updated_at = excluded.updated_at
        """,
        (
            tenant_id, user_id, agent_id, int(enabled), int(schedule_enabled),
            daily_time, max(0, min(int(idle_hours), 24 * 7)),
            int(emotion_trigger), int(conversation_trigger),
            max(1, min(int(cooldown_hours), 24 * 7)), now,
        ),
    )
    conn.commit()
    return get_settings(conn, tenant_id, user_id, agent_id)


def _event_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "eventId": str(row["event_id"]),
        "trigger": str(row["trigger_kind"]),
        "status": str(row["status"]),
        "threadId": row["thread_id"],
        "messageId": row["message_id"],
        "message": str(row["message"]),
        "reason": row["reason"],
        "createdAt": _iso(row["created_at"]),
    }


def list_events(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    *,
    agent_id: str = "",
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["tenant_id = ?", "user_id = ?"]
    params: list[Any] = [tenant_id, user_id]
    if agent_id:
        where.append("agent_id = ?")
        params.append(agent_id)
    params.extend([max(1, min(limit, 200)), max(0, offset)])
    rows = conn.execute(
        "SELECT event_id, trigger_kind, status, thread_id, message_id, message,"
        " reason, created_at FROM proactive_events WHERE " + " AND ".join(where)
        + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params),
    ).fetchall()
    return [_event_view(row) for row in rows]


def _seen(conn: sqlite3.Connection, tenant_id: str, user_id: str, key: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM proactive_events WHERE tenant_id = ? AND user_id = ?"
        " AND trigger_key = ?",
        (tenant_id, user_id, key),
    ).fetchone() is not None


def _last_event_at(
    conn: sqlite3.Connection, tenant_id: str, user_id: str, agent_id: str,
) -> int | None:
    if agent_id:
        row = conn.execute(
            "SELECT MAX(created_at) FROM proactive_events"
            " WHERE tenant_id = ? AND user_id = ? AND agent_id = ?",
            (tenant_id, user_id, agent_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT MAX(created_at) FROM proactive_events"
            " WHERE tenant_id = ? AND user_id = ?",
            (tenant_id, user_id),
        ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def _last_user_message(
    conn: sqlite3.Connection, tenant_id: str, user_id: str, agent_id: str,
) -> sqlite3.Row | None:
    clause = " AND t.agent_id = ?" if agent_id else ""
    params: list[Any] = [tenant_id, user_id]
    if agent_id:
        params.append(agent_id)
    return cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT m.message_id, m.content, m.created_at FROM messages m"
            " JOIN threads t ON t.tenant_id = m.tenant_id"
            "  AND t.thread_id = m.thread_id"
            " WHERE t.tenant_id = ? AND t.owner_id = ? AND t.status = 'active'"
            " AND t.deleted_at IS NULL AND m.role = 'user' AND m.deleted_at IS NULL"
            + clause
            + " ORDER BY m.created_at DESC, m.id DESC LIMIT 1",
            tuple(params),
        ).fetchone(),
    )


def _latest_negative_emotion(
    conn: sqlite3.Connection, tenant_id: str, user_id: str, agent_id: str,
) -> sqlite3.Row | None:
    clause = " AND (agent_id = ? OR agent_id IS NULL)" if agent_id else ""
    params: list[Any] = [tenant_id, user_id]
    if agent_id:
        params.append(agent_id)
    return cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT id, mood, note, created_at FROM emotion_diaries"
            " WHERE tenant_id = ? AND user_id = ?" + clause
            + " ORDER BY created_at DESC, id DESC LIMIT 1",
            tuple(params),
        ).fetchone(),
    )


def _daily_target(ts: int, daily_time: str) -> int:
    hour, minute = (int(part) for part in daily_time.split(":"))
    local = datetime.fromtimestamp(ts)
    target = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return int(target.timestamp())


def _greeting(ts: int) -> str:
    hour = datetime.fromtimestamp(ts).hour
    if hour < 12:
        return "早上好。今天最想先推进的一件事是什么？我可以先帮你拆成下一步。"
    if hour < 18:
        return "下午好。要不要花一分钟看看今天还剩哪件事最值得推进？"
    return "晚上好。今天辛苦了，需要我帮你把明天要做的事先理一下吗？"


def _emotion_message(mood: str) -> str:
    if mood == "anxious":
        return "看到你今天有点焦虑。要不要先把最挂心的事说出来，我陪你拆成下一步？"
    if mood == "sad":
        return "今天心情不太好也没关系。想聊聊发生了什么吗？不想说也可以，我先陪你安静一会儿。"
    return "看起来你今天有点累。要不要先停一下，把最耗精力的事交给我梳理？"


def _conversation_message() -> str:
    return "听起来最近有点辛苦。要不要说说最占精力的那件事？我可以先帮你理一理。"


def _idle_message() -> str:
    return "有一阵没聊了。之前的事情还需要我继续跟进吗？"


def _plan(
    conn: sqlite3.Connection,
    setting: sqlite3.Row,
    *,
    now: int,
) -> tuple[str, str, str, str] | None:
    """Return (trigger, key, message, reason) for the first due trigger."""
    tenant_id = str(setting["tenant_id"])
    user_id = str(setting["user_id"])
    agent_id = str(setting["agent_id"] or "")
    cooldown = int(setting["cooldown_hours"]) * 3600
    last = _last_event_at(conn, tenant_id, user_id, agent_id)
    if last is not None and now - last < cooldown:
        return None

    if bool(setting["emotion_trigger"]):
        emotion = _latest_negative_emotion(conn, tenant_id, user_id, agent_id)
        if (
            emotion is not None
            and str(emotion["mood"]) in NEGATIVE_MOODS
            and now - int(emotion["created_at"]) <= EMOTION_WINDOW_SECONDS
        ):
            key = f"emotion:{emotion['id']}"
            if not _seen(conn, tenant_id, user_id, key):
                return (
                    "emotion", key, _emotion_message(str(emotion["mood"])),
                    f"情绪日记：{emotion['mood']}",
                )

    user_message = _last_user_message(conn, tenant_id, user_id, agent_id)
    if (
        bool(setting["conversation_trigger"])
        and user_message is not None
        and DISTRESS.search(str(user_message["content"]))
        and now - int(user_message["created_at"]) <= CONVERSATION_WINDOW_SECONDS
    ):
        key = f"conversation:{user_message['message_id']}"
        if not _seen(conn, tenant_id, user_id, key):
            return (
                "conversation", key, _conversation_message(),
                "最近一条用户消息包含压力信号",
            )

    idle_hours = int(setting["idle_hours"])
    if idle_hours > 0 and user_message is not None:
        idle_for = now - int(user_message["created_at"])
        if idle_for >= idle_hours * 3600:
            key = f"idle:{user_message['message_id']}"
            if not _seen(conn, tenant_id, user_id, key):
                return (
                    "idle", key, _idle_message(),
                    f"已 {idle_for // 3600} 小时没有新消息",
                )

    if bool(setting["schedule_enabled"]):
        target = _daily_target(now, str(setting["daily_time"]))
        if target <= now <= target + SCHEDULE_WINDOW_SECONDS:
            day = datetime.fromtimestamp(target).date().isoformat()
            key = f"schedule:{day}"
            if not _seen(conn, tenant_id, user_id, key):
                return (
                    "schedule", key, _greeting(now),
                    f"每日 {setting['daily_time']} 主动问候",
                )
    return None


def _thread_for_delivery(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    agent_id: str,
) -> str:
    clause = " AND agent_id = ?" if agent_id else ""
    params: list[Any] = [tenant_id, user_id]
    if agent_id:
        params.append(agent_id)
    row = conn.execute(
        "SELECT thread_id FROM threads WHERE tenant_id = ? AND owner_id = ?"
        " AND status = 'active' AND deleted_at IS NULL" + clause +
        " ORDER BY COALESCE(last_message_at, updated_at) DESC, id DESC LIMIT 1",
        tuple(params),
    ).fetchone()
    if row is not None:
        return str(row["thread_id"])
    from polyopus.domains.conversations import service as conversations

    thread = conversations.create_thread(
        conn, tenant_id=tenant_id, owner_id=user_id,
        title="主动关怀", agent_id=agent_id or None,
    )
    return thread.thread_id


def _write_message(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    content: str,
    now: int,
) -> str:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM messages"
        " WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    seq = int(row["next_seq"]) if row is not None else 1
    message_id = "msg_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO messages"
        " (tenant_id, message_id, thread_id, turn_id, role, content, status,"
        "  seq, created_at, updated_at)"
        " VALUES (?, ?, ?, NULL, 'assistant', ?, 'completed', ?, ?, ?)",
        (tenant_id, message_id, thread_id, content, seq, now, now),
    )
    conn.execute(
        "UPDATE threads SET last_seq = ?, last_message_at = ?, updated_at = ?,"
        " unread_count = unread_count + 1 WHERE tenant_id = ? AND thread_id = ?",
        (seq, now, now, tenant_id, thread_id),
    )
    return message_id


def _record_event(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    agent_id: str,
    trigger: str,
    key: str,
    message: str,
    reason: str,
    status: str,
    thread_id: str | None,
    message_id: str | None,
    now: int,
) -> dict[str, Any]:
    event_id = "pe_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO proactive_events"
        " (event_id, tenant_id, user_id, agent_id, trigger_kind, trigger_key,"
        "  status, thread_id, message_id, message, reason, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, user_id, trigger_key) DO NOTHING",
        (
            event_id, tenant_id, user_id, agent_id, trigger, key, status,
            thread_id, message_id, message, reason, now,
        ),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM proactive_events WHERE tenant_id = ? AND user_id = ?"
        " AND trigger_key = ?",
        (tenant_id, user_id, key),
    ).fetchone()
    assert row is not None
    return _event_view(row)


def deliver(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    agent_id: str,
    trigger: str,
    key: str,
    message: str,
    reason: str,
    now: int | None = None,
) -> dict[str, Any]:
    """Write the message + event + notification. Failures are recorded, not hidden."""
    ts = now or _now()
    if _seen(conn, tenant_id, user_id, key):
        row = conn.execute(
            "SELECT * FROM proactive_events WHERE tenant_id = ? AND user_id = ?"
            " AND trigger_key = ?",
            (tenant_id, user_id, key),
        ).fetchone()
        assert row is not None
        return _event_view(row)
    thread_id: str | None = None
    message_id: str | None = None
    status = "sent"
    try:
        thread_id = _thread_for_delivery(
            conn, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
        )
        message_id = _write_message(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            content=message, now=ts,
        )
    except Exception as exc:  # noqa: BLE001 - event log keeps the failure
        status = "failed"
        reason = f"{reason}；投递失败：{exc}"
    event = _record_event(
        conn, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
        trigger=trigger, key=key, message=message, reason=reason,
        status=status, thread_id=thread_id, message_id=message_id, now=ts,
    )
    if status == "sent":
        notifications.notify(
            conn, tenant_id=tenant_id, user_id=user_id, kind="system",
            title="主动关怀", body=message,
            link=f"/chat?threadId={thread_id}",
            dedupe_key=f"proactive:{event['eventId']}", now=ts,
        )
        conn.execute(
            "UPDATE proactive_settings SET last_run_at = ?, updated_at = ?"
            " WHERE tenant_id = ? AND user_id = ? AND agent_id = ?",
            (ts, ts, tenant_id, user_id, agent_id),
        )
        conn.commit()
    return event


def proactive_once(
    conn: sqlite3.Connection, *, now: int | None = None,
) -> int:
    """Check every enabled setting and send at most one care message each."""
    ts = now or _now()
    sent = 0
    settings = conn.execute(
        "SELECT * FROM proactive_settings WHERE enabled = 1"
    ).fetchall()
    for setting in settings:
        planned = _plan(conn, setting, now=ts)
        if planned is None:
            continue
        trigger, key, message, reason = planned
        event = deliver(
            conn,
            tenant_id=str(setting["tenant_id"]),
            user_id=str(setting["user_id"]),
            agent_id=str(setting["agent_id"] or ""),
            trigger=trigger, key=key, message=message, reason=reason, now=ts,
        )
        if event["status"] == "sent":
            sent += 1
    return sent


def manual_run(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    *,
    agent_id: str = "",
    now: int | None = None,
) -> dict[str, Any]:
    ts = now or _now()
    message = (
        "这是一次主动关怀测试。需要我帮你梳理一下当前任务，"
        "或者先聊聊最近的状态吗？"
    )
    return deliver(
        conn,
        tenant_id=tenant_id,
        user_id=user_id,
        agent_id=agent_id,
        trigger="manual",
        key=f"manual:{ts}:{secrets.token_hex(3)}",
        message=message,
        reason="用户手动触发",
        now=ts,
    )

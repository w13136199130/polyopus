"""Memory tree: deterministic topic clusters over active atoms.

Atoms stay the source of truth. A topic is a rebuildable projection: active
atoms are grouped by a small rule vocabulary (falling back to the fact subject
or preference object), and each topic keeps a short rule-built summary. A
model-written summary can be layered on later without changing this table.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import time
from typing import Any

from polyopus.domains.memory.api import _ATOM_COLUMNS, _iso, _row_to_atom
from polyopus.platform.errors import AppError

KIND_TOPICS = {
    "preference": "偏好与习惯",
    "fact": "事实与约定",
    "episode": "经历与事件",
    "profile": "用户画像",
    "skill": "技能与方法",
}

# Ordered: first match wins, so broad life/work topics do not swallow tooling.
TOPIC_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("工作与项目", re.compile(r"工作|项目|任务|会议|周报|需求|上线|排期|客户|交付")),
    ("技术与开发", re.compile(
        r"代码|开发|接口|数据库|架构|部署|测试|bug|前端|后端|模型|提示词|仓库|分支",
    )),
    ("偏好与沟通", re.compile(
        r"喜欢|偏好|习惯|风格|回答|沟通|语气|称呼|简洁|中文|英文",
    )),
    ("学习与成长", re.compile(r"学习|课程|读书|考试|知识|论文|研究|练习")),
    ("生活与健康", re.compile(r"健康|运动|睡眠|饮食|情绪|心情|天气|旅行|城市|行程")),
    ("家人与关系", re.compile(r"家人|朋友|孩子|父母|伴侣|同事|团队")),
    ("工具与工作流", re.compile(
        r"文件|工具|插件|浏览器|搜索|工作区|命令|脚本|自动化",
    )),
)

FACT_SUBJECT = re.compile(r"^(.{2,20}?)(?:是|在|为|改为|使用|用的是)")
PREFERENCE_OBJECT = re.compile(
    r"(?:喜欢|偏好|希望|习惯|以后|请用|尽量)(.{2,20})",
)
TITLE_TRIM = re.compile(r"^[\s，。,.!！？?：:；;、\"'“”‘’（）()\[\]【】]+|"
                        r"[\s，。,.!！？?：:；;、\"'“”‘’（）()\[\]【】]+$")


def _now() -> int:
    return int(time.time())


def _scope(agent_id: str | None) -> str:
    return (agent_id or "").strip()


def _clean_title(value: str, *, fallback: str) -> str:
    text = TITLE_TRIM.sub("", value).strip()
    if not text:
        return fallback
    return text[:40]


def topic_title(kind: str, text: str) -> str:
    """Rule-first cluster label; subject/object rules keep titles specific."""
    body = text.strip()
    for label, pattern in TOPIC_RULES:
        if pattern.search(body):
            return label
    if kind == "fact":
        match = FACT_SUBJECT.match(body)
        if match:
            return _clean_title(match.group(1), fallback=KIND_TOPICS["fact"])
    if kind == "preference":
        match = PREFERENCE_OBJECT.search(body)
        if match:
            object_text = _clean_title(
                match.group(1), fallback=KIND_TOPICS["preference"],
            )
            return _clean_title(
                f"偏好：{object_text}", fallback=KIND_TOPICS["preference"],
            )
    return KIND_TOPICS.get(kind, "其他记忆")


def _summary_of(texts: list[str]) -> str:
    parts = [text.strip().rstrip("。") for text in texts[:3] if text.strip()]
    return "；".join(parts)[:240]


def _scope_atoms(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str, owner_id: str,
) -> list[sqlite3.Row]:
    if agent_id:
        return list(conn.execute(
            f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE tenant_id = ?"
            " AND (agent_id = ? OR agent_id = '*')"
            " AND owner_id = ?"
            " AND status = 'active'"
            " ORDER BY updated_at DESC, id DESC",
            (tenant_id, agent_id, owner_id),
        ).fetchall())
    return list(conn.execute(
        f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE tenant_id = ?"
        " AND owner_id = ?"
        " AND status = 'active'"
        " ORDER BY updated_at DESC, id DESC",
        (tenant_id, owner_id),
    ).fetchall())


def rebuild_topics(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    owner_id: str,
    agent_id: str | None = None,
) -> list[dict[str, Any]]:
    """Replace this user's topic projection with a fresh clustering."""
    scope = _scope(agent_id)
    rows = _scope_atoms(conn, tenant_id, scope, owner_id)
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        title = topic_title(str(row["kind"]), str(row["text"]))
        groups.setdefault(title, []).append(row)

    now = _now()
    conn.execute(
        "DELETE FROM memory_topic_atoms WHERE tenant_id = ? AND topic_id IN"
        " (SELECT topic_id FROM memory_topics WHERE tenant_id = ?"
        "  AND owner_id = ? AND agent_id = ?)",
        (tenant_id, tenant_id, owner_id, scope),
    )
    conn.execute(
        "DELETE FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
        " AND agent_id = ?",
        (tenant_id, owner_id, scope),
    )
    for title, atoms in sorted(
        groups.items(), key=lambda item: (-len(item[1]), item[0]),
    ):
        topic_id = "mt_" + secrets.token_hex(8)
        kinds: dict[str, int] = {}
        for atom in atoms:
            kinds[str(atom["kind"])] = kinds.get(str(atom["kind"]), 0) + 1
        dominant = max(kinds.items(), key=lambda item: item[1])[0]
        confidence = sum(float(atom["confidence"]) for atom in atoms) / len(atoms)
        conn.execute(
            """
            INSERT INTO memory_topics
              (topic_id, tenant_id, owner_id, agent_id, title, summary, kind,
               atom_count, confidence, status, built_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
            """,
            (
                topic_id, tenant_id, owner_id, scope, title,
                _summary_of([str(atom["text"]) for atom in atoms]),
                dominant, len(atoms), confidence, now, now, now,
            ),
        )
        conn.executemany(
            "INSERT INTO memory_topic_atoms"
            " (topic_id, atom_id, tenant_id, created_at) VALUES (?, ?, ?, ?)",
            [(topic_id, atom["atom_id"], tenant_id, now) for atom in atoms],
        )
    conn.commit()
    return list_topics(conn, tenant_id, owner_id=owner_id, agent_id=scope)


def _topic_view(
    conn: sqlite3.Connection, tenant_id: str, topic: sqlite3.Row,
) -> dict[str, Any]:
    atoms = conn.execute(
        "SELECT a.* FROM memory_topic_atoms ta"
        " JOIN memory_atoms a ON a.tenant_id = ta.tenant_id"
        "  AND a.atom_id = ta.atom_id"
        " WHERE ta.tenant_id = ? AND ta.topic_id = ? AND a.status = 'active'"
        " ORDER BY a.updated_at DESC, a.id DESC",
        (tenant_id, str(topic["topic_id"])),
    ).fetchall()
    confidence = (
        sum(float(atom["confidence"]) for atom in atoms) / len(atoms)
        if atoms else float(topic["confidence"])
    )
    return {
        "topicId": str(topic["topic_id"]),
        "title": str(topic["title"]),
        "summary": str(topic["summary"]),
        "kind": str(topic["kind"]),
        "atomCount": len(atoms),
        "confidence": confidence,
        "builtAt": _iso(topic["built_at"]),
        "atoms": [_row_to_atom(atom) for atom in atoms],
    }


def list_topics(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    owner_id: str,
    agent_id: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    scope = _scope(agent_id)
    rows = conn.execute(
        "SELECT topic_id, title, summary, kind, atom_count, confidence, built_at"
        " FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
        " AND agent_id = ? AND status = 'active'"
        " ORDER BY atom_count DESC, built_at DESC, title LIMIT ? OFFSET ?",
        (tenant_id, owner_id, scope, max(1, min(limit, 500)), max(0, offset)),
    ).fetchall()
    return [
        view for row in rows
        if (view := _topic_view(conn, tenant_id, row))["atomCount"] > 0
    ]


def update_topic(
    conn: sqlite3.Connection,
    tenant_id: str,
    topic_id: str,
    *,
    owner_id: str,
    title: str | None = None,
    summary: str | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
        " AND topic_id = ?",
        (tenant_id, owner_id, topic_id),
    ).fetchone()
    if row is None:
        return None
    sets: list[str] = ["updated_at = ?"]
    params: list[Any] = [_now()]
    if title is not None:
        clean = _clean_title(title, fallback="")
        if not clean:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "title", "reason": "required"},
            )
        duplicate = conn.execute(
            "SELECT 1 FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
            " AND agent_id = ? AND title = ? AND topic_id != ?",
            (tenant_id, owner_id, str(row["agent_id"]), clean, topic_id),
        ).fetchone()
        if duplicate:
            raise AppError(
                "CONFLICT", details={"field": "title", "reason": "title_taken"},
            )
        sets.append("title = ?")
        params.append(clean)
    if summary is not None:
        sets.append("summary = ?")
        params.append(summary.strip()[:500])
    conn.execute(
        f"UPDATE memory_topics SET {', '.join(sets)}"
        " WHERE tenant_id = ? AND owner_id = ? AND topic_id = ?",
        (*params, tenant_id, owner_id, topic_id),
    )
    conn.commit()
    updated = conn.execute(
        "SELECT * FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
        " AND topic_id = ?",
        (tenant_id, owner_id, topic_id),
    ).fetchone()
    assert updated is not None
    return _topic_view(conn, tenant_id, updated)


def delete_topic(
    conn: sqlite3.Connection, tenant_id: str, topic_id: str, *, owner_id: str,
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
        " AND topic_id = ?",
        (tenant_id, owner_id, topic_id),
    ).fetchone()
    if row is None:
        return False
    conn.execute(
        "DELETE FROM memory_topic_atoms WHERE tenant_id = ? AND topic_id = ?",
        (tenant_id, topic_id),
    )
    conn.execute(
        "DELETE FROM memory_topics WHERE tenant_id = ? AND owner_id = ?"
        " AND topic_id = ?",
        (tenant_id, owner_id, topic_id),
    )
    conn.commit()
    return True

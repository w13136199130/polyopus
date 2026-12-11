"""Read-only semantic workspace documents.

These are projections, never a second authority: expert config, account profile
and the memory service stay editable in their own pages. The workspace only
shows a stable, Octop-like document set next to the sandbox files.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from polyopus.domains.agents import files as agent_files
from polyopus.domains.identity.service import User
from polyopus.domains.memory import api as memory_service

MEMORY_KINDS = (
    ("fact", "事实"),
    ("preference", "偏好"),
    ("episode", "经历"),
    ("profile", "画像"),
    ("skill", "技能"),
)


def _doc(
    name: str,
    title: str,
    content: str,
    source: str,
    authority: str,
    *,
    edit_path: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "title": title,
        "content": content,
        "source": source,
        "authority": authority,
        "editPath": edit_path,
        "editable": edit_path is not None,
    }


def _agents_doc(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> dict[str, Any]:
    content = ""
    rows = agent_files.list_files(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        workspace_root=workspace_root,
    )
    for row in rows:
        if row.get("name") == "AGENTS.md":
            content = str(row.get("content") or "")
            break
    if not content.strip():
        content = "# AGENTS.md\n\n_该专家还没有 AGENTS.md 配置。_"
    return _doc(
        "AGENTS.md", "专家工作说明", content, "expert_config", "agent",
        edit_path=f"/agents?agent={agent_id}",
    )


def _user_doc(user: User) -> dict[str, Any]:
    roles = "、".join(user.roles) or "—"
    content = "\n".join([
        "# USER.md",
        "",
        "> 由账号资料生成；修改请到「个性化 → 文件视图」或账号设置。",
        "",
        f"- 用户名：{user.username}",
        f"- 显示名：{user.display_name or '—'}",
        f"- 租户：{user.tenant_id}",
        f"- 角色：{roles}",
        "",
    ])
    return _doc(
        "USER.md", "用户档案", content, "user_profile", "profile",
        edit_path="/settings?tab=account",
    )


def _memory_doc(
    conn: sqlite3.Connection, tenant_id: str, owner_id: str,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while len(items) < 500:
        page, cursor = memory_service.list_atoms(
            conn, tenant_id, owner_id=owner_id, status="active",
            cursor=cursor, limit=100,
        )
        items.extend(page)
        if not cursor:
            break
    lines = [
        "# MEMORY.md",
        "",
        "> 由记忆服务生成（仅 active）；编辑请到「个性化 → 记忆」。",
        "",
    ]
    if not items:
        lines.extend(["_暂无记忆。_", ""])
    else:
        for kind, label in MEMORY_KINDS:
            group = [item for item in items if item.get("kind") == kind]
            if not group:
                continue
            lines.extend([f"## {label}（{len(group)}）", ""])
            for item in group:
                meta = (
                    f"置信 {float(item.get('confidence', 0)):.2f}"
                    f" · 来源 {item.get('source', '')}"
                )
                lines.append(f"- {item.get('text', '')}（{meta}）")
            lines.append("")
    return _doc(
        "MEMORY.md", "长期记忆", "\n".join(lines), "memory", "memory",
        edit_path="/personalization?tab=memory",
    )


def _unavailable(name: str, title: str, note: str) -> dict[str, Any]:
    return _doc(
        name, title, f"# {name}\n\n_尚未接入：{note}_", "unavailable", "none",
    )


def build_docs(
    conn: sqlite3.Connection, *, user: User, workspace_root: Path | None,
    agent_id: str | None,
) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    if agent_id:
        docs.append(_agents_doc(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        ))
    docs.append(_user_doc(user))
    docs.append(_memory_doc(conn, user.tenant_id, user.user_id))
    docs.append(_unavailable(
        "BOOTSTRAP.md", "初始化说明",
        "工作区初始化流程随 v1.1 提供。",
    ))
    docs.append(_unavailable(
        "PROACTIVE.md", "主动行为规则",
        "主动消息与推荐话题规则随 v1.1 提供。",
    ))
    return docs

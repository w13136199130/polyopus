"""Experts (agents) with draft/publish versioning (V1-11).

`agent_versions.version = 0` is the mutable draft. Publishing copies the
draft into the next immutable version and flips `is_current`; a thread pins
the `agent_versions.id` at creation, so later publishes never move old turns.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, cast

from polyopus.domains.agents import persona as mbti_persona
from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.audit import service as audit
from polyopus.domains.storage import service as storage_service
from polyopus.platform.errors import AppError

TENANT = "default"
MBTI_CODES = mbti_persona.MBTI_TYPES

BUILTIN_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "general",
        "name": "通用助手",
        "description": "日常问答、写作与整理。",
        "systemPrompt": "你是一个严谨、简洁的中文助手。",
        "model": "",
        "emoji": "🤖",
        "tier": "basic",
        "tags": ["通用", "写作"],
        "version": "1.0.0",
        "quickPrompts": ["帮我整理会议纪要", "写一封简洁的邮件"],
        "requiredTools": ["fs.read"],
    },
    {
        "id": "engineer",
        "name": "工程助手",
        "description": "读代码、改文件、跑测试。",
        "systemPrompt": "你是资深工程师；先读代码再改动，保持变更最小。",
        "model": "",
        "emoji": "🛠️",
        "tier": "standard",
        "tags": ["工程", "代码"],
        "version": "1.0.0",
        "quickPrompts": ["看看这个报错怎么修", "给这个函数补测试"],
        "requiredTools": ["fs.read", "fs.edit", "shell.exec"],
    },
    {
        "id": "analyst",
        "name": "数据分析",
        "description": "指标拆解、用量与成本分析。",
        "systemPrompt": "你是数据分析师；给结论前先列出数据口径。",
        "model": "",
        "emoji": "📊",
        "tier": "standard",
        "tags": ["数据", "分析"],
        "version": "1.0.0",
        "quickPrompts": ["分析最近 7 天用量", "对比两个版本的指标"],
        "requiredTools": ["fs.read", "knowledge.search"],
    },
    {
        "id": "writer",
        "name": "写作助手",
        "description": "把零散材料整理成可交付的文档。",
        "systemPrompt": "你是文档编辑；先确认读者和结论，再组织结构，避免空话。",
        "model": "",
        "emoji": "📝",
        "tier": "basic",
        "tags": ["写作", "文档"],
        "version": "1.0.0",
        "quickPrompts": ["把材料写成周报", "润色这段文字"],
        "requiredTools": ["fs.read", "fs.write"],
    },
    {
        "id": "ops",
        "name": "运维助手",
        "description": "排障、发布检查与运行手册。",
        "systemPrompt": "你是运维工程师；先看日志和最近变更，给出可回滚的操作步骤。",
        "model": "",
        "emoji": "🚦",
        "tier": "standard",
        "tags": ["运维", "排障"],
        "version": "1.0.0",
        "quickPrompts": ["列出最近失败的任务", "给出回滚步骤"],
        "requiredTools": ["fs.read", "shell.exec", "web.search"],
    },
    {
        "id": "researcher",
        "name": "研究助手",
        "description": "收集来源、对比观点并给出证据。",
        "systemPrompt": "你是研究助理；区分事实、推断和未知，引用来源并标注时间。",
        "model": "",
        "emoji": "🔬",
        "tier": "standard",
        "tags": ["研究", "分析"],
        "version": "1.0.0",
        "quickPrompts": ["查资料并给出处", "对比三个方案的优缺点"],
        "requiredTools": ["web.search", "web.fetch", "knowledge.search"],
    },
)

def _now() -> int:
    return int(time.time())


def _status(row: sqlite3.Row) -> str:
    if str(row["status"]) == "disabled":
        return "disabled"
    return "draft" if row["published_version"] is None else "published"


def _draft_config(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT config_json FROM agent_versions WHERE agent_id = ? AND version = 0",
        (agent_id,),
    ).fetchone()
    return cast(dict[str, Any], json.loads(row[0])) if row is not None and row[0] else {}


def _current_config(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT config_json FROM agent_versions WHERE agent_id = ? "
        "AND is_current = 1 ORDER BY version DESC LIMIT 1", (agent_id,),
    ).fetchone()
    if row is not None:
        return cast(dict[str, Any], json.loads(row[0] or "{}"))
    return _draft_config(conn, agent_id)


def _view(
    conn: sqlite3.Connection, row: sqlite3.Row,
    *, backend_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    config = _current_config(conn, str(row["agent_id"]))
    draft = _draft_config(conn, str(row["agent_id"]))
    return {
        "id": row["agent_id"],
        "agentId": row["agent_id"],
        "name": row["name"],
        "description": row["description"],
        "status": _status(row),
        "version": int(row["published_version"] or 0),
        "model": row["model"] or config.get("model"),
        # CAP-25: legacy read-only field; new drafts never write it.
        "tools": list(config.get("tools") or []),
        "knowledge": list(config.get("knowledge") or []),
        "systemPrompt": config.get("systemPrompt") or "",
        "draftSystemPrompt": draft.get("systemPrompt") or "",
        "draftModel": draft.get("model") or "",
        "avatar": str(row["avatar"] or ""),
        "color": str(draft.get("color") or config.get("color") or ""),
        "tagline": str(draft.get("tagline") or config.get("tagline") or ""),
        "mbti": str(draft.get("mbti") or config.get("mbti") or ""),
        "visibility": str(row["visibility"] or "private"),
        "createdBy": str(row["created_by"] or ""),
        "storageBackendId": str(row["storage_backend_id"] or ""),
        "storageBackend": (
            backend_names.get(str(row["storage_backend_id"] or ""), storage_service.DEFAULT_NAME)
            if backend_names is not None else storage_service.backend_name(
                conn, tenant_id=str(row["tenant_id"]),
                backend_id=str(row["storage_backend_id"] or ""),
            )
        ),
        "orchestrationMode": str(config.get("orchestrationMode") or "auto"),
        "orchestrationBudget": (
            config.get("orchestrationBudget")
            if isinstance(config.get("orchestrationBudget"), dict) else {}
        ),
        "market": config.get("market") if isinstance(config.get("market"), dict) else None,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def get_agent(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM agents WHERE tenant_id = ? AND agent_id = ?"
        " AND deleted_at IS NULL", (tenant_id, agent_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    return _view(conn, row)


def ensure_access(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    user_id: str, write: bool = False,
) -> sqlite3.Row:
    """Owner-only writes; shared experts stay readable but immutable."""
    row = conn.execute(
        "SELECT created_by, visibility FROM agents WHERE tenant_id = ?"
        " AND agent_id = ? AND deleted_at IS NULL",
        (tenant_id, agent_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    owner = str(row["created_by"] or "")
    visibility = str(row["visibility"] or "private")
    allowed = owner == user_id or (not write and visibility == "all")
    if not allowed and not write:
        from polyopus.domains.identity import grants as grant_service

        allowed = grant_service.has_view(
            conn, tenant_id=tenant_id, resource_type="agent",
            resource_key=agent_id, user_id=user_id,
        )
    if not allowed:
        # Hide existence from users who cannot see the expert.
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    return cast(sqlite3.Row, row)


def list_agents(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    status: str | None = None,
    q: str | None = None,
    limit: int = 100,
    viewer_id: str | None = None,
    see_all: bool = False,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM agents WHERE tenant_id = ? AND deleted_at IS NULL"
    params: list[object] = [tenant_id]
    if viewer_id is not None and not see_all:
        sql += (
            " AND (visibility != 'private' OR created_by = ? OR EXISTS ("
            " SELECT 1 FROM resource_grants g"
            " WHERE g.tenant_id = agents.tenant_id"
            "   AND g.resource_type = 'agent'"
            "   AND g.resource_key = agents.agent_id"
            "   AND g.permission = 'view' AND g.effect = 'allow'"
            "   AND (g.expires_at IS NULL OR g.expires_at > ?)"
            "   AND ((g.principal_type = 'user' AND g.principal_id = ?)"
            "     OR (g.principal_type = 'group' AND EXISTS ("
            "       SELECT 1 FROM group_members gm"
            "        WHERE gm.group_id = g.principal_id"
            "          AND gm.user_id = ?)))))"
        )
        params.extend([
            viewer_id, int(time.time()), viewer_id, viewer_id,
        ])
    if q:
        sql += " AND (name LIKE ? OR COALESCE(description, '') LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(limit, 200)))
    rows = conn.execute(sql, params).fetchall()
    backend_names = {
        str(entry["backend_id"]): str(entry["name"])
        for entry in conn.execute(
            "SELECT backend_id, name FROM storage_backends WHERE tenant_id = ?",
            (tenant_id,),
        ).fetchall()
    }
    views = [_view(conn, row, backend_names=backend_names) for row in rows]
    if status:
        views = [view for view in views if view["status"] == status]
    return views


def _effective_max_agents(
    conn: sqlite3.Connection, tenant_id: str, user_id: str,
) -> int | None:
    try:
        row = conn.execute(
            "SELECT max_agents FROM users WHERE tenant_id = ? AND user_id = ?"
            " AND deleted_at IS NULL",
            (tenant_id, user_id),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None and row[0] is not None:
        return int(row[0])
    from polyopus.domains.identity import rbac

    return cast(
        int | None,
        rbac.user_policy(conn, tenant_id, user_id)["maxAgents"],
    )


def _enforce_storage_policy(
    conn: sqlite3.Connection, *,
    tenant_id: str, user_id: str, backend_id: str | None,
) -> None:
    from polyopus.domains.identity import rbac

    policy = rbac.user_policy(conn, tenant_id, user_id)
    allowed_kinds = policy["allowedBackendTypes"]
    allowed_roots = policy["storageRoots"]
    if allowed_kinds is None and allowed_roots is None:
        return
    if not backend_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "storageBackendId",
                "reason": "required_by_role_policy",
            },
        )
    backend = storage_service.get_backend(
        conn, tenant_id=tenant_id, backend_id=backend_id,
    )
    kind = str(backend["kind"])
    if allowed_kinds is not None and kind not in allowed_kinds:
        raise AppError(
            "FORBIDDEN",
            details={
                "field": "storageBackendId",
                "reason": "backend_type_not_allowed",
            },
        )
    if kind == "local" and allowed_roots is not None:
        root = str(backend["config"].get("rootDir") or "").strip()
        if not root:
            raise AppError(
                "FORBIDDEN",
                details={
                    "field": "storageBackendId",
                    "reason": "storage_root_not_allowed",
                },
            )
        resolved = Path(root).expanduser().resolve()
        allowed = [
            Path(item).expanduser().resolve() for item in allowed_roots
        ]
        if not any(resolved == base or base in resolved.parents for base in allowed):
            raise AppError(
                "FORBIDDEN",
                details={
                    "field": "storageBackendId",
                    "reason": "storage_root_not_allowed",
                },
            )


def create_agent(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    created_by: str,
    name: str,
    description: str | None = None,
    model: str | None = None,
    system_prompt: str | None = None,
    storage_backend_id: str | None = None,
    workspace_root: Path | None = None,
    orchestration_mode: str | None = None,
    orchestration_budget: dict[str, Any] | None = None,
) -> dict[str, Any]:
    name = name.strip()
    if not name:
        raise AppError("VALIDATION_FAILED", details={"name": "required"})
    max_agents = _effective_max_agents(conn, tenant_id, created_by)
    if max_agents is not None:
        used = conn.execute(
            "SELECT COUNT(*) FROM agents WHERE tenant_id = ? AND created_by = ? "
            "AND deleted_at IS NULL",
            (tenant_id, created_by),
        ).fetchone()
        if used is not None and int(used[0]) >= max_agents:
            raise AppError(
                "CONFLICT",
                details={
                    "reason": "agent_limit_reached",
                    "maxAgents": max_agents,
                },
            )
    agent_id = "ag_" + secrets.token_hex(8)
    now = _now()
    binding = storage_service.validate_binding(
        conn, tenant_id=tenant_id, backend_id=storage_backend_id,
    )
    _enforce_storage_policy(
        conn, tenant_id=tenant_id, user_id=created_by, backend_id=binding,
    )
    # CAP-25: `tools` used to live here but the live source is tool_settings;
    # it is no longer written. `knowledge` remains the expert-default KB list.
    config: dict[str, Any] = {
        "systemPrompt": system_prompt or "",
        "model": model or "",
        "knowledge": [],
    }
    if orchestration_mode is not None:
        if orchestration_mode not in ("off", "ask", "auto"):
            raise AppError(
                "VALIDATION_FAILED", details={"field": "orchestrationMode"},
            )
        config["orchestrationMode"] = orchestration_mode
    if orchestration_budget is not None:
        config["orchestrationBudget"] = orchestration_budget
    params = (
        tenant_id, agent_id, name, description, model, binding,
        created_by, now, now,
    )
    sql = (
        "INSERT INTO agents (tenant_id, agent_id, name, description, model,"
        " backend, storage_backend_id, status, visibility, draft_version,"
        " created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'builtin', ?, 'draft', 'private', 0, ?, ?, ?)"
    )
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        # Legacy soft-deleted rows still own their old unique name. Free it
        # before retrying so deleting an expert really releases the name.
        freed = conn.execute(
            "UPDATE agents SET name = name || ' · deleted-' || agent_id"
            " WHERE tenant_id = ? AND name = ? AND deleted_at IS NOT NULL",
            (tenant_id, name),
        )
        if freed.rowcount == 0:
            raise AppError("CONFLICT", details={"reason": "agent_name_taken"}) from exc
        try:
            conn.execute(sql, params)
        except sqlite3.IntegrityError as retry_exc:
            raise AppError(
                "CONFLICT", details={"reason": "agent_name_taken"},
            ) from retry_exc
    conn.execute(
        "INSERT INTO agent_versions (tenant_id, agent_id, version, config_json,"
        " published_at, is_current) VALUES (?, ?, 0, ?, ?, 0)",
        (tenant_id, agent_id, json.dumps(config, ensure_ascii=False), now),
    )
    conn.commit()
    # Every expert starts with the built-in 通用子智能体; users may edit/delete it.
    from polyopus.domains.subagents import service as subagent_service

    subagent_service.ensure_default_subagent(
        conn, tenant_id=tenant_id, agent_id=agent_id, by=created_by,
    )
    # CAP-12: explicit least-privilege baseline; later tools default to off.
    from polyopus.domains.tools import service as tools_service

    tools_service.seed_agent_defaults(
        conn, tenant_id=tenant_id, agent_id=agent_id,
    )
    # No files yet: the draft dir is materialised on the first file write so
    # "missing dir" can still mean "legacy DB rows" during migration.
    return get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)


def set_agent_market(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str,
    market: dict[str, Any],
) -> None:
    """Persist expert-market provenance in the draft config."""
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    config = _draft_config(conn, agent_id)
    config["market"] = market
    conn.execute(
        "UPDATE agent_versions SET config_json = ? WHERE agent_id = ?"
        " AND version = 0",
        (json.dumps(config, ensure_ascii=False), agent_id),
    )
    conn.commit()


def update_agent(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str,
    name: str | None = None,
    description: str | None = None,
    model: str | None = None,
    system_prompt: str | None = None,
    status: str | None = None,
    avatar: str | None = None,
    color: str | None = None,
    tagline: str | None = None,
    mbti: str | None = None,
    visibility: str | None = None,
    storage_backend_id: str | None = None,
    knowledge: list[str] | None = None,
    orchestration_mode: str | None = None,
    orchestration_budget: dict[str, Any] | None = None,
    by: str = "system",
) -> dict[str, Any]:
    current = get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    before_knowledge = (
        list(_draft_config(conn, agent_id).get("knowledge") or [])
        if knowledge is not None else None
    )
    updates: list[str] = []
    params: list[object] = []
    clean_knowledge: list[str] | None = None
    if knowledge is not None:
        clean_knowledge = []
        for raw in knowledge:
            kb_id = str(raw).strip()
            if kb_id and kb_id not in clean_knowledge:
                clean_knowledge.append(kb_id)
        if clean_knowledge:
            marks = ",".join("?" for _ in clean_knowledge)
            rows = conn.execute(
                "SELECT kb_id FROM knowledge_bases WHERE tenant_id = ?"
                " AND deleted_at IS NULL"
                f" AND kb_id IN ({marks})",
                (tenant_id, *clean_knowledge),
            ).fetchall()
            found = {str(row[0]) for row in rows}
            missing = [kb for kb in clean_knowledge if kb not in found]
            if missing:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "knowledge", "unknown": missing},
                )
    if name is not None:
        updates.append("name = ?")
        params.append(name.strip())
    if description is not None:
        updates.append("description = ?")
        params.append(description)
    if model is not None:
        updates.append("model = ?")
        params.append(model)
    if avatar is not None:
        clean_avatar = avatar.strip()
        if clean_avatar.startswith("data:"):
            if len(clean_avatar) > 380_000 or not clean_avatar.startswith(
                ("data:image/png;base64,", "data:image/jpeg;base64,",
                 "data:image/webp;base64,")
            ):
                raise AppError("VALIDATION_FAILED", details={"field": "avatar"})
        else:
            clean_avatar = clean_avatar[:16]
        updates.append("avatar = ?")
        params.append(clean_avatar)
    if visibility is not None:
        if visibility not in ("private", "all"):
            raise AppError("VALIDATION_FAILED", details={"field": "visibility"})
        updates.append("visibility = ?")
        params.append(visibility)
    if storage_backend_id is not None:
        binding = storage_service.validate_binding(
            conn, tenant_id=tenant_id, backend_id=storage_backend_id,
        )
        _enforce_storage_policy(
            conn, tenant_id=tenant_id,
            user_id=str(current.get("createdBy") or ""),
            backend_id=binding,
        )
        updates.append("storage_backend_id = ?")
        params.append(binding)
    if color is not None:
        value = color.strip()
        if value and (len(value) != 7 or not value.startswith("#")):
            raise AppError("VALIDATION_FAILED", details={"field": "color"})
    if status is not None:
        if status not in ("draft", "published", "disabled"):
            raise AppError("VALIDATION_FAILED", details={"status": status})
        if status == "published":
            row = conn.execute(
                "SELECT published_version FROM agents WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            if row is None or row[0] is None:
                raise AppError("CONFLICT", details={"reason": "publish_first"})
        updates.append("status = ?")
        params.append(status)
    if (
        name is not None or model is not None or system_prompt is not None
        or color is not None or tagline is not None or mbti is not None
        or knowledge is not None or orchestration_mode is not None
        or orchestration_budget is not None
    ):
        config = _draft_config(conn, agent_id)
        if knowledge is not None:
            config["knowledge"] = clean_knowledge or []
        if model is not None:
            config["model"] = model
        if system_prompt is not None:
            config["systemPrompt"] = system_prompt
        if color is not None:
            if color.strip():
                config["color"] = color.strip()
            else:
                config.pop("color", None)
        if tagline is not None:
            clean_tagline = tagline.strip()[:160]
            if clean_tagline:
                config["tagline"] = clean_tagline
            else:
                config.pop("tagline", None)
        if mbti is not None:
            clean_mbti = mbti.strip().upper()
            if clean_mbti and clean_mbti not in MBTI_CODES:
                raise AppError("VALIDATION_FAILED", details={"field": "mbti"})
            if clean_mbti:
                config["mbti"] = clean_mbti
            else:
                config.pop("mbti", None)
        if orchestration_mode is not None:
            if orchestration_mode not in ("off", "ask", "auto"):
                raise AppError(
                    "VALIDATION_FAILED", details={"field": "orchestrationMode"},
                )
            config["orchestrationMode"] = orchestration_mode
        if orchestration_budget is not None:
            config["orchestrationBudget"] = orchestration_budget
        conn.execute(
            "UPDATE agent_versions SET config_json = ? WHERE agent_id = ?"
            " AND version = 0",
            (json.dumps(config, ensure_ascii=False), agent_id),
        )
    if (
        updates or system_prompt is not None or color is not None
        or tagline is not None or mbti is not None or knowledge is not None
        or orchestration_mode is not None or orchestration_budget is not None
    ):
        updates.append("updated_at = ?")
        params.append(_now())
        updates.append("version = version + 1")
        params.append(agent_id)
        try:
            conn.execute(
                f"UPDATE agents SET {', '.join(updates)} WHERE agent_id = ?",
                params,
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("CONFLICT", details={"reason": "agent_name_taken"}) from exc
    conn.commit()
    if knowledge is not None:
        audit.record_capability_change(
            conn,
            action="agent.knowledge_update",
            tenant_id=tenant_id,
            actor_id=by,
            resource_type="agent",
            resource_id=agent_id,
            before=before_knowledge or [],
            after=clean_knowledge or [],
            extra={"kbIds": clean_knowledge or []},
        )
    return get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)


def _draft_version_id(conn: sqlite3.Connection, agent_id: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM agent_versions WHERE agent_id = ? AND version = 0",
        (agent_id,),
    ).fetchone()
    return str(row[0]) if row is not None else None


def _manifest_for(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str,
    version_id: str | None,
    workspace_root: Path | None,
) -> dict[str, object]:
    from polyopus.domains.capabilities import manifest as capability_manifest
    from polyopus.domains.capabilities.resolver import resolve_capabilities

    resolved = resolve_capabilities(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        version_id=version_id,
        workspace_root=workspace_root,
    )
    return capability_manifest.build_manifest(resolved)


def _publish_problems(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str,
    manifest: dict[str, object],
    workspace_root: Path | None,
) -> list[str]:
    """Block publish on a corrupt manifest or a binding that no longer exists."""
    from polyopus.domains.capabilities import manifest as capability_manifest

    problems = list(capability_manifest.validate_manifest(manifest))
    problems.extend(capability_manifest.validate_against_registry(manifest))

    skills = manifest.get("skills")
    if workspace_root is not None and isinstance(skills, list):
        from polyopus.domains.skills import service as skills_service

        known = skills_service.all_skills(workspace_root, tenant_id=tenant_id)
        problems.extend(
            f"skill_missing:{skill_id}"
            for skill_id in skills if str(skill_id) not in known
        )

    kb_ids = manifest.get("knowledge")
    if isinstance(kb_ids, list) and kb_ids:
        placeholders = ",".join("?" for _ in kb_ids)
        rows = conn.execute(
            "SELECT kb_id FROM knowledge_bases WHERE tenant_id = ?"
            " AND deleted_at IS NULL"
            f" AND kb_id IN ({placeholders})",
            (tenant_id, *[str(item) for item in kb_ids]),
        ).fetchall()
        found = {str(row[0]) for row in rows}
        problems.extend(
            f"knowledge_missing:{kb_id}"
            for kb_id in kb_ids if str(kb_id) not in found
        )

    # CAP-24: a catalog-installed subagent must still exist upstream before
    # its frozen wording is published.
    from polyopus.domains.subagents import catalog as subagent_catalog

    rows = conn.execute(
        "SELECT subagent_id, catalog_id FROM subagents"
        " WHERE tenant_id = ? AND agent_id = ? AND enabled = 1"
        " AND catalog_id IS NOT NULL",
        (tenant_id, agent_id),
    ).fetchall()
    for row in rows:
        catalog_id = str(row["catalog_id"])
        if subagent_catalog.get_entry(catalog_id) is None:
            problems.append(
                f"subagent_catalog_missing:{row['subagent_id']}:{catalog_id}",
            )
    return problems


def publish_agent(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str, by: str,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM agents WHERE tenant_id = ? AND agent_id = ?"
        " AND deleted_at IS NULL", (tenant_id, agent_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    manifest = _manifest_for(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        version_id=_draft_version_id(conn, agent_id),
        workspace_root=workspace_root,
    )
    problems = _publish_problems(
        conn, tenant_id=tenant_id, agent_id=agent_id, manifest=manifest,
        workspace_root=workspace_root,
    )
    if problems:
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": problems[:20]},
        )
    from polyopus.domains.capabilities import manifest as capability_manifest

    config = _draft_config(conn, agent_id)
    files = {str(item["name"]): str(item["content"])
             for item in conn.execute(
                 "SELECT name, content FROM agent_files WHERE tenant_id = ? "
                 "AND agent_id = ? ORDER BY name", (tenant_id, agent_id),
             ).fetchall()}
    if workspace_root is not None:
        from polyopus.domains.skills import service as skill_service

        on_disk = agent_workspace.read_draft_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        if on_disk is not None:
            files = on_disk
        files.update(skill_service.binding_files(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        ))
    next_version = int(row["published_version"] or 0) + 1
    now = _now()
    conn.execute(
        "UPDATE agent_versions SET is_current = 0 WHERE agent_id = ? AND is_current = 1",
        (agent_id,),
    )
    conn.execute(
        "INSERT INTO agent_versions (tenant_id, agent_id, version, config_json,"
        " files_json, capabilities_json, published_by, published_at, is_current)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
        (tenant_id, agent_id, next_version,
         json.dumps(config, ensure_ascii=False),
         json.dumps(files, ensure_ascii=False),
         capability_manifest.canonical_json(manifest), by, now),
    )
    # The workspace draft is authoritative: publish also refreshes the DB
    # index so list/version APIs and the next rollback see the same files.
    conn.execute(
        "DELETE FROM agent_files WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    for name, content in files.items():
        if "/" in name:
            continue  # skills live in the snapshot, not the flat file index
        conn.execute(
            "INSERT INTO agent_files (tenant_id, agent_id, name, content, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (tenant_id, agent_id, name, content, now),
        )
    conn.execute(
        "UPDATE agents SET published_version = ?, draft_version = ?,"
        " status = 'published', updated_at = ?, version = version + 1"
        " WHERE agent_id = ?",
        (next_version, next_version, now, agent_id),
    )
    conn.commit()
    agent_workspace.sync_best_effort(
        conn, tenant_id=tenant_id, agent_id=agent_id, workspace_root=workspace_root,
    )
    agent_workspace.publish_version_best_effort(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        version=next_version, files=files,
    )
    return get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)


def publish_diff(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Draft manifest vs the current published snapshot.

    Old versions published before CAP-08 have no `capabilities_json`; the
    response marks those as `source="live"` instead of pretending they were
    frozen.
    """
    from polyopus.domains.capabilities import manifest as capability_manifest

    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    draft_id = _draft_version_id(conn, agent_id)
    if draft_id is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    draft_manifest = _manifest_for(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        version_id=draft_id, workspace_root=workspace_root,
    )
    published_row = conn.execute(
        "SELECT id, version, capabilities_json FROM agent_versions"
        " WHERE tenant_id = ? AND agent_id = ? AND is_current = 1"
        " ORDER BY version DESC LIMIT 1",
        (tenant_id, agent_id),
    ).fetchone()

    published: dict[str, Any] | None = None
    published_manifest: dict[str, object] = {}
    if published_row is not None:
        raw = published_row["capabilities_json"]
        stored = capability_manifest.manifest_from_text(
            str(raw) if raw else None,
        )
        source = "snapshot"
        if stored is None:
            stored = _manifest_for(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                version_id=str(published_row["id"]),
                workspace_root=workspace_root,
            )
            source = "live"
        published_manifest = stored
        published = {
            "versionId": str(published_row["id"]),
            "version": int(published_row["version"]),
            "hash": capability_manifest.capabilities_hash(stored),
            "source": source,
            "manifest": stored,
        }

    return {
        "agentId": agent_id,
        "draft": {
            "versionId": draft_id,
            "hash": capability_manifest.capabilities_hash(draft_manifest),
            "manifest": draft_manifest,
        },
        "published": published,
        "diffs": list(
            capability_manifest.manifest_diff(
                published_manifest, draft_manifest,
            )
        ),
    }


def delete_agent(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None = None,
    by: str = "system",
) -> None:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    now = _now()
    channels = conn.execute(
        "SELECT channel_id FROM agent_channels WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    ).fetchall()
    subagents = conn.execute(
        "SELECT COUNT(*) FROM subagents WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    ).fetchone()
    threads = conn.execute(
        "SELECT COUNT(*) FROM threads WHERE tenant_id = ? AND agent_id = ?"
        " AND status = 'active'",
        (tenant_id, agent_id),
    ).fetchone()
    conn.execute(
        "UPDATE agents SET deleted_at = ?, updated_at = ?, version = version + 1,"
        " name = name || ' · deleted-' || agent_id"
        " WHERE tenant_id = ? AND agent_id = ?",
        (now, now, tenant_id, agent_id),
    )
    # CAP-21: cascade the capability bindings; history stays for audit.
    conn.execute(
        "DELETE FROM agent_channels WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    conn.execute(
        "DELETE FROM subagents WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    conn.execute(
        "DELETE FROM agent_files WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    conn.execute(
        "UPDATE threads SET status = 'archived', updated_at = ?"
        " WHERE tenant_id = ? AND agent_id = ? AND status = 'active'",
        (now, tenant_id, agent_id),
    )
    conn.commit()
    audit.record(
        conn,
        action="agent.delete",
        result="ok",
        tenant_id=tenant_id,
        actor_id=by,
        resource_type="agent",
        resource_id=agent_id,
        detail={
            "channels": [str(row["channel_id"]) for row in channels],
            "subagents": int(subagents[0]) if subagents is not None else 0,
            "archivedThreads": int(threads[0]) if threads is not None else 0,
        },
    )
    agent_workspace.purge_best_effort(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id,
    )


def pin_version(conn: sqlite3.Connection, *, tenant_id: str, agent_id: str) -> str:
    """The agent_versions.id a new thread must pin; published wins over draft."""
    row = conn.execute(
        "SELECT id FROM agent_versions WHERE tenant_id = ? AND agent_id = ?"
        " AND is_current = 1 ORDER BY version DESC LIMIT 1",
        (tenant_id, agent_id),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id FROM agent_versions WHERE tenant_id = ? AND agent_id = ?"
            " AND version = 0", (tenant_id, agent_id),
        ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    return str(row[0])

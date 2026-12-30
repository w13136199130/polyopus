"""Tool registry and per-agent tool settings (V1-12).

The registry is global (`tools`); per-agent switches live in `tool_settings`.
Settings can only hide a tool that the global registry already allows — they
never override the policy engine's allow/ask/deny decision.
"""

from __future__ import annotations

import http.client
import json
import sqlite3
import time
from collections.abc import Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.plans.tools import execute_plan_submit
from polyopus.domains.reports.pack import (
    REPORT_EXTRACT_SPEC,
    REPORT_RESULT_SPEC,
)
from polyopus.kernel.tools import (
    AGENT_LIST_SPEC,
    ASYNC_RESULT_SPEC,
    CRON_CREATE_SPEC,
    CRON_DELETE_SPEC,
    CRON_GET_SPEC,
    CRON_LIST_SPEC,
    CRON_RUN_NOW_SPEC,
    CRON_UPDATE_SPEC,
    DEMO_SLEEP_SPEC,
    GATEWAY_SPECS,
    KNOWLEDGE_SEARCH_SPEC,
    MEMORY_GET_SPEC,
    MEMORY_SAVE_SPEC,
    MEMORY_SEARCH_SPEC,
    PLAN_SUBMIT_TOOL,
    POLICY_SPECS,
    WEB_FETCH_SPEC,
    ToolError,
    ToolResult,
    register_domain_handler,
    register_web_search_handler,
)
from polyopus.kernel.tools.demo_sleep import register_demo_guard
from polyopus.kernel.tools.web_search import parse_web_search_arguments
from polyopus.platform.errors import AppError

TENANT = "default"


def demo_tools_enabled() -> bool:
    """demo.sleep and friends are dev/test/demo-only (O-08b)."""
    try:
        from polyopus.config import is_dev_env, load_settings

        settings = load_settings()
        return bool(getattr(settings, "enable_demo_tools", False)) or is_dev_env(
            settings.env
        )
    except Exception:  # noqa: BLE001 - fail closed outside explicit dev/test
        return False


def runtime_tool_keys() -> tuple[str, ...]:
    if demo_tools_enabled():
        return tuple(GATEWAY_SPECS)
    return tuple(
        key for key in GATEWAY_SPECS if key != DEMO_SLEEP_SPEC.name
    )


def execute_web_search(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    **_context: object,
) -> ToolResult:
    """Domain-backed implementation injected into the pure kernel dispatcher."""
    from polyopus.domains.models import runtime

    query, max_results = parse_web_search_arguments(arguments_json)
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "web.search needs a database connection")
    try:
        output = runtime.web_search(
            conn, tenant_id, query, max_results=max_results,  # type: ignore[arg-type]
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    return ToolResult(ok=True, output=output)


def _parse_tool_args(arguments_json: str) -> dict[str, Any]:
    try:
        parsed = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    if not isinstance(parsed, dict):
        raise ToolError("TOOL_ARGS_INVALID", "工具参数必须是 JSON 对象")
    return parsed


def _int_arg(value: Any, default: int, low: int, high: int) -> int:
    try:
        parsed = int(value if value is not None else default)
    except (TypeError, ValueError):
        parsed = default
    return max(low, min(high, parsed))


def _tool_context(
    conn: object | None,
    tenant_id: str,
    *,
    thread_id: str | None = None,
    owner_id: str | None = None,
    user_id: str | None = None,
    agent_id: str | None = None,
) -> tuple[str, str]:
    """Resolve the acting owner/agent from explicit context or the thread row."""
    owner = owner_id or user_id or ""
    agent = agent_id or ""
    if conn is not None and thread_id:
        row = conn.execute(  # type: ignore[attr-defined]
            "SELECT owner_id, agent_id FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        if row is not None:
            owner = owner or str(row["owner_id"] or "")
            agent = agent or str(row["agent_id"] or "")
    return owner, agent


class _PageText(HTMLParser):
    """Small stdlib HTML -> readable title/text extractor."""

    SKIP = {"script", "style", "noscript", "svg", "template"}
    BLOCK = {
        "p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3",
        "h4", "h5", "h6", "section", "article", "header", "footer",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name in self.SKIP:
            self._skip += 1
        if name == "title":
            self._in_title = True
        if self._skip == 0 and name in self.BLOCK:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in self.SKIP and self._skip:
            self._skip -= 1
        if name == "title":
            self._in_title = False
        if self._skip == 0 and name in self.BLOCK:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.parts.append(data)


def _extract_html(body: str) -> tuple[str, str]:
    parser = _PageText()
    try:
        parser.feed(body)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML still keeps text
        return "", body
    title = " ".join("".join(parser.title_parts).split())
    text = " ".join("".join(parser.parts).split())
    return title, text


def _web_fetch_error(exc: AppError) -> str:
    details = exc.details if isinstance(exc.details, dict) else {}
    reason = str(details.get("reason") or "")
    host = str(details.get("host") or "")
    if reason == "https_required":
        return "web.fetch 仅支持 HTTPS 公开网页；当前地址是 HTTP 或缺少协议"
    if reason == "private_target_blocked":
        return f"出于安全限制，不能访问本地/内网地址（{host or 'private'}）"
    if reason == "credentials in url are not allowed":
        return "URL 中不允许包含用户名或密码"
    if reason == "missing host":
        return "URL 缺少有效域名"
    return f"网页地址未通过安全校验：{reason or exc.code}"


def execute_web_fetch(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    **_context: object,
) -> ToolResult:
    from polyopus.platform.security import egress

    args = _parse_tool_args(arguments_json)
    url = str(args.get("url") or "").strip()
    if not url:
        raise ToolError("TOOL_ARGS_INVALID", "url is required")
    max_chars = _int_arg(args.get("max_chars"), 4000, 200, 12000)
    try:
        response = egress.pinned_http_request(
            "GET",
            url,
            headers={
                "User-Agent": "PolyOpus-WebFetch/1.0",
                "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5",
            },
            timeout=10.0,
            field="url",
            max_bytes=256 * 1024,
            dev=False,
            require_https=True,
            allow_private=False,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), _web_fetch_error(exc)) from exc
    except (TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        raise ToolError("TOOL_FAILED", f"网页请求失败：{exc}") from exc
    status = int(response.status)
    if status >= 400:
        raise ToolError("TOOL_FAILED", f"网页返回 HTTP {status}")
    content_type = str(response.headers.get("content-type") or "").lower()
    body = response.body.decode("utf-8", errors="replace")
    if "html" in content_type or body.lstrip().startswith("<"):
        title, text = _extract_html(body)
    elif (
        not content_type
        or content_type.startswith("text/")
        or "json" in content_type
        or "xml" in content_type
    ):
        title, text = "", " ".join(body.split())
    else:
        raise ToolError("TOOL_UNSUPPORTED", f"不支持的内容类型：{content_type}")
    truncated = bool(response.truncated) or len(text) > max_chars
    return ToolResult(ok=True, output={
        "url": url,
        "status": status,
        "contentType": content_type or "text/plain",
        "title": title[:200],
        "text": text[:max_chars],
        "truncated": truncated,
    })


def execute_memory_search(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    memory_owner_ids: Sequence[str] | None = None,
    memory_enabled: bool = True,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "memory.search needs a database connection")
    if not memory_enabled:
        raise ToolError("TOOL_NOT_ALLOWED", "记忆功能已关闭")
    args = _parse_tool_args(arguments_json)
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("TOOL_ARGS_INVALID", "query is required")
    kind = str(args.get("kind") or "").strip() or None
    if kind and kind not in {"fact", "preference", "episode", "profile", "skill"}:
        raise ToolError("TOOL_ARGS_INVALID", "kind is invalid")
    limit = _int_arg(args.get("limit"), 5, 1, 20)
    owner, _agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    if memory_owner_ids is not None:
        owners = tuple(dict.fromkeys(
            str(item) for item in memory_owner_ids if str(item)
        ))
    else:
        owners = (owner,) if owner else ()
    if not owners:
        return ToolResult(ok=True, output={"query": query, "count": 0, "items": []})
    from polyopus.domains.memory import api as memory_api

    try:
        rows = memory_api.search_atoms(
            conn, tenant_id, query, owner_ids=owners, limit=limit,  # type: ignore[arg-type]
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    items = []
    for row in rows:
        atom = row["atom"]
        if kind and atom.get("kind") != kind:
            continue
        items.append({
            "atomId": atom.get("id"),
            "kind": atom.get("kind"),
            "text": atom.get("text"),
            "score": row.get("score"),
            "source": atom.get("source"),
            "updatedAt": atom.get("updatedAt"),
        })
    return ToolResult(ok=True, output={
        "query": query, "count": len(items), "items": items,
    })


def execute_memory_get(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    memory_owner_ids: Sequence[str] | None = None,
    memory_enabled: bool = True,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "memory.get needs a database connection")
    if not memory_enabled:
        raise ToolError("TOOL_NOT_ALLOWED", "记忆功能已关闭")
    args = _parse_tool_args(arguments_json)
    atom_id = str(args.get("atom_id") or "").strip()
    if not atom_id:
        raise ToolError("TOOL_ARGS_INVALID", "atom_id is required")
    owner, _agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    if memory_owner_ids is not None:
        owners = tuple(dict.fromkeys(
            str(item) for item in memory_owner_ids if str(item)
        ))
    else:
        owners = (owner,) if owner else ()
    if not owners:
        raise ToolError("TOOL_NOT_FOUND", "未找到该记忆")
    from polyopus.domains.memory import api as memory_api

    atom = memory_api.get_atom(
        conn, tenant_id, atom_id, owner_ids=owners,  # type: ignore[arg-type]
    )
    if atom is None:
        raise ToolError("TOOL_NOT_FOUND", "未找到该记忆")
    return ToolResult(ok=True, output={"atom": atom})


def execute_memory_save(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    memory_owner_ids: Sequence[str] | None = None,
    memory_enabled: bool = True,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "memory.save needs a database connection")
    if not memory_enabled:
        raise ToolError("TOOL_NOT_ALLOWED", "记忆功能已关闭")
    args = _parse_tool_args(arguments_json)
    text = str(args.get("text") or "").strip()
    if not text:
        raise ToolError("TOOL_ARGS_INVALID", "text is required")
    if len(text) > 2000:
        raise ToolError("TOOL_ARGS_INVALID", "text must be at most 2000 characters")
    kind = str(args.get("kind") or "fact").strip() or "fact"
    if kind not in {"fact", "preference", "episode", "profile", "skill"}:
        raise ToolError("TOOL_ARGS_INVALID", "kind is invalid")
    owner, agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    if memory_owner_ids is not None:
        owners = [
            str(item) for item in memory_owner_ids
            if str(item) and not str(item).startswith("system:")
        ]
        owner = owners[0] if len(owners) == 1 else ""
    elif owner == "system":
        owner = ""
    if not owner:
        raise ToolError("TOOL_CONTEXT", "无法确定要保存到哪个用户")
    from polyopus.domains.memory import api as memory_api
    from polyopus.domains.memory import atoms as memory_atoms

    sensitive = memory_atoms.screen_sensitive(text)
    if sensitive:
        raise ToolError("TOOL_ARGS_INVALID", f"内容疑似敏感信息（{sensitive}），不会写入记忆")
    atom = memory_api.create_atom(
        conn, tenant_id, kind=kind, text=text, owner_id=owner,  # type: ignore[arg-type]
        agent_id=agent or "*", scope="user", by=owner,
    )
    return ToolResult(ok=True, output={
        "atomId": atom.get("id"),
        "kind": atom.get("kind"),
        "text": atom.get("text"),
        "status": atom.get("status"),
    })


def execute_knowledge_search(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    allowed_kb_ids: Sequence[str] | None = None,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "knowledge.search needs a database connection")
    args = _parse_tool_args(arguments_json)
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("TOOL_ARGS_INVALID", "query is required")
    kb_id = str(args.get("kb_id") or "").strip()
    top_k = _int_arg(args.get("top_k"), 5, 1, 10)
    owner, _agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    allowed = (
        frozenset(str(item) for item in allowed_kb_ids if str(item))
        if allowed_kb_ids is not None else None
    )
    from polyopus.domains.knowledge import service as knowledge

    try:
        if kb_id:
            if allowed is not None and kb_id not in allowed:
                raise ToolError(
                    "KB_FORBIDDEN",
                    "该知识库不在本轮允许的能力范围内",
                )
            if allowed is None or (owner and owner != "system"):
                knowledge.ensure_access(
                    conn, kb_id, tenant_id=tenant_id, user_id=owner, write=False,  # type: ignore[arg-type]
                )
            kb = knowledge.get_kb(conn, kb_id, tenant_id=tenant_id)  # type: ignore[arg-type]
            kbs = [{"kbId": kb_id, "name": kb.get("name") or kb_id}]
        else:
            if allowed is not None:
                candidates = list(allowed)
                if owner and owner != "system":
                    visible = {
                        str(item["kbId"]) for item in knowledge.list_kbs(
                            conn, tenant_id=tenant_id, viewer_id=owner,  # type: ignore[arg-type]
                        )
                    }
                    candidates = [item for item in candidates if item in visible]
                kbs = []
                for candidate in candidates:
                    try:
                        kb = knowledge.get_kb(
                            conn, candidate, tenant_id=tenant_id,  # type: ignore[arg-type]
                        )
                    except AppError:
                        continue
                    kbs.append({
                        "kbId": candidate,
                        "name": kb.get("name") or candidate,
                    })
            else:
                kbs = knowledge.list_kbs(
                    conn, tenant_id=tenant_id, viewer_id=owner or None,  # type: ignore[arg-type]
                )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    hits: list[dict[str, Any]] = []
    for kb_item in kbs[:10]:
        current_kb = str(kb_item["kbId"])
        try:
            result = knowledge.search(
                conn, current_kb, query, tenant_id=tenant_id, top_k=top_k,  # type: ignore[arg-type]
                mode="auto",
            )
        except AppError as exc:
            if kb_id:
                raise ToolError(exc.normalized_code(), str(exc)) from exc
            continue
        for hit in result.get("hits") or []:
            hits.append({
                "kbId": current_kb,
                "kbName": kb_item.get("name") or current_kb,
                "doc": hit.get("doc"),
                "heading": hit.get("heading"),
                "score": hit.get("score"),
                "content": hit.get("content"),
            })
        if len(hits) >= top_k and not kb_id:
            break
    return ToolResult(ok=True, output={
        "query": query,
        "count": len(hits[:top_k]),
        "items": hits[:top_k],
    })


def _cron_context(
    conn: object | None, tenant_id: str, *, thread_id: str | None,
    owner_id: str | None, user_id: str | None, agent_id: str | None,
) -> tuple[sqlite3.Connection, str]:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "定时任务工具需要数据库连接")
    owner, _agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    if not owner:
        raise ToolError("TOOL_CONTEXT", "无法确定定时任务所属用户")
    return conn, owner  # type: ignore[return-value]


def execute_cron_list(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    db, owner = _cron_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    _parse_tool_args(arguments_json)
    from polyopus.domains.intake import schedule as schedule_svc

    items = schedule_svc.list_jobs(db, tenant_id, viewer_id=owner)[:100]
    return ToolResult(ok=True, output={"count": len(items), "items": items})


def execute_cron_get(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    db, owner = _cron_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    args = _parse_tool_args(arguments_json)
    job_id = str(args.get("cron_job_id") or "").strip()
    if not job_id:
        raise ToolError("TOOL_ARGS_INVALID", "cron_job_id is required")
    from polyopus.domains.intake import schedule as schedule_svc

    try:
        view = schedule_svc.job_for_viewer(
            db, job_id, tenant_id=tenant_id, viewer_id=owner,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    if view is None:
        raise ToolError("TOOL_NOT_FOUND", "未找到该定时任务")
    return ToolResult(ok=True, output={"job": view})


def execute_cron_create(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    db, owner = _cron_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    args = _parse_tool_args(arguments_json)
    name = str(args.get("name") or "").strip()[:100]
    schedule = str(args.get("schedule") or "").strip()[:100]
    timezone = str(args.get("timezone") or "UTC").strip()[:64]
    text = str(args.get("text") or "/polyopus 定时任务").strip()[:500]
    if not name or not schedule:
        raise ToolError("TOOL_ARGS_INVALID", "name 和 schedule 必填")
    from polyopus.domains.intake import schedule as schedule_svc

    try:
        schedule_svc.parse_schedule(schedule)
        schedule_svc.timezone_of(timezone)
        source_id = schedule_svc.create_schedule_source(
            db, name=name, timezone=timezone, tenant_id=tenant_id,
            created_by=owner,
        )
        try:
            job_id = schedule_svc.upsert_job(
                db, source_id=source_id, name=name, schedule=schedule,
                timezone=timezone, text=text, tenant_id=tenant_id,
                created_by=owner,
            )
        except Exception:
            db.execute(
                "DELETE FROM sources WHERE tenant_id = ? AND source_id = ?",
                (tenant_id, source_id),
            )
            db.commit()
            raise
        view = schedule_svc.job(db, job_id, tenant_id, owner_id=owner)
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    if view is None:
        raise ToolError("TOOL_FAILED", "定时任务创建失败")
    return ToolResult(ok=True, output={"job": view})


def execute_cron_update(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    db, owner = _cron_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    args = _parse_tool_args(arguments_json)
    job_id = str(args.get("cron_job_id") or "").strip()
    if not job_id:
        raise ToolError("TOOL_ARGS_INVALID", "cron_job_id is required")
    name = args.get("name")
    schedule = args.get("schedule")
    timezone = args.get("timezone")
    text = args.get("text")
    enabled = args.get("enabled")
    if all(value is None for value in (name, schedule, timezone, text, enabled)):
        raise ToolError("TOOL_ARGS_INVALID", "至少提供一个要修改的字段")
    from polyopus.domains.intake import schedule as schedule_svc

    view: dict[str, Any] | None
    try:
        if any(value is not None for value in (name, schedule, timezone, text)):
            view = schedule_svc.update_job(
                db, job_id,
                name=str(name) if name is not None else None,
                schedule=str(schedule) if schedule is not None else None,
                timezone=str(timezone) if timezone is not None else None,
                text=str(text) if text is not None else None,
                tenant_id=tenant_id, owner_id=owner,
            )
        else:
            view = schedule_svc.job(db, job_id, tenant_id, owner_id=owner)
            if view is None:
                raise AppError("NOT_FOUND", details={"cronJobId": job_id})
        if enabled is not None:
            view = schedule_svc.set_enabled(
                db, job_id, bool(enabled), tenant_id=tenant_id, owner_id=owner,
            )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    if view is None:
        raise ToolError("TOOL_NOT_FOUND", "未找到该定时任务")
    return ToolResult(ok=True, output={"job": view})


def execute_cron_delete(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    db, owner = _cron_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    args = _parse_tool_args(arguments_json)
    job_id = str(args.get("cron_job_id") or "").strip()
    if not job_id:
        raise ToolError("TOOL_ARGS_INVALID", "cron_job_id is required")
    from polyopus.domains.intake import schedule as schedule_svc

    try:
        schedule_svc.delete_job(db, job_id, tenant_id, owner_id=owner)
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    return ToolResult(ok=True, output={"cronJobId": job_id, "deleted": True})


def execute_cron_run_now(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    db, owner = _cron_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    args = _parse_tool_args(arguments_json)
    job_id = str(args.get("cron_job_id") or "").strip()
    if not job_id:
        raise ToolError("TOOL_ARGS_INVALID", "cron_job_id is required")
    from polyopus.domains.intake import schedule as schedule_svc
    from polyopus.platform.events.store import EventStore

    try:
        result = schedule_svc.run_now(
            db, EventStore(db), job_id, tenant_id=tenant_id, owner_id=owner,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    return ToolResult(ok=True, output={"cronJobId": job_id, **result})


def execute_agent_list(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "agent.list needs a database connection")
    args = _parse_tool_args(arguments_json)
    limit = _int_arg(args.get("limit"), 50, 1, 100)
    rows = conn.execute(  # type: ignore[attr-defined]
        "SELECT agent_id, name, description, status, model, published_version"
        " FROM agents WHERE tenant_id = ? AND deleted_at IS NULL"
        " ORDER BY updated_at DESC LIMIT ?",
        (tenant_id, limit),
    ).fetchall()
    items = [
        {
            "agentId": str(row["agent_id"]),
            "name": str(row["name"]),
            "description": str(row["description"] or ""),
            "status": str(row["status"] or "draft"),
            "model": str(row["model"] or ""),
            "published": row["published_version"] is not None,
        }
        for row in rows
    ]
    return ToolResult(ok=True, output={"count": len(items), "items": items})


def _report_tool_payload(
    conn: object, *, tenant_id: str, user_id: str | None, run_id: str,
) -> dict[str, Any]:
    from polyopus.domains.reports import service as report_service

    view = report_service.get_extraction(
        conn, tenant_id=tenant_id, run_id=run_id, user_id=user_id,  # type: ignore[arg-type]
    )
    payload: dict[str, Any] = {
        "runId": view.get("runId"),
        "reportId": view.get("reportId"),
        "status": view.get("status"),
        "stage": view.get("stage"),
        "progress": view.get("progress"),
        "files": view.get("files") or [],
        "defaultFormat": "md",
        "errorCode": view.get("errorCode") or "",
        "errorText": view.get("errorText") or "",
        "provider": view.get("provider") or "",
        "model": view.get("model") or "",
        "requestedModel": view.get("requestedModel") or "",
        "params": view.get("params") or {},
        "groupStatuses": view.get("groupStatuses") or [],
        "coverage": view.get("coverage") or {},
    }
    if view.get("status") in ("done", "partial", "failed") and view.get("hasResult"):
        try:
            result = report_service.extraction_result(
                conn, tenant_id=tenant_id, run_id=run_id, user_id=user_id,  # type: ignore[arg-type]
            )
        except AppError:
            result = {}
        categories = [
            {"编码": item.get("编码"), "大类名称": item.get("大类名称")}
            for item in result.get("工程大类") or []
            if isinstance(item, dict)
        ]
        risks = [
            str(item.get("内容") or "")
            for item in result.get("风险提示") or []
            if isinstance(item, dict)
        ]
        warnings = [
            str(item) for item in result.get("警告") or []
        ]
        coverage = result.get("解析覆盖") or view.get("coverage") or {}
        group_statuses = (
            result.get("组状态") or view.get("groupStatuses") or []
        )
        payload.update({
            "categories": categories,
            "riskCount": len(risks),
            "risks": risks[:12],
            "warnings": warnings,
            "coverage": coverage,
            "groupStatuses": group_statuses,
        })
        category_text = "、".join(
            str(item.get("大类名称") or item.get("编码") or "")
            for item in categories
        ) or "无"
        warning_head = next(
            (
                item for item in warnings
                if "解析覆盖" in item or "关键抽取组" in item
            ),
            warnings[0] if warnings else "",
        )
        warning_text = (
            f"；警告 {len(warnings)} 项：{warning_head[:120]}"
            if warnings else ""
        )
        status = str(view.get("status") or "")
        if status == "done":
            payload["summary"] = (
                f"提取完成，识别大类：{category_text}；"
                f"风险提示 {len(risks)} 项{warning_text}。"
            )
        elif status == "partial":
            payload["summary"] = (
                f"提取部分完成，识别大类：{category_text}；"
                f"风险提示 {len(risks)} 项{warning_text}。"
            )
        else:
            payload["summary"] = (
                f"提取失败或关键组缺失，识别大类：{category_text}；"
                f"风险提示 {len(risks)} 项{warning_text}。"
            )
    elif view.get("status") in ("queued", "running"):
        payload["summary"] = "报告提取任务正在后台执行，请稍后调用 report.result 查询结果。"
    else:
        payload["summary"] = "报告提取任务失败或尚未完成。"
    return payload


def execute_report_extract(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "report.extract needs a database connection")
    args = _parse_tool_args(arguments_json)
    actor, _agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    report_id = str(args.get("reportId") or args.get("report_id") or "").strip()
    attachment_id = str(args.get("attachmentId") or args.get("attachment_id") or "").strip()
    template_id = str(args.get("templateId") or args.get("template_id") or "flood_impact_v1")
    force = bool(args.get("force"))
    from polyopus.domains.reports import service as report_service

    if not report_id and attachment_id:
        row = conn.execute(  # type: ignore[attr-defined]
            "SELECT report_id FROM report_documents"
            " WHERE tenant_id = ? AND attachment_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id, attachment_id),
        ).fetchone()
        if row is not None:
            report_id = str(row["report_id"] or row[0])
    if not report_id:
        raise ToolError(
            "REPORT_NOT_FOUND",
            "未找到对应洪评报告；请确认在聊天中上传的是 PDF/Word 洪评报告附件",
        )
    try:
        report = report_service.get_report(
            conn,  # type: ignore[arg-type]
            tenant_id=tenant_id,
            report_id=report_id,
            user_id=actor or None,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    latest = report.get("latestRun")
    if isinstance(latest, dict):
        status = str(latest.get("status") or "")
        run_id = str(latest.get("runId") or "")
        if run_id and (status in ("queued", "running") or (status == "done" and not force)):
            return ToolResult(
                ok=True,
                output=_report_tool_payload(
                    conn, tenant_id=tenant_id, user_id=actor or None, run_id=run_id,
                ),
            )
    try:
        run = report_service.create_extraction(
            conn,  # type: ignore[arg-type]
            tenant_id=tenant_id,
            report_id=report_id,
            user_id=actor or "system",
            template_id=template_id,
            force=force,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    return ToolResult(
        ok=True,
        output=_report_tool_payload(
            conn, tenant_id=tenant_id, user_id=actor or None,
            run_id=str(run["runId"]),
        ),
    )


def execute_report_result(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    owner_id: str | None = None,
    agent_id: str | None = None,
    user_id: str | None = None,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "report.result needs a database connection")
    args = _parse_tool_args(arguments_json)
    actor, _agent = _tool_context(
        conn, tenant_id, thread_id=thread_id, owner_id=owner_id,
        user_id=user_id, agent_id=agent_id,
    )
    run_id = str(args.get("runId") or args.get("run_id") or "").strip()
    report_id = str(args.get("reportId") or args.get("report_id") or "").strip()
    attachment_id = str(args.get("attachmentId") or args.get("attachment_id") or "").strip()
    from polyopus.domains.reports import service as report_service

    if not run_id and attachment_id:
        row = conn.execute(  # type: ignore[attr-defined]
            "SELECT report_id FROM report_documents"
            " WHERE tenant_id = ? AND attachment_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id, attachment_id),
        ).fetchone()
        if row is not None:
            report_id = str(row["report_id"] or row[0])
    if not run_id and report_id:
        try:
            report = report_service.get_report(
                conn,  # type: ignore[arg-type]
                tenant_id=tenant_id,
                report_id=report_id,
                user_id=actor or None,
            )
        except AppError as exc:
            raise ToolError(exc.normalized_code(), str(exc)) from exc
        latest = report.get("latestRun")
        if isinstance(latest, dict):
            run_id = str(latest.get("runId") or "")
    if not run_id:
        return ToolResult(ok=True, output={
            "status": "none", "summary": "尚未找到报告提取任务。",
        })
    try:
        payload = _report_tool_payload(
            conn, tenant_id=tenant_id, user_id=actor or None, run_id=run_id,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    return ToolResult(ok=True, output=payload)


def execute_async_result(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "async.result needs a database connection")
    args = _parse_tool_args(arguments_json)
    call_id = str(
        args.get("tool_call_id") or args.get("toolCallId") or ""
    ).strip()
    if not call_id:
        raise ToolError("TOOL_ARGS_INVALID", "tool_call_id is required")
    db: Any = conn
    row = db.execute(
        "SELECT tc.tool_call_id, tc.tool_key, tc.status, tc.result_json,"
        " tc.error_code, t.thread_id AS thread_id"
        " FROM tool_calls tc LEFT JOIN turns t ON t.turn_id = tc.turn_id"
        " WHERE tc.tool_call_id = ? AND tc.tenant_id = ?",
        (call_id, tenant_id),
    ).fetchone()
    if row is None:
        raise ToolError("TOOL_NOT_FOUND", f"async tool call not found: {call_id}")
    if thread_id and str(row["thread_id"] or "") != thread_id:
        raise ToolError("TOOL_NOT_ALLOWED", "只能查询当前会话的异步工具结果")
    status = str(row["status"])
    output: dict[str, Any] = {
        "tool_call_id": call_id,
        "tool_key": str(row["tool_key"]),
        "status": status,
    }
    if status == "completed":
        try:
            output["output"] = json.loads(str(row["result_json"] or "{}"))
        except ValueError:
            output["output"] = row["result_json"]
    elif status == "failed":
        output["errorCode"] = str(row["error_code"] or "TOOL_FAILED")
    else:
        output["pollAfterSeconds"] = 2
        output["message"] = (
            "异步工具仍在运行，可稍后使用同一 tool_call_id 再次查询"
        )
    return ToolResult(ok=True, output=output)


register_web_search_handler(execute_web_search)
register_demo_guard(demo_tools_enabled)
register_domain_handler(WEB_FETCH_SPEC.name, execute_web_fetch)
register_domain_handler(ASYNC_RESULT_SPEC.name, execute_async_result)
register_domain_handler(MEMORY_SEARCH_SPEC.name, execute_memory_search)
register_domain_handler(MEMORY_GET_SPEC.name, execute_memory_get)
register_domain_handler(MEMORY_SAVE_SPEC.name, execute_memory_save)
register_domain_handler(KNOWLEDGE_SEARCH_SPEC.name, execute_knowledge_search)
register_domain_handler(CRON_LIST_SPEC.name, execute_cron_list)
register_domain_handler(CRON_GET_SPEC.name, execute_cron_get)
register_domain_handler(CRON_CREATE_SPEC.name, execute_cron_create)
register_domain_handler(CRON_UPDATE_SPEC.name, execute_cron_update)
register_domain_handler(CRON_DELETE_SPEC.name, execute_cron_delete)
register_domain_handler(CRON_RUN_NOW_SPEC.name, execute_cron_run_now)
register_domain_handler(AGENT_LIST_SPEC.name, execute_agent_list)
register_domain_handler(REPORT_EXTRACT_SPEC.name, execute_report_extract)
register_domain_handler(REPORT_RESULT_SPEC.name, execute_report_result)
register_domain_handler(PLAN_SUBMIT_TOOL, execute_plan_submit)


def _now() -> int:
    return int(time.time())


def _spec_payload(internal: str) -> dict[str, Any]:
    spec = GATEWAY_SPECS[internal]
    policy = POLICY_SPECS[internal]
    return {
        "name": spec.name,
        "description": spec.description,
        "inputSchema": spec.parameters_json_schema,
        "outputSchema": None,
        "renderer": "default",
        "risk": policy.risk,
        "sideEffects": policy.side_effects,
        "idempotent": not policy.side_effects,
        "scopes": [policy.required_scope] if policy.required_scope else [],
        "cacheTtlSeconds": float(spec.cache_ttl_seconds),
        "rateLimitPerMinute": int(spec.rate_limit_per_minute),
        "costMicros": int(spec.cost_micros),
    }


# CAP-12: least privilege by default. The baseline keeps the core read tools
# plus file writes (still policy-gated); demo/plugin/MCP tools are opt-in.
# `read_only` is exported for future expert presets.
READ_ONLY_TOOLS: tuple[str, ...] = (
    "artifact.read", "async.result", "fs.read", "fs.list", "fs.glob",
    "fs.grep", "time.now",
    "web.search", "web.fetch", "memory.search", "memory.get",
    "knowledge.search", "cron.list", "cron.get", "agent.list",
)
WORKSPACE_WRITE_TOOLS: tuple[str, ...] = (
    *READ_ONLY_TOOLS, "fs.write", "fs.edit",
)
BASELINE_TOOLS = frozenset((
    *WORKSPACE_WRITE_TOOLS,
    "skill.read",
    "memory.save",
    "cron.create",
    "cron.update",
    "cron.delete",
    "cron.run_now",
    "report.extract",
    "report.result",
))


def ensure_builtin_tools(
    conn: sqlite3.Connection, *, backfill: bool = True,
) -> None:
    now = _now()
    for internal in runtime_tool_keys():
        conn.execute(
            "INSERT INTO tools (tool_key, source, version, spec_json,"
            " enabled_global, created_at, updated_at)"
            " VALUES (?, 'builtin', 'builtin-1', ?, 1, ?, ?)"
            " ON CONFLICT(tool_key) DO NOTHING",
            (internal, json.dumps(_spec_payload(internal), ensure_ascii=False),
             now, now),
        )
    if backfill:
        backfill_legacy_agents(conn, now=now)
        # Existing experts already have explicit settings rows; materialise
        # newly added builtin tools so they appear in the UI with the baseline
        # default instead of looking permanently missing/disabled.
        for key in runtime_tool_keys():
            conn.execute(
                "INSERT INTO tool_settings"
                " (tenant_id, agent_id, tool_key, enabled, updated_at)"
                " SELECT a.tenant_id, a.agent_id, ?, ?, ? FROM agents a"
                " WHERE a.deleted_at IS NULL"
                "  AND EXISTS ("
                "    SELECT 1 FROM tool_settings s WHERE s.tenant_id = a.tenant_id"
                "      AND s.agent_id = a.agent_id)"
                "  AND NOT EXISTS ("
                "    SELECT 1 FROM tool_settings s2 WHERE s2.tenant_id = a.tenant_id"
                "      AND s2.agent_id = a.agent_id AND s2.tool_key = ?)",
                (key, int(key in BASELINE_TOOLS), now, key),
            )
    conn.commit()


def backfill_legacy_agents(
    conn: sqlite3.Connection, *, now: int | None = None,
) -> int:
    """Materialise the old default-open set for experts with no rows yet.

    CAP-12 flips "no row" to deny. Experts created before the flip must keep
    exactly what they had, so this copies the current global state once.
    """
    cursor = conn.execute(
        "INSERT INTO tool_settings"
        " (tenant_id, agent_id, tool_key, enabled, updated_at)"
        " SELECT a.tenant_id, a.agent_id, t.tool_key, t.enabled_global, ?"
        " FROM agents a CROSS JOIN tools t"
        " WHERE a.deleted_at IS NULL"
        "  AND NOT EXISTS ("
        "    SELECT 1 FROM tool_settings s"
        "    WHERE s.tenant_id = a.tenant_id AND s.agent_id = a.agent_id"
        "  )",
        (now or _now(),),
    )
    return cursor.rowcount


def seed_agent_defaults(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> None:
    """Give a new expert explicit rows: baseline on, everything else off."""
    # Do not run legacy backfill here: the brand-new expert has no rows yet,
    # so backfill would copy every global tool (including plugins/MCP) as on.
    ensure_builtin_tools(conn, backfill=False)
    now = _now()
    for key in runtime_tool_keys():
        conn.execute(
            "INSERT INTO tool_settings"
            " (tenant_id, agent_id, tool_key, enabled, updated_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(tenant_id, agent_id, tool_key) DO UPDATE SET"
            "  enabled = excluded.enabled, updated_at = excluded.updated_at",
            (tenant_id, agent_id, key, int(key in BASELINE_TOOLS), now),
        )
    conn.commit()


def _view(row: sqlite3.Row) -> dict[str, Any]:
    spec = json.loads(row["spec_json"] or "{}")
    return {
        "toolKey": row["tool_key"],
        "source": row["source"],
        "version": row["version"],
        "description": spec.get("description") or "",
        "risk": spec.get("risk") or "medium",
        "sideEffects": bool(spec.get("sideEffects")),
        "idempotent": bool(spec.get("idempotent")),
        "scopes": list(spec.get("scopes") or []),
        "enabledGlobal": bool(row["enabled_global"]),
        "inputSchema": spec.get("inputSchema") or {},
        "outputSchema": spec.get("outputSchema"),
        "renderer": spec.get("renderer"),
        "cacheTtlSeconds": float(spec.get("cacheTtlSeconds") or 0),
        "rateLimitPerMinute": int(spec.get("rateLimitPerMinute") or 0),
        "costMicros": int(spec.get("costMicros") or 0),
    }


def list_tools(
    conn: sqlite3.Connection, *,
    source: str | None = None,
    risk: str | None = None,
    q: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    # O-17: builtin rows are materialised at startup/migration, not per read.
    sql = "SELECT * FROM tools WHERE 1=1"
    params: list[object] = []
    if source:
        sql += " AND source = ?"
        params.append(source)
    sql += " ORDER BY tool_key LIMIT ?"
    params.append(max(1, min(limit, 200)))
    rows = conn.execute(sql, params).fetchall()
    views = [_view(row) for row in rows]
    if not demo_tools_enabled():
        views = [
            view for view in views
            if view["toolKey"] != DEMO_SLEEP_SPEC.name
        ]
    if risk:
        views = [view for view in views if view["risk"] == risk]
    if q:
        needle = q.lower()
        views = [
            view for view in views
            if needle in str(view["toolKey"]).lower()
            or needle in str(view["description"]).lower()
        ]
    return views


def get_tool(conn: sqlite3.Connection, tool_key: str) -> dict[str, Any]:
    if tool_key == DEMO_SLEEP_SPEC.name and not demo_tools_enabled():
        raise AppError(
            "NOT_FOUND",
            details={"toolKey": tool_key, "reason": "demo_tool_disabled"},
        )
    row = conn.execute(
        "SELECT * FROM tools WHERE tool_key = ?", (tool_key,)
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"toolKey": tool_key})
    return _view(row)


def set_global_enabled(
    conn: sqlite3.Connection, tool_key: str, enabled: bool,
    *, by: str = "system",
) -> dict[str, Any]:
    before = get_tool(conn, tool_key)
    conn.execute(
        "UPDATE tools SET enabled_global = ?, updated_at = ? WHERE tool_key = ?",
        (int(enabled), _now(), tool_key),
    )
    conn.commit()
    audit.record_capability_change(
        conn,
        action="tool.set_global",
        actor_id=by,
        resource_type="tool",
        resource_id=tool_key,
        before={"enabled": bool(before["enabledGlobal"])},
        after={"enabled": enabled},
    )
    return get_tool(conn, tool_key)


def agent_bindings(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> dict[str, Any]:
    from polyopus.domains.agents import service as agents

    agents.get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    sql = """
        SELECT t.tool_key, t.enabled_global, t.spec_json, s.enabled, s.config_json
        FROM tools t
        LEFT JOIN tool_settings s
          ON s.tool_key = t.tool_key AND s.tenant_id = ? AND s.agent_id = ?
    """
    params: list[object] = [tenant_id, agent_id]
    if not demo_tools_enabled():
        sql += " WHERE t.tool_key != ?"
        params.append(DEMO_SLEEP_SPEC.name)
    sql += " ORDER BY t.tool_key"
    rows = conn.execute(sql, tuple(params)).fetchall()
    items = []
    for row in rows:
        config = json.loads(row["config_json"] or "{}")
        enabled = bool(row["enabled"]) if row["enabled"] is not None else False
        items.append({
            "toolKey": row["tool_key"],
            "enabled": enabled and bool(row["enabled_global"]),
            "config": config,
        })
    return {"agentId": agent_id, "items": items}


def set_agent_bindings(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str,
    items: list[dict[str, Any]],
    by: str = "system",
) -> dict[str, Any]:
    from polyopus.domains.agents import service as agents

    agents.get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    before = {
        str(item["toolKey"]): bool(item["enabled"])
        for item in agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )["items"]
    }
    keys = {str(item.get("toolKey") or "") for item in items}
    known = {
        str(row[0]) for row in conn.execute(
            "SELECT tool_key FROM tools"
        ).fetchall()
    }
    unknown = sorted(keys - known)
    if unknown:
        raise AppError("VALIDATION_FAILED", details={"toolKey": unknown})
    if not demo_tools_enabled() and DEMO_SLEEP_SPEC.name in keys:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "toolKey": DEMO_SLEEP_SPEC.name,
                "reason": "demo_tool_disabled",
            },
        )
    now = _now()
    conn.execute(
        "DELETE FROM tool_settings WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    for item in items:
        conn.execute(
            "INSERT INTO tool_settings (tenant_id, agent_id, tool_key, enabled,"
            " config_json, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (tenant_id, agent_id, str(item["toolKey"]),
             int(bool(item.get("enabled", True))),
             json.dumps(item.get("config") or {}, ensure_ascii=False), now),
        )
    conn.commit()
    after = agent_bindings(conn, tenant_id=tenant_id, agent_id=agent_id)
    audit.record_capability_change(
        conn,
        action="tool.bind_agent",
        tenant_id=tenant_id,
        actor_id=by,
        resource_type="agent",
        resource_id=agent_id,
        before=before,
        after={
            str(item["toolKey"]): bool(item["enabled"])
            for item in after["items"]
        },
        extra={"toolKeys": sorted(keys)},
    )
    return after


class ToolEnablement:
    """Per-turn snapshot of global + per-agent switches (O-17).

    Builds the two maps with two queries once; ``enabled`` is then a pure
    in-memory lookup so turn startup cost is constant in the number of tools.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        tenant_id: str,
        agent_id: str | None,
    ) -> None:
        self._tenant_id = tenant_id
        self._agent_id = agent_id
        self._demo = demo_tools_enabled()
        rows = conn.execute(
            "SELECT tool_key, enabled_global FROM tools",
        ).fetchall()
        self._global = {
            str(row[0]): bool(row[1]) for row in rows
        }
        self._settings: dict[str, bool] = {}
        self._has_settings = False
        if agent_id:
            rows = conn.execute(
                "SELECT tool_key, enabled FROM tool_settings"
                " WHERE tenant_id = ? AND agent_id = ?",
                (tenant_id, agent_id),
            ).fetchall()
            self._settings = {
                str(row[0]): bool(row[1]) for row in rows
            }
            self._has_settings = bool(self._settings)

    def globally_enabled(self, tool_key: str) -> bool:
        """Instance-level kill switch; per-expert switches do not apply."""
        value = self._global.get(tool_key)
        return True if value is None else value

    def enabled(self, tool_key: str) -> bool:
        if tool_key == DEMO_SLEEP_SPEC.name and not self._demo:
            return False
        if not self.globally_enabled(tool_key):
            return False
        if not self._agent_id:
            return True
        if tool_key in self._settings:
            return self._settings[tool_key]
        # Legacy compatibility: an expert with no rows at all predates CAP-12
        # and keeps the old default-open behaviour until the backfill runs.
        return not self._has_settings


def tool_enablement(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str | None,
) -> ToolEnablement:
    return ToolEnablement(conn, tenant_id=tenant_id, agent_id=agent_id)


def effective_enabled(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str | None,
    tool_key: str,
) -> bool:
    """Global registry + per-agent switch; policy is applied separately."""
    if tool_key == DEMO_SLEEP_SPEC.name and not demo_tools_enabled():
        return False
    row = conn.execute(
        "SELECT enabled_global FROM tools WHERE tool_key = ?", (tool_key,)
    ).fetchone()
    if row is not None and not int(row[0]):
        return False
    if not agent_id:
        return True
    setting = conn.execute(
        "SELECT enabled FROM tool_settings WHERE tenant_id = ? AND agent_id = ?"
        " AND tool_key = ?", (tenant_id, agent_id, tool_key),
    ).fetchone()
    if setting is not None:
        return bool(setting[0])
    # Legacy compatibility: an expert with no rows at all predates CAP-12 and
    # keeps the old default-open behaviour until the backfill materialises it.
    legacy = conn.execute(
        "SELECT 1 FROM tool_settings WHERE tenant_id = ? AND agent_id = ? LIMIT 1",
        (tenant_id, agent_id),
    ).fetchone()
    return legacy is None

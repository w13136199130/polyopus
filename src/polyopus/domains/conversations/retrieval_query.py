"""P1-07: context-aware retrieval query rewriting for follow-up questions.

The user's current sentence is still the primary query.  For anaphoric or
short follow-ups we append the previous user turn, the current plan/task and
recent tool evidence references.  Both the original and rewritten query are
returned so traces/manifests can audit the decision.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from polyopus.domains.conversations import history_context, tool_evidence

MAX_REWRITE_CHARS = 320
_STOP_IDENTIFIERS = {
    "file", "files", "lines", "result", "args", "status", "evidence",
    "call_id", "tool", "true", "false", "summary", "truncated",
}
_FOLLOWUP_EN = re.compile(
    r"\b(that|this|it|those|these|above|previous|earlier|same|follow[- ]?up|"
    r"where|which line|continue)\b",
    re.IGNORECASE,
)
_FOLLOWUP_ZH = (
    "刚才", "刚刚", "上一个", "上一轮", "前面", "上述", "那个", "这个",
    "那个字段", "它", "其中", "继续", "还有", "同一", "该字段", "此字段",
    "哪一行", "第几行", "上一个问题", "上一个回答",
)


def _last_user_message(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    current_turn_id: str | None,
) -> tuple[str, str] | None:
    try:
        sql = (
            "SELECT turn_id, content FROM messages"
            " WHERE tenant_id = ? AND thread_id = ? AND role = 'user'"
            " AND status = 'completed' AND deleted_at IS NULL"
        )
        params: list[Any] = [tenant_id, thread_id]
        if current_turn_id:
            sql += " AND turn_id <> ?"
            params.append(current_turn_id)
        sql += " ORDER BY seq DESC LIMIT 1"
        row = conn.execute(
            sql, tuple(params),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    text = str(row["content"] or "").strip()
    return (str(row["turn_id"] or ""), text) if text else None


def _signals(query: str) -> list[str]:
    found: list[str] = []
    for cue in _FOLLOWUP_ZH:
        if cue in query:
            found.append(f"zh:{cue}")
    match = _FOLLOWUP_EN.search(query)
    if match:
        found.append("en:" + match.group(1).lower())
    return found


def _evidence_keywords(item: dict[str, Any]) -> str:
    raw_refs = item.get("refs")
    refs: dict[str, Any] = raw_refs if isinstance(raw_refs, dict) else {}
    parts: list[str] = []
    files = refs.get("files")
    if isinstance(files, list):
        for entry in files[:2]:
            if isinstance(entry, dict) and entry.get("path"):
                parts.append(str(entry["path"]))
            if isinstance(entry, dict) and isinstance(entry.get("lines"), list):
                for line in entry["lines"][:4]:
                    if isinstance(line, dict) and line.get("line") is not None:
                        parts.append(str(line["line"]))
    summary = str(item.get("resultSummary") or "").strip()
    if summary:
        parts.extend(
            token for token in re.findall(
                r"[A-Za-z_][A-Za-z0-9_./:-]{2,}|\d+(?:\.\d+)?", summary,
            )
            if token.lower() not in _STOP_IDENTIFIERS
        )
    artifacts = refs.get("artifacts")
    if isinstance(artifacts, list) and not parts:
        for entry in artifacts[:1]:
            if isinstance(entry, dict) and entry.get("artifactId"):
                parts.append(str(entry["artifactId"]))
    if not parts:
        parts.append(summary[:80] or str(item.get("argsPreview") or ""))
    return " ".join(dict.fromkeys(part for part in parts if part))[:320]


def _plan_retrieval_terms(plan_block: str) -> str:
    terms: list[str] = []
    task_count = 0
    for line in plan_block.splitlines():
        if line.startswith("title: "):
            terms.append(line[7:][:80])
        elif line.startswith("summary: "):
            terms.append(line[9:][:100])
        elif line.startswith("- task ") and task_count < 2 and "] " in line:
            description = line.split("] ", 1)[1].split("；", 1)[0]
            terms.append(description[:80])
            task_count += 1
    return " ".join(dict.fromkeys(term for term in terms if term))[:220]


def build_retrieval_query(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    query: str,
    current_turn_id: str | None = None,
) -> dict[str, Any]:
    current = " ".join(str(query or "").split())
    result: dict[str, Any] = {
        "originalQuery": current,
        "rewrittenQuery": current,
        "changed": False,
        "reason": "empty_query" if not current else "not_followup",
        "signals": [],
        "contexts": [],
        "planId": None,
        "evidenceIds": [],
    }
    if not current:
        return result
    signals = _signals(current)
    plan_block, plan_meta = history_context.plan_context(
        conn, tenant_id=tenant_id, thread_id=thread_id, max_tokens=260,
    )
    evidence = tool_evidence.recent_evidence(
        conn, tenant_id=tenant_id, thread_id=thread_id, limit=6,
    )
    previous = _last_user_message(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        current_turn_id=current_turn_id,
    )
    # A short follow-up after a plan or tool call is treated as anaphoric
    # even without an explicit pronoun ("字段在哪一行", "再看一个").
    if not signals and len(current) <= 40 and (plan_block or evidence):
        signals.append("short_followup")
    result["signals"] = signals
    result["planId"] = plan_meta.get("planId")
    result["evidenceIds"] = [
        str(item["evidenceId"]) for item in evidence[:4]
    ]
    if not signals:
        return result

    context_parts: list[str] = []
    for item in evidence[:4]:
        keywords = _evidence_keywords(item)
        if keywords:
            context_parts.append(keywords)
            result["contexts"].append("tool_evidence")
            break
    if plan_block:
        plan_text = _plan_retrieval_terms(plan_block)
        if plan_text:
            context_parts.append(plan_text)
        result["contexts"].append("plan")
    if previous and previous[1] != current:
        context_parts.append(previous[1][:100])
        result["contexts"].append("previous_user")

    rewritten = current
    for part in context_parts:
        if not part or part in rewritten:
            continue
        candidate = f"{rewritten} {part}"
        if len(candidate) > MAX_REWRITE_CHARS:
            room = max(0, MAX_REWRITE_CHARS - len(rewritten) - 3)
            if room <= 0:
                break
            candidate = f"{rewritten} | {part[:room]}"
        rewritten = candidate
    result["rewrittenQuery"] = rewritten
    result["changed"] = rewritten != current
    result["reason"] = "followup_context" if result["changed"] else "no_context"
    return result


__all__ = ["build_retrieval_query"]

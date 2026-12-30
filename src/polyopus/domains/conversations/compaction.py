"""Context compaction (LV2-03 / docs/28 MEM-002).

Trigger: 0.85 x model input window (auto) or explicit `/compact`.
Retained tail: roughly the newest 10% of the window, always preserving the
latest messages. Older messages are summarized through tiered inputs
(8k -> 4k -> deterministic placeholder) and validated with reference probes
(URLs / artifact ids / citations). A failed probe falls back to a deterministic
placeholder but the snapshot records ``degraded``/``degradedReason`` so a
lower-quality summary is never presented as a model summary.

The previous snapshot summary is an input to the next compaction: facts and
probes from the first version stay traceable after repeated compactions.
Every compaction records the covered sequence range and a source hash.

Every compaction writes a ``context_snapshots`` row + payload JSON and emits
replayable ``context.compacted`` / ``context.updated`` events. User-visible
messages are never deleted; future model context reads only the snapshot
summary + retained tail.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.domains.conversations import context_state, token_budget
from polyopus.platform.events.store import EventStore

COMPACT_THRESHOLD_RATIO = 0.85
RECENT_FRACTION = 0.10
SUMMARY_INPUT_TIERS = (8_000, 4_000)
MIN_RECENT_MESSAGES = 2
MIN_RECENT_TOKENS = 256
MIN_SUMMARY_SOURCE_CHARS = 200

Summarizer = Callable[[str], str]

_PROBE_RE = re.compile(
    r"https?://[^\s)>\]\"']+"
    r"|ar_[0-9a-fA-F]{6,}"
    r"|\[[^\]\n]{1,80}\]\([^)\n]{1,200}\)"
)
_SUMMARY_PROMPT = (
    "请将以下较早的对话压缩为简洁的中文摘要。必须保留：关键事实、已经做出的"
    "决定、尚未解决的问题、文件/工具引用，以及所有 URL 和 artifact id（如 ar_xxx）。"
    "如果已有摘要，必须把已有摘要中的事实、决定与引用合并进来，不得丢失。"
    "不要编造未出现的信息，只输出摘要正文：\n\n"
)


def threshold_tokens(max_input_tokens: int) -> int:
    return max(1, int(int(max_input_tokens) * COMPACT_THRESHOLD_RATIO))


def _rows_tokens(
    rows: list[sqlite3.Row], *, calibration: float = 1.0,
) -> int:
    return sum(
        token_budget.estimate_message_tokens(
            str(row["content"]), calibration=calibration,
        )
        for row in rows
    )


def source_hash(rows: list[sqlite3.Row]) -> str:
    """Stable hash of the exact messages covered by one compaction."""
    payload = [
        {
            "messageId": str(row["message_id"]),
            "seq": int(row["seq"]),
            "role": str(row["role"]),
            "content": str(row["content"]),
        }
        for row in rows
    ]
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _visible_rows(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    data_dir: Path | None = None,
) -> list[sqlite3.Row]:
    through_seq = 0
    snapshot = context_state.latest_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
    )
    if snapshot is not None:
        through_seq = int(snapshot.get("throughSeq") or 0)
    return list(conn.execute(
        "SELECT message_id, seq, role, content FROM messages"
        " WHERE tenant_id = ? AND thread_id = ? AND deleted_at IS NULL"
        " AND status = 'completed' AND role IN ('user', 'assistant')"
        " AND content <> '' AND seq > ? ORDER BY seq",
        (tenant_id, thread_id, through_seq),
    ).fetchall())


def split_recent_rows(
    rows: list[sqlite3.Row],
    *,
    max_input_tokens: int,
    calibration: float = 1.0,
    retain_fraction: float = RECENT_FRACTION,
) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    """Return (old_rows, recent_rows) keeping ~recent fraction of the window."""
    if len(rows) <= 1:
        return [], rows
    target = max(
        MIN_RECENT_TOKENS,
        int(max_input_tokens * max(0.01, retain_fraction)),
    )
    kept: list[sqlite3.Row] = []
    used = 0
    for row in reversed(rows):
        row_tokens = token_budget.estimate_message_tokens(
            str(row["content"]), calibration=calibration,
        )
        if (
            kept
            and len(kept) >= MIN_RECENT_MESSAGES
            and used + row_tokens > target
        ):
            break
        kept.append(row)
        used += row_tokens
        if len(kept) >= MIN_RECENT_MESSAGES and used >= target:
            break
    kept.reverse()
    split = len(rows) - len(kept)
    return rows[:split], kept


def _probes_in_text(text: str) -> list[str]:
    probes: list[str] = []
    for match in _PROBE_RE.findall(text):
        if match not in probes:
            probes.append(match)
    return probes


def extract_probes(rows: list[sqlite3.Row]) -> list[str]:
    seen: set[str] = set()
    probes: list[str] = []
    for row in rows:
        for match in _probes_in_text(str(row["content"])):
            if match not in seen:
                seen.add(match)
                probes.append(match)
                if len(probes) >= 20:
                    return probes
    return probes


def _probes_preserved(summary: str, probes: list[str]) -> bool:
    if not summary.strip():
        return False
    lowered = summary.lower()
    return all(probe.lower() in lowered for probe in probes)


def _fit_source(
    text: str, tier_tokens: int, *, calibration: float = 1.0,
) -> str:
    if token_budget.estimate_tokens(text, calibration=calibration) <= tier_tokens:
        return text
    estimate = max(1, token_budget.estimate_tokens(text, calibration=calibration))
    limit = max(
        MIN_SUMMARY_SOURCE_CHARS,
        int(len(text) * tier_tokens / estimate),
    )
    candidate = text[:limit]
    while (
        len(candidate) > MIN_SUMMARY_SOURCE_CHARS
        and token_budget.estimate_tokens(candidate, calibration=calibration)
        > tier_tokens
    ):
        limit = max(MIN_SUMMARY_SOURCE_CHARS, int(limit * 0.9))
        candidate = text[:limit]
    return candidate


def placeholder_summary(
    old_rows: list[sqlite3.Row], *, probes: list[str], reason: str,
    previous_summary: str = "",
) -> str:
    lines: list[str] = []
    if previous_summary.strip():
        lines.append("此前摘要（降级时保留以追溯更早事实）：")
        lines.append(previous_summary.strip())
    lines.append(
        f"较早的 {len(old_rows)} 条消息已压缩为占位摘要（{reason}）。"
    )
    if probes:
        lines.append("关键引用：" + "；".join(probes[:10]))
    for row in old_rows[-4:]:
        snippet = " ".join(str(row["content"]).split())[:180]
        if snippet:
            lines.append(f"- {row['role']}: {snippet}")
    return "\n".join(lines)


def _generate_summary(
    old_rows: list[sqlite3.Row],
    *,
    summarizer: Summarizer | None,
    calibration: float,
    previous_summary: str = "",
) -> tuple[str, str, bool, bool, str, str]:
    """Return (summary, strategy, probes_passed, degraded, reason, source)."""
    probes = extract_probes(old_rows)
    for probe in _probes_in_text(previous_summary):
        if probe not in probes:
            probes.append(probe)
    source = "\n".join(
        f"{row['role']}: {row['content']}" for row in old_rows
    )
    previous = previous_summary.strip()
    previous_block = (
        "已有摘要（必须保留其中的事实、决定与引用，并与新增对话合并）：\n"
        f"{previous}\n\n"
        if previous else ""
    )
    had_error = False
    if summarizer is not None:
        for tier in SUMMARY_INPUT_TIERS:
            trimmed = _fit_source(source, tier, calibration=calibration)
            prompt = (
                f"{_SUMMARY_PROMPT}{previous_block}"
                f"新增/待合并对话：\n{trimmed}"
            )
            try:
                raw = summarizer(prompt)
            except Exception:  # noqa: BLE001 - try smaller input tier
                had_error = True
                raw = ""
            summary = str(raw or "").strip()
            if summary and _probes_preserved(summary, probes):
                return summary, "summary", True, False, "", "model"
    if summarizer is None:
        reason = "摘要模型未配置"
    elif had_error:
        reason = "摘要模型调用失败或返回空摘要"
    else:
        reason = "摘要探针校验失败"
    return (
        placeholder_summary(
            old_rows, probes=probes, reason=reason,
            previous_summary=previous,
        ),
        "truncate",
        False,
        True,
        reason,
        "placeholder",
    )


def _empty_result(
    before: int,
    *,
    summary_source: str = "none",
    degraded: bool = False,
    reason: str = "",
) -> dict[str, Any]:
    return {
        "beforeTokens": before,
        "afterTokens": before,
        "strategy": "none",
        "snapshotRef": "",
        "probesPassed": True,
        "degraded": degraded,
        "degradedReason": reason,
        "summarySource": summary_source,
        "coveredSeqFrom": 0,
        "coveredSeqTo": 0,
        "sourceHash": "",
        "summaryHash": "",
        "previousSnapshotId": "",
    }


def compact_thread(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    max_input_tokens: int,
    mode: str = "auto",
    turn_id: str = "",
    before_tokens: int | None = None,
    other_tokens: int = 0,
    output_reserve: int = token_budget.DEFAULT_OUTPUT_RESERVE,
    summarizer: Summarizer | None = None,
    data_dir: Path | None = None,
    calibration: float = 1.0,
    retain_fraction: float = RECENT_FRACTION,
) -> dict[str, Any]:
    """Compact one thread; returns the CompactResult contract shape."""
    mode = (mode or "auto").strip().lower()
    if mode not in ("auto", "clear", "compress"):
        mode = "auto"
    rows = _visible_rows(
        conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
    )
    history_tokens = _rows_tokens(rows, calibration=calibration)
    if before_tokens is None:
        effective_before = history_tokens + max(0, int(other_tokens))
    else:
        effective_before = max(0, int(before_tokens))
    limit = threshold_tokens(max_input_tokens)

    if mode == "auto" and effective_before < limit:
        return _empty_result(effective_before)

    old_rows, recent_rows = split_recent_rows(
        rows,
        max_input_tokens=max_input_tokens,
        calibration=calibration,
        retain_fraction=retain_fraction,
    )
    if not old_rows:
        return _empty_result(effective_before)

    previous = context_state.latest_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
    )
    previous_summary = str(previous.get("summary") or "") if previous else ""
    previous_snapshot_id = str(previous.get("snapshotId") or "") if previous else ""

    if mode == "clear":
        summary = ""
        event_strategy = "evict"
        probes_passed = True
        degraded = False
        degraded_reason = ""
        summary_source = "none"
    else:
        (
            summary, event_strategy, probes_passed,
            degraded, degraded_reason, summary_source,
        ) = _generate_summary(
            old_rows,
            summarizer=summarizer,
            calibration=calibration,
            previous_summary=previous_summary,
        )

    through_seq = int(old_rows[-1]["seq"])
    covered_seq_from = int(old_rows[0]["seq"])
    covered_hash = source_hash(old_rows)
    summary_hash = (
        hashlib.sha256(summary.encode("utf-8")).hexdigest() if summary else ""
    )
    recent_ids = [str(row["message_id"]) for row in recent_rows]
    recent_tokens = _rows_tokens(recent_rows, calibration=calibration)
    summary_tokens = token_budget.estimate_tokens(
        summary, calibration=calibration,
    ) if summary else 0
    other = max(0, int(other_tokens))
    after_tokens = other + (summary_tokens if summary else 0) + recent_tokens
    after_tokens = min(after_tokens, effective_before) if effective_before else after_tokens
    payload_turn = str(turn_id or "manual")
    saved = context_state.save_snapshot(
        conn,
        tenant_id=tenant_id,
        thread_id=thread_id,
        turn_id=payload_turn,
        before_tokens=effective_before,
        after_tokens=after_tokens,
        strategy=event_strategy,
        through_seq=through_seq,
        summary=summary,
        recent_message_ids=recent_ids,
        data_dir=data_dir,
        extra={
            "oldMessages": len(old_rows),
            "recentMessages": len(recent_rows),
            "probesPassed": probes_passed,
            "maxInputTokens": int(max_input_tokens),
            "outputReserve": int(output_reserve),
            "degraded": degraded,
            "degradedReason": degraded_reason,
            "summarySource": summary_source,
            "coveredSeqFrom": covered_seq_from,
            "coveredSeqTo": through_seq,
            "sourceHash": covered_hash,
            "summaryHash": summary_hash,
            "previousSnapshotId": previous_snapshot_id,
        },
    )
    store.append(
        thread_id,
        "context.compacted",
        {
            "before": effective_before,
            "after": after_tokens,
            "strategy": event_strategy,
            "snapshotId": saved["snapshotId"],
            "degraded": degraded,
            "degradedReason": degraded_reason,
            "summarySource": summary_source,
            "coveredSeqFrom": covered_seq_from,
            "coveredSeqTo": through_seq,
            "sourceHash": covered_hash,
            "previousSnapshotId": previous_snapshot_id,
        },
        tenant_id=tenant_id,
        turn_id=turn_id or None,
    )
    breakdown = {
        "summary": summary_tokens,
        "recent": recent_tokens,
        "context": effective_before,
        "budget": max(1, int(max_input_tokens) - int(output_reserve)),
    }
    store.append(
        thread_id,
        "context.updated",
        {"used": after_tokens, "max": int(max_input_tokens), "breakdown": breakdown},
        tenant_id=tenant_id,
        turn_id=turn_id or None,
    )
    return {
        "beforeTokens": effective_before,
        "afterTokens": after_tokens,
        "strategy": event_strategy,
        "snapshotRef": saved["payloadRef"],
        "probesPassed": probes_passed,
        "degraded": degraded,
        "degradedReason": degraded_reason,
        "summarySource": summary_source,
        "coveredSeqFrom": covered_seq_from,
        "coveredSeqTo": through_seq,
        "sourceHash": covered_hash,
        "summaryHash": summary_hash,
        "previousSnapshotId": previous_snapshot_id,
    }


__all__ = [
    "COMPACT_THRESHOLD_RATIO",
    "RECENT_FRACTION",
    "SUMMARY_INPUT_TIERS",
    "compact_thread",
    "extract_probes",
    "placeholder_summary",
    "source_hash",
    "split_recent_rows",
    "threshold_tokens",
]

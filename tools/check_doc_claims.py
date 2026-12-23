"""Gate: closed audit claims must have real code evidence (O-11).

``docs/44-深度审计清单.md`` lists deep-audit gaps (N-xx). A row marked
``已闭环``/``✅ 已落`` is a product claim; this gate probes the repository for
matching code evidence (and checks planned capability entries) so a doc
checkbox can never get ahead of the implementation again.

Usage:
    python tools/check_doc_claims.py
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC_REL = Path("docs/44-深度审计清单.md")
IMPLEMENTED_REL = Path("schemas/api/implemented.json")
CAPABILITIES_REL = Path("contracts/capabilities.json")
OPTIMIZATION_DOC_REL = Path("docs/59-全项目优化清单-v3-对照Octop.md")
CLOSED_MARKERS = ("已闭环", "✅ 已落")


def _implemented_ops(root: Path) -> set[tuple[str, str]]:
    path = root / IMPLEMENTED_REL
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {
        (str(op.get("method", "")).upper(), str(op.get("path", "")))
        for op in data.get("ops", [])
        if isinstance(op, dict)
    }


def _planned_capabilities(root: Path) -> set[str]:
    path = root / CAPABILITIES_REL
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {
        str(cap.get("id", ""))
        for cap in data.get("capabilities", [])
        if isinstance(cap, dict) and cap.get("status") == "planned"
    }


def _probe_attachment_resize(root: Path) -> bool:
    source = root / "src/polyopus/domains/conversations/attachments.py"
    if not source.is_file():
        return False
    text = source.read_text(encoding="utf-8")
    resized = bool(re.search(r"resize_image|Image\.open|\.thumbnail\(", text))
    return resized and "2048" in text


def _probe_retry_after_header(root: Path) -> bool:
    auth = root / "src/polyopus/api/routers/auth.py"
    app = root / "src/polyopus/api/app.py"
    if not auth.is_file() or not app.is_file():
        return False
    return "retry_after=remaining" in auth.read_text(encoding="utf-8") and (
        "Retry-After" in app.read_text(encoding="utf-8")
    )


def _probe_labels_endpoints(root: Path) -> bool:
    ops = _implemented_ops(root)
    return (
        ("GET", "/api/v1/tool-labels") in ops
        and ("GET", "/api/v1/skill-labels") in ops
    )


def _probe_backup_surface(root: Path) -> bool:
    ops = _implemented_ops(root)
    required = {
        ("GET", "/api/v1/admin/backup"),
        ("POST", "/api/v1/admin/backup"),
        ("GET", "/api/v1/admin/backup/status"),
        ("POST", "/api/v1/admin/backup/{backup_id}/restore"),
        ("PUT", "/api/v1/admin/backup/auto"),
    }
    service = root / "src/polyopus/domains/backup/service.py"
    if not required <= ops or not service.is_file():
        return False
    text = service.read_text(encoding="utf-8")
    return (
        "manifest_json" in text
        and "checksum" in text
        and (root / "scripts/restore_drill.py").is_file()
    )


def _probe_unread_surface(root: Path) -> bool:
    ops = _implemented_ops(root)
    if ("POST", "/api/v1/threads/{thread_id}/read") not in ops:
        return False
    rail = root / "web/src/features/chat/components/ThreadRail.tsx"
    return rail.is_file() and "unreadCount" in rail.read_text(encoding="utf-8")


def _probe_housekeeping_matrix(root: Path) -> bool:
    doc = root / "docs/16-稳定性与长期演进.md"
    loops = root / "src/polyopus/workers/loop_jobs.py"
    if not doc.is_file() or not loops.is_file():
        return False
    text = doc.read_text(encoding="utf-8")
    if "### 9A. Housekeeping" not in text:
        return False
    section = text.split("### 9A. Housekeeping", 1)[1].split("### 9B.", 1)[0]
    rows = [
        line for line in section.splitlines()
        if line.startswith("|") and not line.startswith("|---")
        and not line.startswith("| 任务 |")
    ]
    return len(rows) >= 8 and "PeriodicSpec" in loops.read_text(encoding="utf-8")


def _probe_ingest_limits(root: Path) -> bool:
    """N-07: parse/embedding concurrency bound + RESOURCE failure marker."""
    catalog = root / "src/polyopus/domains/knowledge/catalog.py"
    embedding = root / "src/polyopus/domains/knowledge/embedding.py"
    extract = root / "src/polyopus/domains/knowledge/extract.py"
    if not catalog.is_file() or not embedding.is_file() or not extract.is_file():
        return False
    text = (
        catalog.read_text(encoding="utf-8")
        + embedding.read_text(encoding="utf-8")
        + extract.read_text(encoding="utf-8")
    )
    return "Semaphore" in text and "RESOURCE" in text


def _probe_token_format(root: Path) -> bool:
    api = root / "web/src/features/usage/api.ts"
    overview = root / "web/src/routes/usage/UsageOverview.tsx"
    doc = root / "docs/04-界面交互.md"
    if not api.is_file() or not overview.is_file() or not doc.is_file():
        return False
    api_text = api.read_text(encoding="utf-8")
    return (
        "function formatTokens" in api_text
        and "1.2M/3.4K" in doc.read_text(encoding="utf-8")
        and "tokens`" in overview.read_text(encoding="utf-8")
    )


def _probe_ws_frame_limits(root: Path) -> bool:
    api_dir = root / "src/polyopus/api"
    if not api_dir.is_dir():
        return False
    text = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in api_dir.rglob("*.py")
    )
    return all(
        marker in text
        for marker in ("WebSocket", "FRAME_INVALID", "FRAME_RATE_LIMITED")
    )


CLAIMS: dict[str, dict[str, object]] = {
    "N-01": {
        "title": "backup endpoints + manifest/checksum + restore drill",
        "probe": _probe_backup_surface,
        "capabilities": (),
    },
    "N-02": {
        "title": "thread unread_count + read endpoint + rail badge",
        "probe": _probe_unread_surface,
        "capabilities": (),
    },
    "N-03": {
        "title": "attachment 2048 resize",
        "probe": _probe_attachment_resize,
        "capabilities": (),
    },
    "N-04": {
        "title": "login lockout Retry-After header",
        "probe": _probe_retry_after_header,
        "capabilities": (),
    },
    "N-05": {
        "title": "tool/skill localized labels endpoints",
        "probe": _probe_labels_endpoints,
        "capabilities": ("api-tool-labels", "api-skill-labels"),
    },
    "N-06": {
        "title": "housekeeping matrix + unified periodic JobRuntime loops",
        "probe": _probe_housekeeping_matrix,
        "capabilities": (),
    },
    "N-07": {
        "title": "knowledge ingest parse concurrency/memory limit",
        "probe": _probe_ingest_limits,
        "capabilities": (),
    },
    "N-08": {
        "title": "WebSocket frame validation and rate limit",
        "probe": _probe_ws_frame_limits,
        "capabilities": (),
    },
    "N-09": {
        "title": "compact token format + exact token title",
        "probe": _probe_token_format,
        "capabilities": (),
    },
}


def check_optimization_ledger(root: Path = ROOT) -> list[str]:
    """Every checked O-xx card must have a completion log entry (and vice versa)."""
    doc = root / OPTIMIZATION_DOC_REL
    if not doc.is_file():
        return []
    text = doc.read_text(encoding="utf-8")
    checked = set(re.findall(r"^### \[x\] (O-\d+[a-z]?)\b", text, re.M))
    log_lines = [
        line for line in text.splitlines()
        if line.startswith("- 2026") and "完成" in line
    ]
    joined = " ".join(log_lines)
    logged = set(re.findall(r"`(O-\d+[a-z]?)`", joined))
    errors: list[str] = []
    missing_logs = sorted(checked - logged)
    if missing_logs:
        errors.append(
            f"{OPTIMIZATION_DOC_REL}: checked cards missing completion log: {missing_logs}"
        )
    missing_checks = sorted(logged - checked)
    if missing_checks:
        errors.append(
            f"{OPTIMIZATION_DOC_REL}: completion log exists but card unchecked: {missing_checks}"
        )
    return errors


def check_retry_after_alignment(root: Path = ROOT) -> list[str]:
    """docs/29 Retry-After/idempotency claims must match implemented behavior."""
    doc = root / "docs/29-API与错误码总表.md"
    if not doc.is_file():
        return [f"missing API doc: {doc.relative_to(root)}"]
    text = doc.read_text(encoding="utf-8")
    errors: list[str] = []
    if re.search(r"409\s+`CONFLICT`[^\n]*Retry-After", text):
        errors.append(
            "docs/29 still claims generic 409 CONFLICT carries Retry-After; "
            "only 423 LOGIN_LOCKED and 429 RATE_LIMITED/QUEUE_FULL do"
        )
    if "idempotency_keys(key, user_id, route, request_hash" in text:
        errors.append(
            "docs/29 still claims the idempotency_keys table is implemented; "
            "mark it planned/actual key strategy instead"
        )
    app = root / "src/polyopus/api/app.py"
    auth = root / "src/polyopus/api/routers/auth.py"
    rate_limit = root / "src/polyopus/api/middleware/rate_limit.py"
    conversations = root / "src/polyopus/domains/conversations/service.py"
    code_ok = (
        app.is_file() and '"Retry-After"' in app.read_text(encoding="utf-8")
        and auth.is_file() and "retry_after=remaining" in auth.read_text(encoding="utf-8")
        and rate_limit.is_file()
        and "Retry-After" in rate_limit.read_text(encoding="utf-8")
        and conversations.is_file()
        and "retry_after=retry_after" in conversations.read_text(encoding="utf-8")
    )
    if not code_ok:
        errors.append("Retry-After implementation missing one of login/rate-limit/queue paths")
    rows = {
        cells[0]: " ".join(cells)
        for cells in (
            [cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in text.splitlines() if line.startswith("|")
        )
        if cells
    }
    for code in ("LOGIN_LOCKED", "RATE_LIMITED", "QUEUE_FULL"):
        if "Retry-After" not in rows.get(f"`{code}`", ""):
            errors.append(f"docs/29 row for {code} must document Retry-After")
    return errors


def _claim_rows(text: str) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and cells[0] in CLAIMS:
            rows[cells[0]] = cells
    return rows


def _row_closed(cells: list[str]) -> bool:
    joined = " ".join(cells[1:])
    return any(marker in joined for marker in CLOSED_MARKERS)


def check_claims(root: Path = ROOT) -> list[str]:
    doc = root / DOC_REL
    if not doc.is_file():
        return [f"missing audit doc: {DOC_REL}"]
    rows = _claim_rows(doc.read_text(encoding="utf-8"))
    planned = _planned_capabilities(root)
    errors: list[str] = []
    for claim_id, spec in CLAIMS.items():
        cells = rows.get(claim_id)
        if cells is None:
            errors.append(f"{claim_id}: missing row in {DOC_REL}")
            continue
        closed = _row_closed(cells)
        probe = spec["probe"]
        if not isinstance(probe, Callable):
            errors.append(f"{claim_id}: invalid probe configuration")
            continue
        implemented = bool(probe(root))
        declared_planned = [
            str(cap) for cap in spec["capabilities"] if str(cap) in planned
        ]
        if closed and not implemented:
            errors.append(
                f"{claim_id}: {DOC_REL} claims closed ({spec['title']}) "
                "but code evidence is missing; mark it unclosed/planned or implement it"
            )
        if closed and declared_planned:
            errors.append(
                f"{claim_id}: {DOC_REL} claims closed but "
                f"contracts/capabilities.json still marks {declared_planned} planned"
            )
        if not closed and implemented:
            errors.append(
                f"{claim_id}: code evidence exists for {spec['title']} "
                "but the audit doc is not marked closed"
            )
    errors.extend(check_retry_after_alignment(root))
    errors.extend(check_optimization_ledger(root))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check_doc_claims")
    parser.parse_args(argv)
    errors = check_claims()
    if errors:
        for error in errors:
            print(f"error: {error}")
        return 1
    print("doc claims match code evidence")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

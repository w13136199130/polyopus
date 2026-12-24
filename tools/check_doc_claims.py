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
from typing import cast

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



def _probe_context_budget(root: Path) -> bool:
    token_budget = root / "src/polyopus/domains/conversations/token_budget.py"
    doc = root / "docs/13-记忆与上下文设计.md"
    if not token_budget.is_file() or not doc.is_file():
        return False
    code = token_budget.read_text(encoding="utf-8")
    text = doc.read_text(encoding="utf-8")
    return (
        "max_input_tokens" in code
        and "record_usage_calibration" in code
        and "32k" in text and "200k" in text
    )


def _probe_memory_extraction(root: Path) -> bool:
    """D-09 target: lease/checkpoint idempotency + candidate TTL."""
    jobs = root / "src/polyopus/domains/memory/extraction_jobs.py"
    atoms = root / "src/polyopus/domains/memory/atoms.py"
    if not jobs.is_file() or not atoms.is_file():
        return False
    job_text = jobs.read_text(encoding="utf-8")
    atom_text = atoms.read_text(encoding="utf-8")
    return (
        "lease_until" in job_text
        and "checkpoint" in job_text
        and ("expires_at" in atom_text or "candidate_ttl" in atom_text)
    )


def _probe_memory_batch(root: Path) -> bool:
    """ME-1 target: 10k raw / 20 items+candidates / 2048 output / 5m idle / 6h interval."""
    extractor = root / "src/polyopus/domains/memory/extractor.py"
    atoms = root / "src/polyopus/domains/memory/atoms.py"
    api = root / "src/polyopus/domains/memory/api.py"
    ui = root / "web/src/routes/personalization/MemorySettingsTab.tsx"
    if not all(path.is_file() for path in (extractor, atoms, api, ui)):
        return False
    code = extractor.read_text(encoding="utf-8")
    review = atoms.read_text(encoding="utf-8")
    settings = api.read_text(encoding="utf-8")
    web = ui.read_text(encoding="utf-8")
    return (
        "MAX_RAW_CHARS = 10_000" in code
        and "MAX_OUTPUT_TOKENS = 2048" in code
        and "MAX_BATCH_ITEMS = 20" in code
        and "REVIEW_BATCH_LIMIT = 20" in review
        and '"idleMinutes": 5' in settings
        and '"intervalMinutes": 360' in settings
        and "idleMinutes: 5" in web
        and "intervalMinutes: 360" in web
    )


def _probe_model_prices(root: Path) -> bool:
    ops = _implemented_ops(root)
    usage = root / "src/polyopus/domains/usage/service.py"
    migrations = root / "migrations"
    has_ddl = False
    if migrations.is_dir():
        for path in migrations.glob("*.sql"):
            if "CREATE TABLE model_prices" in path.read_text(
                encoding="utf-8", errors="ignore",
            ):
                has_ddl = True
                break
    return (
        ("GET", "/api/v1/admin/model-prices") in ops
        and ("PUT", "/api/v1/admin/model-prices") in ops
        and usage.is_file()
        and "model_prices" in usage.read_text(encoding="utf-8")
        and has_ddl
    )


def _probe_security_loop(root: Path) -> bool:
    files = [
        root / "src/polyopus/domains/security/ai_guard.py",
        root / "src/polyopus/platform/security/egress.py",
        root / "src/polyopus/platform/security/secretbox.py",
        root / "src/polyopus/platform/security/keyring_rotation.py",
        root / "tests/security/test_ai_content_safety.py",
    ]
    if not all(path.is_file() for path in files):
        return False
    guard = files[0].read_text(encoding="utf-8")
    egress = files[1].read_text(encoding="utf-8")
    return "detect_prompt_injection" in guard and "pinned_http_request" in egress


def _probe_agent_version_lock(root: Path) -> bool:
    ops = _implemented_ops(root)
    threads = root / "src/polyopus/domains/conversations/threads.py"
    service = root / "src/polyopus/domains/conversations/service.py"
    tests = root / "tests/integration/test_thread_upgrade_d12.py"
    if not threads.is_file() or not service.is_file() or not tests.is_file():
        return False
    convo = service.read_text(encoding="utf-8") + threads.read_text(encoding="utf-8")
    return (
        ("POST", "/api/v1/threads/{thread_id}/upgrade-agent-version") in ops
        and "upgrade_thread_agent_version" in convo
        and "agent_version_id" in convo
    )


def _probe_stream_state_machine(root: Path) -> bool:
    """D-16 full contract: explicit error/failed turn states, not only connection."""
    store = root / "web/src/features/chat/streamStore.ts"
    stream = root / "web/src/features/chat/useChatStream.ts"
    transport = root / "web/src/lib/stream/transport.ts"
    if not store.is_file() or not stream.is_file() or not transport.is_file():
        return False
    text = store.read_text(encoding="utf-8")
    return (
        '"idle"' in text and '"optimistic"' in text and '"streaming"' in text
        and '"error"' in text and '"failed"' in text and "retry()" in text
        and "rollback" in text and "reconnecting" in transport.read_text(encoding="utf-8")
    )


def _probe_i18n_a11y_pages(root: Path) -> bool:
    files = [
        root / "web/src/lib/i18n.ts",
        root / "web/e2e/a11y-i18n.spec.ts",
        root / "web/src/features/chat/components/SessionMenu.test.tsx",
    ]
    if not all(path.is_file() for path in files):
        return False
    package = root / "web/package.json"
    return package.is_file() and "@axe-core/playwright" in package.read_text(encoding="utf-8")


def _probe_burn_rate_alerts(root: Path) -> bool:
    """D-18 full contract: dual-window burn-rate rules + trace sampling."""
    tracing = root / "src/polyopus/platform/telemetry/tracing.py"
    alerts = root / "docs/observability/alerts.yml"
    if not tracing.is_file() or not alerts.is_file():
        return False
    t = tracing.read_text(encoding="utf-8")
    a = alerts.read_text(encoding="utf-8")
    return (
        "should_sample" in t
        and "14.4" in a and "6.0" in a
        and "burn_rate" in a
        and "[5m]" in a and "[1h]" in a
    )


def _probe_backup_encryption(root: Path) -> bool:
    service = root / "src/polyopus/domains/backup/service.py"
    drill = root / "scripts/restore_drill.py"
    reports = root / "docs/reports"
    if not service.is_file() or not drill.is_file() or not reports.is_dir():
        return False
    text = service.read_text(encoding="utf-8")
    return (
        "POLYBOX1" in text and "secretbox" in text
        and "cipherSha256" in text and "replicate_backup" in text
        and any(reports.glob("*restore*drill*"))
    )


def _probe_dual_run(root: Path) -> bool:
    dual = root / "src/polyopus/platform/db/dual_run.py"
    if not dual.is_file():
        return False
    text = dual.read_text(encoding="utf-8")
    return all(name in text for name in (
        "def shadow_read", "def verify_sqlite_rollback", "def rollback_config_to_sqlite",
    ))


def _probe_compaction_ladder(root: Path) -> bool:
    compact = root / "src/polyopus/domains/conversations/compaction.py"
    routes = root / "src/polyopus/api/routers/threads.py"
    dialog = root / "web/src/features/chat/components/ContextBudgetDialog.tsx"
    if not compact.is_file() or not routes.is_file() or not dialog.is_file():
        return False
    text = compact.read_text(encoding="utf-8")
    return (
        "SUMMARY_INPUT_TIERS" in text and "8_000" in text and "4_000" in text
        and "placeholder_summary" in text
        and "compact_thread" in routes.read_text(encoding="utf-8")
        and "chat-context-compact" in dialog.read_text(encoding="utf-8")
    )


def _probe_fe2_renderer_sdk(root: Path) -> bool:
    files = [
        root / "src/polyopus/domains/tools/ui.py",
        root / "web/src/features/tools/renderer.ts",
        root / "web/src/features/tools/ToolResultRenderer.tsx",
        root / "tests/unit/test_tool_ui_contract.py",
        root / "web/src/features/tools/renderer.test.tsx",
    ]
    if not all(path.is_file() for path in files):
        return False
    renderer = (root / "web/src/features/tools/renderer.ts").read_text(encoding="utf-8")
    component = (root / "web/src/features/tools/ToolResultRenderer.tsx").read_text(encoding="utf-8")
    return (
        "TOOL_RENDERER_API_VERSION = 1" in renderer
        and "loadToolRendererModule" in renderer
        and "createToolRendererHost" in renderer
        and "ErrorBoundary" in component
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
    "D-08": {
        "title": "per-model context budget tiers + calibration",
        "probe": _probe_context_budget,
        "capabilities": (),
    },
    "D-09": {
        "title": "memory extraction lease/checkpoint + candidate lifecycle",
        "probe": _probe_memory_extraction,
        "capabilities": (),
    },
    "D-10": {
        "title": "model_prices table + unified usage pricing",
        "probe": _probe_model_prices,
        "capabilities": (),
    },
    "D-11": {
        "title": "prompt-injection / egress / keyring security loop",
        "probe": _probe_security_loop,
        "capabilities": (),
    },
    "D-12": {
        "title": "agent version lock + turn snapshot + explicit upgrade",
        "probe": _probe_agent_version_lock,
        "capabilities": (),
    },
    "D-16": {
        "title": "frontend stream state machine incl error/failed",
        "probe": _probe_stream_state_machine,
        "capabilities": (),
    },
    "D-17": {
        "title": "page-level a11y/i18n acceptance gate",
        "probe": _probe_i18n_a11y_pages,
        "capabilities": (),
    },
    "D-18": {
        "title": "dual-window burn-rate alerts + trace sampling",
        "probe": _probe_burn_rate_alerts,
        "capabilities": (),
    },
    "D-19": {
        "title": "backup encryption/checksum/offsite + restore drill",
        "probe": _probe_backup_encryption,
        "capabilities": (),
    },
    "D-20": {
        "title": "PostgreSQL dual-run/shadow read/rollback helpers",
        "probe": _probe_dual_run,
        "capabilities": (),
    },
    "ME-1": {
        "title": "memory extraction batch parameters + triggers",
        "probe": _probe_memory_batch,
        "capabilities": (),
    },
    "CT-3": {
        "title": "manual compact + 8k/4k/placeholder ladder",
        "probe": _probe_compaction_ladder,
        "capabilities": (),
    },
    "FE-2": {
        "title": "versioned tool UI renderer SDK + error-boundary fallback",
        "probe": _probe_fe2_renderer_sdk,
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
        probe_obj = spec["probe"]
        if not callable(probe_obj):
            errors.append(f"{claim_id}: invalid probe configuration")
            continue
        probe = cast(Callable[[Path], bool], probe_obj)
        implemented = bool(probe(root))
        capabilities = cast(tuple[str, ...], spec["capabilities"])
        declared_planned = [
            str(cap) for cap in capabilities if str(cap) in planned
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

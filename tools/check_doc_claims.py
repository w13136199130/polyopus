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
    "N-08": {
        "title": "WebSocket frame validation and rate limit",
        "probe": _probe_ws_frame_limits,
        "capabilities": (),
    },
}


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

"""LV3-03 changed-line coverage gate.

Measures coverage of executable lines changed against a base revision. CI
passes ``--coverage-json`` produced by pytest-cov/coverage.py
(``coverage json`` format). The gate enforces a threshold and refuses any
allowlist growth: ``contracts/changed_coverage_allowlist.json`` must stay
empty.

The diff parser and coverage computation are pure stdlib helpers so they can
be unit-tested without coverage.py installed.

Usage:
    python tools/changed_line_coverage.py \
        --base origin/main --coverage-json coverage.json --threshold 70
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "contracts" / "changed_coverage_allowlist.json"
SOURCE_PREFIXES = ("src/polyopus/", "tools/", "scripts/")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(text: str) -> dict[str, set[int]]:
    """Return ``{relative_path: {changed new-file line numbers}}``.

    Only added/replacement lines are counted (context lines are skipped);
    deleted lines have no new-file line number.
    """
    changed: dict[str, set[int]] = {}
    current: str | None = None
    new_line = 0
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            current = None
            in_hunk = False
            continue
        if in_hunk:
            match = HUNK.match(line)
            if match:
                new_line = int(match.group(1))
                continue
            if line.startswith("+"):
                if current is not None:
                    changed.setdefault(current, set()).add(new_line)
                new_line += 1
                continue
            if line.startswith("-"):
                continue
            if line.startswith(" "):
                new_line += 1
                continue
            if line.startswith("\\"):
                continue
            in_hunk = False
        if line.startswith("--- "):
            continue
        if line.startswith("+++ "):
            raw = line[4:].strip()
            in_hunk = False
            if raw == "/dev/null":
                current = None
                continue
            if raw.startswith("b/"):
                raw = raw[2:]
            current = raw
            continue
        match = HUNK.match(line)
        if match:
            new_line = int(match.group(1))
            in_hunk = current is not None
    return changed


def filter_source_files(changed: dict[str, set[int]]) -> dict[str, set[int]]:
    return {
        path: lines for path, lines in changed.items()
        if path.endswith(".py") and path.startswith(SOURCE_PREFIXES)
    }


def _normalize_coverage_paths(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    files = data.get("files") or {}
    normalized: dict[str, dict[str, Any]] = {}
    root = ROOT.resolve()
    for name, entry in files.items():
        raw = Path(str(name))
        candidate = raw if raw.is_absolute() else (root / raw)
        try:
            rel = candidate.resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            rel = str(name).replace("\\", "/")
        normalized[rel] = entry
    return normalized


def compute_coverage(
    changed: dict[str, set[int]],
    coverage: dict[str, Any],
) -> dict[str, Any]:
    covered_by_file = _normalize_coverage_paths(coverage)
    total = 0
    covered_total = 0
    files_report: list[dict[str, Any]] = []
    for path in sorted(changed):
        changed_lines = changed[path]
        entry = covered_by_file.get(path)
        if entry is None:
            # A changed source file absent from coverage was never imported.
            executable = set(changed_lines)
            executed: set[int] = set()
        else:
            executed = {int(n) for n in entry.get("executed_lines") or []}
            missing = {int(n) for n in entry.get("missing_lines") or []}
            executable = (executed | missing) & changed_lines
        hit = executable & executed
        total += len(executable)
        covered_total += len(hit)
        if executable:
            files_report.append({
                "file": path,
                "total": len(executable),
                "covered": len(hit),
                "uncovered": sorted(executable - hit),
            })
    percent = (covered_total / total * 100.0) if total else 100.0
    return {
        "total": total,
        "covered": covered_total,
        "percent": percent,
        "files": files_report,
    }


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False,
    )


def _resolve_base(base: str | None) -> str:
    if not base:
        return "HEAD"
    merge = _git("merge-base", base, "HEAD")
    if merge.returncode == 0 and merge.stdout.strip():
        return merge.stdout.strip()
    return base


def collect_changed_lines(base: str | None) -> dict[str, set[int]]:
    resolved = _resolve_base(base)
    diff = _git("diff", "--unified=0", "--diff-filter=AM", resolved, "--", "*.py")
    if diff.returncode not in (0, 1):
        raise RuntimeError(diff.stderr.strip() or "git diff failed")
    changed = parse_unified_diff(diff.stdout)
    # Untracked files are not in `git diff`; count all their lines as changed
    # so a local pre-commit run still catches brand-new uncovered modules.
    untracked = _git("ls-files", "--others", "--exclude-standard", "--", "*.py")
    if untracked.returncode == 0:
        for line in untracked.stdout.splitlines():
            rel = line.strip().replace("\\", "/")
            if not rel.startswith(SOURCE_PREFIXES):
                continue
            path = ROOT / rel
            if path.is_file():
                count = len(path.read_text(encoding="utf-8").splitlines())
                if count:
                    changed.setdefault(rel, set()).update(range(1, count + 1))
    return filter_source_files(changed)


def check_allowlist(path: Path = ALLOWLIST) -> None:
    if not path.is_file():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data.get("files") or {}
    if files:
        raise ValueError(
            "changed coverage allowlist is not empty; remove allowlisted "
            f"entries and add tests instead: {sorted(files)}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LV3-03 changed-line coverage")
    parser.add_argument("--base", default=None)
    parser.add_argument("--coverage-json", required=True)
    parser.add_argument("--threshold", type=float, default=70.0)
    parser.add_argument("--allowlist", default=str(ALLOWLIST))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        check_allowlist(Path(args.allowlist))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    changed = collect_changed_lines(args.base)
    coverage_path = Path(args.coverage_json)
    coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    report = compute_coverage(changed, coverage)
    report["threshold"] = args.threshold
    report["ok"] = report["percent"] >= args.threshold
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"changed-line coverage: {report['covered']}/{report['total']} "
            f"({report['percent']:.1f}%, min {args.threshold:.1f}%)"
        )
        for item in report["files"]:
            print(
                f"  {item['file']}: {item['covered']}/{item['total']} "
                f"uncovered={item['uncovered']}"
            )
        print("CHANGED COVERAGE GATE: " + ("PASS" if report["ok"] else "FAIL"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

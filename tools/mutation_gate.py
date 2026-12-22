"""LV3-03 deterministic mutation gate for critical modules.

Runs explicit, curated mutants from ``contracts/mutation_targets.json``
against targeted tests. Each mutant is applied to a temporary copy of ``src``
so the working tree is never modified; the tests run with pytest's
``pythonpath`` pointed at that copy. A mutant is killed only when pytest exits
with code 1 (test failure), which avoids counting syntax/collection errors as
kills.

The gate is stdlib-only (no network/tool installation required) and mirrors
the mutmut/Stryker workflow in CI for security, concurrency and accounting
modules.

Usage:
    uv run python tools/mutation_gate.py
    uv run python tools/mutation_gate.py --list
    uv run python tools/mutation_gate.py --json-out docs/reports/mutation-report.json
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "contracts" / "mutation_targets.json"


def load_targets(path: Path = CONFIG) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    mutants = data.get("mutants")
    if not isinstance(mutants, list) or not mutants:
        raise ValueError("mutation targets must contain a non-empty mutants list")
    return data


def _pythonpath(temp_src: Path) -> str:
    entries = [str(temp_src), str(ROOT), str(ROOT / "generated" / "py")]
    return os.pathsep.join(entries)


def run_mutant(
    mutant: dict[str, Any], temp_src: Path,
) -> dict[str, Any]:
    rel_file = str(mutant["file"])
    source_path = ROOT / rel_file
    target_path = temp_src / rel_file.removeprefix("src/")
    original = source_path.read_text(encoding="utf-8")
    old = str(mutant["old"])
    new = str(mutant["new"])
    if original.count(old) != 1:
        return {
            "id": mutant["id"], "status": "invalid",
            "detail": f"expected 1 match for mutation source, got {original.count(old)}",
        }
    tests = [str(item) for item in mutant.get("tests") or []]
    if not tests:
        return {"id": mutant["id"], "status": "invalid", "detail": "no tests"}
    for test in tests:
        test_file = ROOT / test.split("::", 1)[0]
        if not test_file.is_file():
            return {
                "id": mutant["id"], "status": "invalid",
                "detail": f"missing test file {test}",
            }
    original_temp = target_path.read_text(encoding="utf-8")
    target_path.write_text(original.replace(old, new, 1), encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = _pythonpath(temp_src)
    command = [
        sys.executable, "-m", "pytest", "-q",
        "-o", f"pythonpath={_pythonpath(temp_src)}",
        *tests,
    ]
    try:
        result = subprocess.run(
            command, cwd=ROOT, env=env, capture_output=True, text=True,
            check=False,
        )
    finally:
        target_path.write_text(original_temp, encoding="utf-8")
    if result.returncode == 1:
        return {"id": mutant["id"], "status": "killed"}
    if result.returncode == 0:
        return {"id": mutant["id"], "status": "survived"}
    output = (result.stdout + result.stderr)[-1000:]
    return {
        "id": mutant["id"], "status": "error",
        "detail": f"pytest exit {result.returncode}: {output}",
    }


def run_gate(
    *,
    config_path: Path = CONFIG,
    only: str | None = None,
    keep_temp: bool = False,
) -> dict[str, Any]:
    config = load_targets(config_path)
    mutants = list(config["mutants"])
    if only:
        mutants = [item for item in mutants if item.get("id") == only]
        if not mutants:
            raise ValueError(f"unknown mutant id: {only}")
    temp_dir = Path(tempfile.mkdtemp(prefix="polyopus-mutation-"))
    temp_src = temp_dir / "src"
    try:
        shutil.copytree(ROOT / "src" / "polyopus", temp_src / "polyopus")
        results = [run_mutant(mutant, temp_src) for mutant in mutants]
    finally:
        if not keep_temp:
            shutil.rmtree(temp_dir, ignore_errors=True)
    killed = sum(1 for item in results if item["status"] == "killed")
    survived = [item["id"] for item in results if item["status"] == "survived"]
    invalid = [
        item for item in results if item["status"] in ("invalid", "error")
    ]
    total = len(results)
    score = killed / total if total else 0.0
    min_score = float(config.get("min_score", 1.0))
    ok = total > 0 and not survived and not invalid and score >= min_score
    return {
        "version": 1,
        "ok": ok,
        "total": total,
        "killed": killed,
        "score": score,
        "minScore": min_score,
        "survived": survived,
        "invalid": invalid,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LV3-03 mutation gate")
    parser.add_argument("--config", default=str(CONFIG))
    parser.add_argument("--only", default=None)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args(argv)
    config_path = Path(args.config)
    if args.list:
        config = load_targets(config_path)
        for item in config["mutants"]:
            print(f"{item['id']}\t{item.get('area', '')}\t{item['file']}")
        return 0
    report = run_gate(
        config_path=config_path, only=args.only, keep_temp=args.keep_temp,
    )
    for item in report["results"]:
        status = item["status"]
        detail = f" — {item['detail']}" if item.get("detail") else ""
        print(f"{status:8} {item['id']}{detail}")
    print(
        f"mutation score: {report['killed']}/{report['total']} "
        f"({report['score']:.0%}, min {report['minScore']:.0%})"
    )
    if args.json_out:
        output = Path(args.json_out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print("MUTATION GATE: " + ("PASS" if report["ok"] else "FAIL"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

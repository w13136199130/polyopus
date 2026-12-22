"""LV3-03 security gate (SAST / secret / dependency-scan policy).

This is the always-available, stdlib-only gate. CI additionally runs live
Semgrep, Bandit, pip-audit, pnpm audit, Trivy and gitleaks; those tools are
network-installed in CI and are not required on a developer machine.

Checks:
  1. Existing internal security report: high-risk patterns == 0 and the
     security test suite meets the minimum count.
  2. Extra SAST patterns: disabled TLS verification, unsafe yaml/pickle loads.
  3. Required security tooling/policy files and CI wiring exist.
  4. Lockfiles exist and coverage allowlists have not grown (LV3-03).

Usage:
    uv run python tools/security_gate.py
    uv run python tools/security_gate.py --json
    uv run python tools/security_gate.py --live
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "polyopus"

EXTRA_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bverify\s*=\s*False\b"), "tls_verify_disabled"),
    (re.compile(r"_create_unverified_context\s*\("), "unverified_ssl_context"),
    (re.compile(r"\bpickle\.loads?\s*\("), "unsafe_pickle"),
    (re.compile(r"\byaml\.load\s*\("), "unsafe_yaml_load"),
)

REQUIRED_FILES = (
    ".semgrep.yml",
    ".gitleaks.toml",
    ".github/dependabot.yml",
    ".github/workflows/ci.yml",
    "uv.lock",
    "web/pnpm-lock.yaml",
    "contracts/mutation_targets.json",
    "contracts/changed_coverage_allowlist.json",
    "tools/mutation_gate.py",
    "tools/changed_line_coverage.py",
    "tools/runtime_contract_gate.py",
    "scripts/smoke_startup.py",
)

# Each live tool is optional locally but enforced in CI. Commands are argv
# lists (no shell) so the gate itself follows the same rules it enforces.
LIVE_COMMANDS: tuple[tuple[str, list[str]], ...] = (
    (
        "semgrep",
        ["semgrep", "scan", "--config", ".semgrep.yml", "--metrics=off",
         "--error", "src"],
    ),
    (
        "bandit",
        ["bandit", "-r", "src", "-c", "pyproject.toml", "-lll", "-iii", "-q"],
    ),
    (
        "gitleaks",
        ["gitleaks", "detect", "--source", ".", "--config", ".gitleaks.toml",
         "--redact", "--exit-code", "1"],
    ),
)


def _load_security_report() -> Any:
    path = ROOT / "tools" / "security_report.py"
    spec = importlib.util.spec_from_file_location("polyopus_security_report", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def scan_extra_text(text: str) -> list[str]:
    """Return extra SAST rule ids matching one source blob."""
    found: list[str] = []
    for pattern, label in EXTRA_PATTERNS:
        if pattern.search(text):
            found.append(label)
    return found


def scan_extra_source() -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        for kind in scan_extra_text(text):
            findings.append({"risk": "high", "kind": kind, "file": rel})
    return findings


def policy_checks() -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    missing = [rel for rel in REQUIRED_FILES if not (ROOT / rel).is_file()]
    record("required security/CI files present", not missing,
           ", ".join(missing))

    workflow = ""
    ci_path = ROOT / ".github" / "workflows" / "ci.yml"
    if ci_path.is_file():
        workflow = ci_path.read_text(encoding="utf-8")
    lower = workflow.lower()
    required_tokens = (
        "semgrep", "bandit", "pip-audit", "pnpm --dir web audit",
        "trivy", "gitleaks", "ubuntu-latest", "windows-latest",
    )
    absent = [token for token in required_tokens if token not in lower]
    record("CI wires SAST/dependency/secret scanners and OS matrix",
           not absent, ", ".join(absent))

    allowlist_path = ROOT / "contracts" / "coverage_allowlist.json"
    allowlist_doc: dict[str, Any] = {}
    if allowlist_path.is_file():
        allowlist_doc = json.loads(allowlist_path.read_text(encoding="utf-8"))
    record(
        "requirements coverage allowlist is empty (no expansion)",
        not allowlist_doc.get("endpoints")
        and not allowlist_doc.get("requirements"),
        f"endpoints={len(allowlist_doc.get('endpoints', []))} "
        f"requirements={len(allowlist_doc.get('requirements', []))}",
    )

    changed_allowlist = ROOT / "contracts" / "changed_coverage_allowlist.json"
    changed_doc: dict[str, Any] = {}
    if changed_allowlist.is_file():
        changed_doc = json.loads(changed_allowlist.read_text(encoding="utf-8"))
    record(
        "changed-line coverage allowlist is empty (no expansion)",
        not changed_doc.get("files"),
        f"files={len(changed_doc.get('files', {}))}",
    )

    mutation_path = ROOT / "contracts" / "mutation_targets.json"
    mutation_doc: dict[str, Any] = {}
    if mutation_path.is_file():
        mutation_doc = json.loads(mutation_path.read_text(encoding="utf-8"))
    mutants = mutation_doc.get("mutants") or []
    valid_mutants = bool(mutants) and all(
        isinstance(item, dict)
        and item.get("old") and item.get("new")
        and (ROOT / str(item.get("file", ""))).is_file()
        and all((ROOT / str(test.split("::")[0])).is_file()
                for test in item.get("tests") or [])
        for item in mutants
    )
    record("mutation targets are valid", valid_mutants,
           f"mutants={len(mutants)}")

    gitleaks = ""
    if (ROOT / ".gitleaks.toml").is_file():
        gitleaks = (ROOT / ".gitleaks.toml").read_text(encoding="utf-8")
    record("gitleaks config extends default ruleset",
           "[extend]" in gitleaks and "useDefault = true" in gitleaks)

    return checks


def build_report(*, live: bool = False, require_live: bool = False) -> dict[str, Any]:
    security_report = _load_security_report()
    base = security_report.build_report()
    extra = scan_extra_source()
    high = [item for item in base["findings"] if item["risk"] == "high"]
    live_results: list[dict[str, Any]] = []
    live_ok = True
    if live:
        for name, command in LIVE_COMMANDS:
            executable = shutil.which(command[0])
            if executable is None:
                live_results.append({"tool": name, "status": "missing"})
                if require_live:
                    live_ok = False
                continue
            result = subprocess.run(
                [executable, *command[1:]], cwd=ROOT, check=False,
                capture_output=True, text=True,
            )
            live_results.append({
                "tool": name,
                "status": "pass" if result.returncode == 0 else "fail",
                "returncode": result.returncode,
            })
            if result.returncode != 0:
                live_ok = False
    checks = policy_checks()
    checks_ok = all(item["ok"] for item in checks)
    ok = (
        base["highRisk"] == 0
        and not high
        and not extra
        and base["securityTests"] >= base["minTests"]
        and checks_ok
        and live_ok
    )
    return {
        "version": 1,
        "ok": ok,
        "securityTests": base["securityTests"],
        "minTests": base["minTests"],
        "highRisk": len(high) + len(extra),
        "baseFindings": high,
        "extraFindings": extra,
        "checks": checks,
        "live": live_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LV3-03 security gate")
    parser.add_argument("--json", action="store_true", help="emit JSON report")
    parser.add_argument("--live", action="store_true",
                        help="also execute installed live scanners")
    parser.add_argument("--require-live", action="store_true",
                        help="fail if a live scanner is not installed")
    args = parser.parse_args(argv)
    report = build_report(live=args.live, require_live=args.require_live)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"security tests: {report['securityTests']} "
              f"(min {report['minTests']})")
        print(f"high risk findings: {report['highRisk']}")
        for finding in report["baseFindings"] + report["extraFindings"]:
            print(f"  {finding['risk']} {finding['kind']} {finding['file']}")
        for check in report["checks"]:
            mark = "ok" if check["ok"] else "FAIL"
            detail = f" ({check['detail']})" if check["detail"] else ""
            print(f"{mark:4} {check['name']}{detail}")
        for item in report["live"]:
            print(f"live {item['tool']}: {item['status']}")
        print("SECURITY GATE: " + ("PASS" if report["ok"] else "FAIL"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

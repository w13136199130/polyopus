"""LV3-03: unit tests for security, changed-coverage, mutation and runtime gates."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools import changed_line_coverage as coverage_gate
from tools import mutation_gate, runtime_contract_gate, security_gate

ROOT = Path(__file__).resolve().parents[2]


def _load_security_report_module() -> Any:
    path = ROOT / "tools" / "security_report.py"
    spec = importlib.util.spec_from_file_location("polyopus_security_report_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_security_gate_passes_internal_and_policy_checks() -> None:
    report = security_gate.build_report()
    assert report["ok"], json.dumps(report, ensure_ascii=False, indent=2)
    assert report["highRisk"] == 0
    assert report["securityTests"] >= report["minTests"]
    assert all(check["ok"] for check in report["checks"])
    assert security_gate.main([]) == 0


def test_security_gate_detects_extra_patterns() -> None:
    assert security_gate.scan_extra_text("httpx.get(url, verify=False)") == [
        "tls_verify_disabled",
    ]
    assert "unsafe_pickle" in security_gate.scan_extra_text("pickle.loads(blob)")
    assert security_gate.scan_extra_text("httpx.get(url, verify=True)") == []
    assert _load_security_report_module().SECRET_PATTERNS  # module remains wired


def test_changed_line_parser_and_coverage_threshold() -> None:
    diff = """diff --git a/src/polyopus/a.py b/src/polyopus/a.py
--- a/src/polyopus/a.py
+++ b/src/polyopus/a.py
@@ -1,2 +1,3 @@
 one
+two
+three
@@ -10,0 +11,2 @@
+eleven
+twelve
diff --git a/tests/new.py b/tests/new.py
new file mode 100644
--- /dev/null
+++ b/tests/new.py
@@ -0,0 +1,2 @@
+x
+y
"""
    parsed = coverage_gate.parse_unified_diff(diff)
    assert parsed["src/polyopus/a.py"] == {2, 3, 11, 12}
    assert "tests/new.py" in parsed
    filtered = coverage_gate.filter_source_files(parsed)
    assert filtered == {"src/polyopus/a.py": {2, 3, 11, 12}}

    coverage = {
        "files": {
            "src/polyopus/a.py": {
                "executed_lines": [1, 2, 11],
                "missing_lines": [3, 12, 13],
            },
        },
    }
    report = coverage_gate.compute_coverage(
        {"src/polyopus/a.py": {2, 3, 11, 12, 13, 999}},
        coverage,
    )
    assert report["total"] == 5  # changed lines 2,3,11,12,13 are executable
    assert report["covered"] == 2
    assert report["percent"] == pytest.approx(40.0)
    assert report["files"][0]["uncovered"] == [3, 12, 13]

    # Files absent from coverage count as uncovered instead of silently passing.
    missing_report = coverage_gate.compute_coverage(
        {"src/polyopus/b.py": {1, 2}}, {"files": {}},
    )
    assert missing_report["covered"] == 0
    assert missing_report["percent"] == 0.0


def test_changed_coverage_refuses_allowlist_growth(tmp_path: Path) -> None:
    allowlist = tmp_path / "allow.json"
    allowlist.write_text(
        json.dumps({"files": {"src/polyopus/a.py": [1, 2]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="allowlist is not empty"):
        coverage_gate.check_allowlist(allowlist)
    allowlist.write_text(json.dumps({"files": {}}), encoding="utf-8")
    coverage_gate.check_allowlist(allowlist)


def test_mutation_targets_are_valid_and_unique() -> None:
    config = mutation_gate.load_targets()
    assert config["min_score"] >= 0.8
    ids = [item["id"] for item in config["mutants"]]
    assert len(ids) == len(set(ids))
    areas = {item.get("area") for item in config["mutants"]}
    assert {"security", "concurrency", "accounting"} <= areas
    for item in config["mutants"]:
        source = (ROOT / item["file"]).read_text(encoding="utf-8")
        assert source.count(item["old"]) == 1, item["id"]
        assert item["old"] != item["new"]
        for test in item["tests"]:
            assert (ROOT / test.split("::", 1)[0]).is_file(), test


def test_runtime_contract_schema_validator_and_live_gate() -> None:
    doc = {
        "components": {
            "schemas": {
                "Item": {
                    "type": "object",
                    "required": ["id"],
                    "properties": {"id": {"type": "string"}},
                },
            },
        },
    }
    runtime_contract_gate.validate_schema(
        {"id": "x"}, {"$ref": "#/components/schemas/Item"}, doc,
    )
    with pytest.raises(runtime_contract_gate.ContractMismatch):
        runtime_contract_gate.validate_schema(
            {"id": 1}, {"$ref": "#/components/schemas/Item"}, doc,
        )
    with pytest.raises(runtime_contract_gate.ContractMismatch):
        runtime_contract_gate.validate_schema(
            {"id": "x", "extra": True},
            {"allOf": [{"$ref": "#/components/schemas/Item"}],
             "additionalProperties": False},
            doc,
        )
    # Real in-process app boot + OpenAPI snapshot + response validation.
    assert runtime_contract_gate.main([]) == 0


def test_ci_workflow_and_security_configs_are_valid() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    jobs = workflow["jobs"]
    assert {"linux-full", "security", "cross-platform", "quality"} <= set(jobs)
    matrix = jobs["cross-platform"]["strategy"]["matrix"]["include"]
    assert {entry["os"] for entry in matrix} == {
        "ubuntu-latest", "windows-latest",
    }
    security_text = json.dumps(jobs["security"]).lower()
    for token in (
        "semgrep", "bandit", "pip-audit", "pnpm --dir web audit",
        "trivy", "gitleaks", "sbom",
    ):
        assert token in security_text, token
    quality_text = json.dumps(jobs["quality"]).lower()
    assert "mutation_gate" in quality_text
    assert "changed_line_coverage" in quality_text
    assert "runtime_contract_gate" in quality_text

    dependabot = yaml.safe_load(
        (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    )
    ecosystems = {
        item["package-ecosystem"]
        for item in dependabot["updates"]
    }
    assert {"uv", "npm", "github-actions"} <= ecosystems

    gitleaks = tomllib.loads(
        (ROOT / ".gitleaks.toml").read_text(encoding="utf-8")
    )
    assert gitleaks["extend"]["useDefault"] is True
    assert gitleaks["allowlist"]["paths"]

    semgrep = yaml.safe_load(
        (ROOT / ".semgrep.yml").read_text(encoding="utf-8")
    )
    assert semgrep["rules"]
    assert all(rule["severity"] == "ERROR" for rule in semgrep["rules"])


def test_real_startup_smoke_script() -> None:
    from scripts import smoke_startup

    report = smoke_startup.run_smoke(timeout=60.0)
    assert report["ok"] is True
    assert "embedded-worker-turn" in report["checks"]
    assert "frontend-index" in report["checks"]



def test_changed_coverage_cli_on_temp_git_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    nl = chr(10)

    def git(*args: str) -> None:
        result = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    git("init", "-q")
    git("config", "user.email", "ci@example.test")
    git("config", "user.name", "CI Test")
    source = repo / "src" / "polyopus" / "calc.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        nl.join(["def add(a, b):", "    return a + b"]) + nl,
        encoding="utf-8",
    )
    git("add", ".")
    git("commit", "-q", "-m", "base")
    source.write_text(
        nl.join([
            "def add(a, b):", "    return a + b", "", "",
            "def double(a):", "    return a * 2",
        ]) + nl,
        encoding="utf-8",
    )
    coverage = repo / "coverage.json"
    coverage.write_text(json.dumps({
        "files": {
            "src/polyopus/calc.py": {
                "executed_lines": [1, 2, 5, 6],
                "missing_lines": [],
            },
        },
    }), encoding="utf-8")
    monkeypatch.setattr(coverage_gate, "ROOT", repo)
    assert coverage_gate.main([
        "--base", "HEAD", "--coverage-json", str(coverage),
        "--threshold", "80",
    ]) == 0
    coverage.write_text(json.dumps({
        "files": {
            "src/polyopus/calc.py": {
                "executed_lines": [1, 2],
                "missing_lines": [5, 6],
            },
        },
    }), encoding="utf-8")
    assert coverage_gate.main([
        "--base", "HEAD", "--coverage-json", str(coverage),
        "--threshold", "80",
    ]) == 1

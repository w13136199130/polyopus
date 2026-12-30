"""P1-09: score saved flood-impact extractions against a golden set.

Usage:
    python tools/eval_report_extraction.py \
      --golden path/to/golden.jsonl --results-dir path/to/results \
      [--report report.json] [--min-field-f1 0.95] \
      [--min-evidence-support 0.99] [--min-page-accuracy 0.95] \
      [--min-category-f1 0.90] [--min-object-f1 0.90] [--min-cases 30]

The golden set format is documented in domains/reports/eval.py; each case id
maps to ``<results-dir>/<id>.json`` (an extractor result).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from polyopus.domains.reports import eval as report_eval  # noqa: E402


def _arg(parser: argparse.ArgumentParser, name: str, value: object) -> None:
    parser.add_argument(name, type=float, default=value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", required=True, type=Path)
    parser.add_argument("--results-dir", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--min-cases", type=int, default=1)
    _arg(parser, "--min-field-f1", None)
    _arg(parser, "--min-evidence-support", None)
    _arg(parser, "--min-page-accuracy", None)
    _arg(parser, "--min-category-f1", None)
    _arg(parser, "--min-object-f1", None)
    args = parser.parse_args(argv)
    cases = report_eval.load_golden(args.golden)
    results = report_eval.load_results(args.results_dir, cases)
    metrics = report_eval.evaluate(cases, results)
    checks: dict[str, dict[str, object]] = {
        "minCases": {
            "threshold": args.min_cases,
            "actual": metrics["caseCount"],
            "ok": metrics["caseCount"] >= args.min_cases,
        },
    }
    for name, metric, threshold in (
        ("fieldF1", "fieldF1", args.min_field_f1),
        ("evidenceSupportRate", "evidenceSupportRate", args.min_evidence_support),
        ("pageLocalizationAccuracy", "pageLocalizationAccuracy", args.min_page_accuracy),
        ("categoryMacroF1", "categoryMacroF1", args.min_category_f1),
        ("objectF1", "objectF1", args.min_object_f1),
    ):
        if threshold is None:
            continue
        actual = metrics.get(metric)
        checks[name] = {
            "threshold": threshold,
            "actual": actual,
            "ok": actual is not None and float(actual) >= threshold,
        }
    metrics["checks"] = checks
    metrics["gatePassed"] = all(bool(item["ok"]) for item in checks.values())
    output = json.dumps(metrics, ensure_ascii=False, indent=2)
    print(output)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output + "\n", encoding="utf-8")
    return 0 if metrics["gatePassed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

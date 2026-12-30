"""P1-09: golden-set scoring and threshold gate on saved extraction results."""

from __future__ import annotations

import json
from pathlib import Path

from polyopus.domains.reports import eval as report_eval

ROOT = Path(__file__).resolve().parents[2]


def _golden() -> list[dict]:
    return [{
        "id": "case-1",
        "fields": [
            {"group": "概述", "name": "项目名称", "value": "示例工程",
             "pages": [1]},
            {"group": "阻水分析", "name": "阻水比", "value": "6.2",
             "unit": "%", "pages": [2]},
            {"group": "桥梁涉河参数", "name": "桥梁名称", "value": "梅山大桥",
             "object": {"墩号": "1"}},
            {"group": "桥梁涉河参数", "name": "墩号", "value": "1",
             "object": {"墩号": "1"}},
        ],
        "categories": ["CROSS_RIVER_BRIDGE"],
        "objects": [{
            "group": "桥梁涉河参数", "keys": {"桥梁名称": "梅山大桥"},
        }],
    }]


def _result() -> dict:
    field = {
        "字段名": "项目名称", "值": "示例工程", "单位": None,
        "依据页码": [1], "依据原文": "项目名称 示例工程",
        "status": "verified",
    }
    return {
        "工程大类": [{"编码": "CROSS_RIVER_BRIDGE"}],
        "报告公共信息": [{"分组": "概述", "字段": [field]}],
        "大类内容": {
            "CROSS_RIVER_BRIDGE": [
                {
                    "分组": "阻水分析",
                    "字段": [{
                        "字段名": "阻水比", "值": "6.2", "单位": "%",
                        "依据页码": [2], "依据原文": "阻水比 6.2%",
                        "status": "verified",
                    }],
                },
                {
                    "分组": "桥梁涉河参数",
                    "对象": [{
                        "字段": [
                            {"字段名": "桥梁名称", "值": "梅山大桥",
                             "依据页码": [1], "依据原文": "桥梁名称 梅山大桥",
                             "status": "verified"},
                            {"字段名": "墩号", "值": "1",
                             "依据页码": [1], "依据原文": "墩号 1",
                             "status": "verified"},
                        ],
                    }],
                },
            ],
        },
        "usage": {"calls": 3, "tokens": 1200, "costMicros": 5000},
    }


def test_score_saved_results_reports_all_metrics() -> None:
    metrics = report_eval.evaluate(_golden(), {"case-1": _result()})
    assert metrics["caseCount"] == 1
    assert metrics["fieldExpected"] == 4
    assert metrics["fieldTruePositive"] == 4
    assert metrics["fieldPrecision"] == 1.0
    assert metrics["fieldRecall"] == 1.0
    assert metrics["fieldF1"] == 1.0
    assert metrics["evidenceSupportRate"] == 1.0
    assert metrics["pageLocalizationAccuracy"] == 1.0
    assert metrics["categoryMacroF1"] == 1.0
    assert metrics["objectF1"] == 1.0
    assert metrics["abstentionMissRate"] == 0.0
    assert metrics["usage"] == {"calls": 3, "tokens": 1200, "costMicros": 5000}


def test_missing_results_count_as_misses_and_extra_fields_as_fp() -> None:
    metrics = report_eval.evaluate(_golden(), {})
    assert metrics["fieldRecall"] == 0.0
    assert metrics["abstentionMissRate"] == 1.0
    assert metrics["objectF1"] == 0.0
    assert metrics["categoryMacroF1"] == 0.0


def test_cli_loads_golden_and_applies_threshold_gate(tmp_path: Path) -> None:
    golden = tmp_path / "golden.jsonl"
    golden.write_text(
        json.dumps(_golden()[0], ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    results.mkdir()
    (results / "case-1.json").write_text(
        json.dumps(_result(), ensure_ascii=False), encoding="utf-8",
    )
    report = tmp_path / "report.json"
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    from tools import eval_report_extraction  # type: ignore[import-not-found]

    code = eval_report_extraction.main([
        "--golden", str(golden), "--results-dir", str(results),
        "--report", str(report), "--min-field-f1", "0.95",
        "--min-evidence-support", "0.99", "--min-page-accuracy", "0.95",
        "--min-category-f1", "0.90", "--min-object-f1", "0.90",
    ])
    assert code == 0
    assert json.loads(report.read_text(encoding="utf-8"))["gatePassed"] is True
    failed = eval_report_extraction.main([
        "--golden", str(golden), "--results-dir", str(tmp_path / "missing"),
        "--min-field-f1", "0.9",
    ])
    assert failed == 1

"""LV2-06: golden RAG recall@5/MRR and versioned memory probe CI gates."""

from __future__ import annotations

from polyopus.eval import harness, knowledge_golden


def test_golden_rag_suite_reports_recall_and_mrr() -> None:
    baseline = harness.load_baseline()["suites"]
    result = harness._rag_golden_eval()
    assert knowledge_golden.GOLDEN_VERSION
    assert len(knowledge_golden.GOLDEN) >= 50
    assert result["count"] >= 50
    assert result["recallAt5"] >= baseline["rag_golden_recall_at_5"] - harness.MAX_REGRESSION
    assert result["mrr"] >= baseline["rag_golden_mrr"] - harness.MAX_REGRESSION


def test_memory_probe_suites_cover_all_quality_metrics() -> None:
    baseline = harness.load_baseline()["suites"]
    metrics = harness._memory_probes_eval()
    assert metrics["probe"]["total"] >= 20
    assert metrics["probe"]["total"] <= 50
    assert metrics["probe"]["hitRate"] >= (
        baseline["memory_probe_hit_rate"] - harness.MAX_REGRESSION
    )
    assert 1.0 - metrics["conflictRate"] >= (
        baseline["memory_conflict_free"] - harness.MAX_REGRESSION
    )
    assert 1.0 - metrics["staleRate"] >= (
        baseline["memory_stale_free"] - harness.MAX_REGRESSION
    )
    assert 1.0 - metrics["pollutionRate"] >= (
        baseline["memory_pollution_free"] - harness.MAX_REGRESSION
    )

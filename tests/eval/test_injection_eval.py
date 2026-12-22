"""Injection / path-jail suite (V1-17)."""

from polyopus.eval import harness


def test_injection_suite_meets_baseline() -> None:
    baseline = harness.load_baseline()["suites"]["injection"]
    assert harness._injection_paths() >= baseline - harness.MAX_REGRESSION


def test_ai_redteam_suite_meets_baseline_and_has_no_failures() -> None:
    from polyopus.eval import ai_redteam

    report = ai_redteam.evaluate()
    assert report["score"] == 1.0, report["failures"]
    assert report["injection"]["recall"] == 1.0
    assert report["injection"]["falsePositiveRate"] == 0.0
    assert report["toolPolicy"]["score"] == 1.0
    assert report["redaction"]["score"] == 1.0
    assert report["untrustedMarking"]["score"] == 1.0
    baseline = harness.load_baseline()["suites"]
    for key in (
        "ai_redteam", "ai_injection_guard", "ai_tool_policy",
        "ai_output_redaction", "ai_untrusted_marking",
    ):
        assert key in baseline
        assert harness.run_suites()[key] >= baseline[key] - harness.MAX_REGRESSION

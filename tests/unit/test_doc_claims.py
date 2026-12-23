"""O-11: doc checkbox claims must match implementation evidence."""

from __future__ import annotations

from pathlib import Path

from tools import check_doc_claims


def _tree(tmp_path: Path, row: str) -> Path:
    doc = tmp_path / "docs" / "44-深度审计清单.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "| ID | 缺口 | 证据 | 现状 | 优先级 | 落点 |",
        "|---|---|---|---|---|---|",
    ]
    for claim_id in check_doc_claims.CLAIMS:
        if claim_id == "N-03":
            lines.append(row)
        else:
            lines.append(f"| {claim_id} | 未落 | x | x | P2 | 待实现 |")
    doc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path


def test_closed_claim_without_code_is_rejected(tmp_path: Path) -> None:
    root = _tree(
        tmp_path, "| N-03 | ✅ 已落：附件 2048 预缩 | x | x | P1 | 已闭环 |",
    )
    errors = check_doc_claims.check_claims(root)
    assert any(
        "N-03" in error and "code evidence is missing" in error for error in errors
    )


def test_unclosed_claim_without_code_is_accepted(tmp_path: Path) -> None:
    root = _tree(tmp_path, "| N-03 | ⏳ 未落：附件缩放 | x | x | P1 | 待实现 |")
    errors = check_doc_claims.check_claims(root)
    assert not any("N-03" in error for error in errors)


def test_repository_doc_claims_match_code() -> None:
    assert check_doc_claims.check_claims() == []


def test_retry_after_alignment_flags_stale_claims(tmp_path: Path) -> None:
    doc = tmp_path / "docs" / "29-API与错误码总表.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(
        "| `RATE_LIMITED` | 429 | 限流，Retry-After | 倒计时 |\n"
        "| `QUEUE_FULL` | 429 | 队列已满 | 稍后 |\n"
        "| `LOGIN_LOCKED` | 423 | 账号锁定 |\n"
        "3. 处理中：409 `CONFLICT` + `Retry-After: 1`。\n"
        "4. 服务端表 `idempotency_keys(key, user_id, route, request_hash, response_json, expires_at)`。\n",
        encoding="utf-8",
    )
    errors = check_doc_claims.check_retry_after_alignment(tmp_path)
    assert any("generic 409 CONFLICT" in error for error in errors)
    assert any("idempotency_keys" in error for error in errors)
    assert any("RATE_LIMITED" not in error for error in errors)
    assert any("QUEUE_FULL" in error for error in errors)
    assert any("LOGIN_LOCKED" in error for error in errors)


def test_optimization_ledger_flags_missing_completion_log(tmp_path: Path) -> None:
    doc = tmp_path / "docs" / "59-全项目优化清单-v3-对照Octop.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(
        "### [x] O-01 first\n"
        "### [ ] O-02 second\n"
        "### [x] O-03 third\n"
        "- 2026-12-23：完成 `O-01`。\n"
        "- 2026-12-23：完成 `O-02`。\n",
        encoding="utf-8",
    )
    errors = check_doc_claims.check_optimization_ledger(tmp_path)
    assert any("missing completion log" in error and "O-03" in error for error in errors)
    assert any("O-02" in error and "unchecked" in error for error in errors)

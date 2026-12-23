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

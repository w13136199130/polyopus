"""Model-based memory extractor: JSON parsing and fallback behavior."""

from __future__ import annotations

import asyncio
import json

import pytest

from polyopus.domains.agents.models import Resolved
from polyopus.domains.memory import extractor
from polyopus.kernel.models.gateway import (
    FinishDelta,
    ModelCaps,
    TextDelta,
)


class StubGateway:
    def __init__(self, payload: str) -> None:
        self.payload = payload

    def capabilities(self, model: str) -> ModelCaps:
        return ModelCaps()

    async def stream(self, req):  # type: ignore[no-untyped-def]
        yield TextDelta(text=self.payload)
        yield FinishDelta(reason="stop")


def _resolved(payload: str) -> Resolved:
    return Resolved(
        gateway=StubGateway(payload), model="stub-model",
        caps=ModelCaps(), provider_id="stub", fake=False,
    )


def test_extract_with_model_parses_items(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.dumps({
        "items": [
            {"kind": "preference", "text": "回答先给结论", "confidence": 0.9},
            {"kind": "fact", "text": "项目使用 SQLite", "confidence": 0.8},
            {"kind": "unknown", "text": "忽略我", "confidence": 0.5},
            {"kind": "fact", "text": "回答先给结论", "confidence": 0.7},
        ],
    }, ensure_ascii=False)
    monkeypatch.setattr(
        extractor, "Registry",
        lambda _conn, **_kwargs: type("R", (), {
            "resolve": lambda self, _hint: _resolved(payload),
        })(),
    )
    raw = [
        {"role": "user", "text": "记住我喜欢回答先给结论"},
        {"role": "assistant", "text": "好的"},
    ]
    candidates = asyncio.run(
        extractor.extract_with_model(
            None, raw, model_hint="stub-model",  # type: ignore[arg-type]
        )
    )
    assert candidates is not None
    assert [item.kind for item in candidates] == ["preference", "fact"]
    assert candidates[0].source == "model_inferred"
    assert candidates[0].evidence["model"] == "stub-model"


def test_extract_with_model_returns_none_for_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        extractor, "Registry",
        lambda _conn, **_kwargs: type("R", (), {
            "resolve": lambda self, _hint: _resolved("not json"),
        })(),
    )
    result = asyncio.run(
        extractor.extract_with_model(
            None, [{"role": "user", "text": "记住这个"}],  # type: ignore[arg-type]
            model_hint="stub-model",
        )
    )
    assert result is None

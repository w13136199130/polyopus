"""FE-2: tool UI renderer descriptor validation (fail-closed)."""

from __future__ import annotations

import json

from polyopus.domains.tools.ui import (
    MAX_TOOL_UI_PROPS_BYTES,
    apply_ui_contract,
    normalize_tool_ui,
)


def test_normalize_accepts_canonical_and_legacy_version() -> None:
    ui = normalize_tool_ui({
        "api_version": 1,
        "renderer": "weather.card",
        "version": 3,
        "props": {"city": "北京", "temp": 22},
    })
    assert ui == {
        "api_version": 1,
        "renderer": "weather.card",
        "version": 3,
        "props": {"city": "北京", "temp": 22},
    }
    legacy = normalize_tool_ui({
        "renderer": "weather.card",
        "version": 1,
        "props": {"city": "上海"},
    })
    assert legacy == {
        "api_version": 1,
        "renderer": "weather.card",
        "props": {"city": "上海"},
    }


def test_normalize_rejects_bad_renderer_versions_shapes_and_sizes() -> None:
    assert normalize_tool_ui("weather.card") is None
    assert normalize_tool_ui({"renderer": "weather.card"}) is None
    assert normalize_tool_ui({
        "api_version": 2, "renderer": "weather.card", "props": {},
    }) is None
    assert normalize_tool_ui({
        "api_version": True, "renderer": "weather.card", "props": {},
    }) is None
    assert normalize_tool_ui({
        "api_version": 1, "renderer": "", "props": {},
    }) is None
    assert normalize_tool_ui({
        "api_version": 1, "renderer": "bad renderer!", "props": {},
    }) is None
    assert normalize_tool_ui({
        "api_version": 1, "renderer": "weather.card", "props": [],
    }) is None
    assert normalize_tool_ui({
        "api_version": 1, "renderer": "weather.card",
        "props": {"x": float("nan")},
    }) is None
    oversized = {"blob": "x" * (MAX_TOOL_UI_PROPS_BYTES + 1)}
    assert normalize_tool_ui({
        "api_version": 1, "renderer": "weather.card", "props": oversized,
    }) is None


def test_apply_ui_contract_drops_invalid_descriptor_and_keeps_other_fields() -> None:
    original = {
        "text": "22°C", "ui": {"api_version": 1, "renderer": "weather.card",
                               "props": {"temp": 22}},
    }
    sanitized = apply_ui_contract(original)
    assert sanitized["text"] == "22°C"
    assert sanitized["ui"]["api_version"] == 1
    assert "ui" in original  # caller's dict is not mutated

    invalid = apply_ui_contract({
        "text": "ok", "ui": {"api_version": 99, "renderer": "x", "props": {}},
    })
    assert invalid == {"text": "ok"}
    plain = {"answer": 42}
    assert apply_ui_contract(plain) is plain
    # Ensure JSON round-trip stays valid after normalisation.
    assert json.loads(json.dumps(sanitized))["ui"]["renderer"] == "weather.card"

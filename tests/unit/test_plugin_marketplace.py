"""Built-in marketplace catalog and local (offline) plugin tool handlers."""

from __future__ import annotations

from polyopus.domains.plugins import catalog
from polyopus.domains.plugins import marketplace_mcp as mcp


def test_catalog_and_handlers_cover_every_plugin_tool() -> None:
    assert {entry["id"] for entry in catalog.MARKET_PLUGINS} == set(mcp.HANDLERS)
    for entry in catalog.MARKET_PLUGINS:
        expected = {tool["name"] for tool in entry["tools"]}
        assert set(mcp.HANDLERS[entry["id"]]) == expected
        for tool in entry["tools"]:
            assert tool["inputSchema"]["type"] == "object"
            assert entry["category"] in catalog.MARKET_CATEGORIES
            assert entry["id"] and entry["name"] and entry["version"]


def test_local_marketplace_handlers_work_without_network() -> None:
    assert "2000" in mcp.unit_convert({"value": 2, "from": "km", "to": "m"})
    assert "32" in mcp.unit_convert({"value": 0, "from": "C", "to": "F"})
    assert "50" in mcp.unit_convert({"value": 1, "from": "斤", "to": "g"})
    colors = mcp.color_convert({"color": "#2563eb"})
    assert "rgb(37, 99, 235)" in colors
    assert "hsl(" in colors
    assert "今天推荐" in mcp.what_to_eat({"meal": "lunch"})
    assert "筛选后没有可推荐的菜品" in mcp.what_to_eat({
        "meal": "lunch", "avoid": "饭,面,锅,沙拉,鸡",
    })
    assert "每日英语" in mcp.daily_english({"date": "2026-01-02"})
    assert "运势签" in mcp.fortune({"name": "tester"})
    assert "掷出" in mcp.mini_games({"game": "dice", "faces": 6})
    assert "系统" in mcp.server_status({})

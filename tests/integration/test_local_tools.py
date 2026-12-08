"""Local workspace tools ported from Octop: list/edit/glob/grep/time."""

from __future__ import annotations

from pathlib import Path

import pytest

from polyopus.kernel.tools.fs_edit import fs_edit
from polyopus.kernel.tools.fs_glob import fs_glob
from polyopus.kernel.tools.fs_grep import fs_grep
from polyopus.kernel.tools.fs_list import fs_list
from polyopus.kernel.tools.fs_read import ToolError
from polyopus.kernel.tools.time_now import time_now


def _workspace(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "report.md").write_text(
        "# Report\n\nhello world\n", encoding="utf-8",
    )
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "todo.txt").write_text(
        "buy milk\nhello notes\n", encoding="utf-8",
    )
    (tmp_path / ".hidden").write_text("secret", encoding="utf-8")
    return tmp_path


def test_fs_list_returns_visible_entries(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    result = fs_list(root)
    names = {item["name"] for item in result.output["items"]}
    assert {"outputs", "notes"} <= names
    assert ".hidden" not in names
    assert result.output["path"] == "."


def test_fs_list_rejects_traversal(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    with pytest.raises(ToolError):
        fs_list(root, "../")


def test_fs_edit_unique_and_all(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    target = root / "notes" / "todo.txt"
    result = fs_edit(root, "notes/todo.txt", "buy milk", "buy tea")
    assert result.output["replacements"] == 1
    assert target.read_text(encoding="utf-8").startswith("buy tea")

    target.write_text("x x", encoding="utf-8")
    with pytest.raises(ToolError):
        fs_edit(root, "notes/todo.txt", "x", "y")
    result = fs_edit(root, "notes/todo.txt", "x", "y", replace_all=True)
    assert result.output["replacements"] == 2
    assert target.read_text(encoding="utf-8") == "y y"


def test_fs_glob_and_grep(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    globbed = fs_glob(root, "**/*.md")
    assert any(item["path"] == "outputs/report.md" for item in globbed.output["items"])

    grep = fs_grep(root, r"hello\s+\w+")
    matches = {(item["path"], item["line"]) for item in grep.output["items"]}
    assert ("outputs/report.md", 3) in matches
    assert ("notes/todo.txt", 2) in matches

    with pytest.raises(ToolError):
        fs_glob(root, "../**")


def test_time_now_timezone() -> None:
    result = time_now("Asia/Shanghai")
    assert result.output["iso"]
    assert "Shanghai" in str(result.output["timezone"])
    with pytest.raises(ToolError):
        time_now("Not/AZone")

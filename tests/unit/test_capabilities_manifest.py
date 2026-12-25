"""P2-11 / D-02: capability manifest is the single source for planned work."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from contracts import capabilities, check


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _manifest() -> dict[str, Any]:
    return {
        "capabilities": [
            {
                "id": "ui-future",
                "title": "未来页面",
                "kind": "page",
                "status": "planned",
                "milestone": "v1.1",
                "owner": "fe",
                "route": "/future",
                "note": "尚未实现的页面。",
                "reason": "not shipped",
            },
            {
                "id": "api-future",
                "title": "未来接口",
                "kind": "api",
                "status": "planned",
                "milestone": "v1.1",
                "owner": "be",
                "reason": "not shipped",
                "api": [{"method": "GET", "path": "/future"}],
            },
        ]
    }


def _fixture(tmp_path: Path, monkeypatch: Any) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "root"
    schemas = tmp_path / "schemas"
    doc = _manifest()
    _write(root / "contracts" / "capabilities.json", doc)
    capabilities.write_outputs(doc, root)
    _write(
        schemas / "api" / "openapi.json",
        {"paths": {"/future": {"get": {}}}},
    )
    _write(schemas / "api" / "implemented.json", {"ops": []})
    monkeypatch.setattr(check, "ROOT", root)
    monkeypatch.setattr(check, "SCHEMAS", schemas)
    monkeypatch.setattr(check, "_docs", {})
    return root, schemas


def test_capabilities_check_passes_and_emits_implemented_false(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    root, _ = _fixture(tmp_path, monkeypatch)
    assert check.check_capabilities() == []
    generated = (root / "web" / "src" / "lib" / "capabilities.gen.ts").read_text(
        encoding="utf-8"
    )
    assert '"implemented": false' in generated
    planned = json.loads(
        (root / "contracts" / "planned_endpoints.json").read_text(encoding="utf-8")
    )
    assert planned["endpoints"][0] == {
        "method": "GET",
        "path": "/future",
        "milestone": "v1.1",
        "reason": "not shipped",
        "implemented": False,
    }


def test_capabilities_check_flags_stale_generated_outputs(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    root, _ = _fixture(tmp_path, monkeypatch)
    path = root / "contracts" / "planned_endpoints.json"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    errors = check.check_capabilities()
    assert any("planned_endpoints.json stale" in error for error in errors)


def test_capabilities_check_flags_planned_endpoint_already_implemented(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    root, schemas = _fixture(tmp_path, monkeypatch)
    _write(
        schemas / "api" / "implemented.json",
        {"ops": [{"method": "GET", "path": "/future"}]},
    )
    errors = check.check_capabilities()
    assert any("planned endpoint is implemented" in error for error in errors)


def test_capabilities_check_flags_endpoint_missing_from_openapi(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    _, schemas = _fixture(tmp_path, monkeypatch)
    _write(schemas / "api" / "openapi.json", {"paths": {}})
    errors = check.check_capabilities()
    assert any("endpoint not in OpenAPI" in error for error in errors)


def test_capabilities_manifest_validation_requires_page_note_and_unique_ids() -> None:
    doc = _manifest()
    doc["capabilities"][0]["note"] = ""
    doc["capabilities"][1]["id"] = "ui-future"
    errors = capabilities.validate_manifest(doc)
    assert any("page capability requires note" in error for error in errors)
    assert any("duplicate capability id" in error for error in errors)


def test_repository_manifest_covers_all_planned_endpoints_and_coming_soon_pages() -> None:
    doc = capabilities.load()
    assert capabilities.validate_manifest(doc) == []
    assert capabilities.check_outputs(doc) == []
    entries = capabilities.planned_entries(doc)
    # N-05 / G-CAP-03 moved tool/skill labels and OpenAPI import to
    # implemented; G-CHAT-04 moved turn runs and run steps.
    assert len(entries) == 46
    pages = [
        cap for cap in doc["capabilities"]
        if cap["kind"] == "page" and cap["status"] == "planned"
    ]
    assert {cap["route"] for cap in pages} == {
        "/bridge",
        "/workbench",
        "/remote",
        "/acp",
    }
    for cap in pages:
        assert cap["note"]
        assert cap["milestone"] == "v1.1"

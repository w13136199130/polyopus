"""P1-06: contract check is bidirectional for OpenAPI vs implemented routes."""

from __future__ import annotations

import json
from pathlib import Path

from contracts import check


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _fixture(
    tmp_path: Path,
    *,
    implemented: list[tuple[str, str]],
    runtime: list[tuple[str, str]],
    spec: list[tuple[str, str]] | None = None,
    planned: list[tuple[str, str]] | None = None,
) -> tuple[Path, Path]:
    def paths(ops: list[tuple[str, str]]) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for method, path in ops:
            out.setdefault(path, {})[method.lower()] = {}
        return out

    root = tmp_path / "root"
    schemas = tmp_path / "schemas"
    spec_ops = spec if spec is not None else implemented
    _write(schemas / "api" / "openapi.json", {"paths": paths(spec_ops)})
    _write(
        schemas / "api" / "implemented.json",
        {"count": len(implemented), "ops": [
            {"method": method, "path": path} for method, path in implemented
        ]},
    )
    _write(schemas / "api" / "runtime_openapi.json", {"paths": paths(runtime)})
    _write(
        root / "contracts" / "planned_endpoints.json",
        {"endpoints": [
            {"method": method, "path": path, "reason": "not yet"}
            for method, path in (planned or [])
        ]},
    )
    return root, schemas


def test_alignment_passes_when_both_directions_match(
    tmp_path: Path, monkeypatch,
) -> None:
    root, schemas = _fixture(
        tmp_path,
        implemented=[("GET", "/api/v1/items"), ("POST", "/api/v1/items")],
        runtime=[("GET", "/api/v1/items"), ("POST", "/api/v1/items")],
    )
    monkeypatch.setattr(check, "ROOT", root)
    monkeypatch.setattr(check, "SCHEMAS", schemas)
    monkeypatch.setattr(check, "_docs", {})
    assert check.check_implementation_alignment() == []


def test_alignment_flags_implemented_route_hidden_from_runtime_openapi(
    tmp_path: Path, monkeypatch,
) -> None:
    root, schemas = _fixture(
        tmp_path,
        implemented=[("GET", "/api/v1/items"), ("GET", "/api/v1/hidden")],
        runtime=[("GET", "/api/v1/items")],
        spec=[("GET", "/api/v1/items")],
    )
    monkeypatch.setattr(check, "ROOT", root)
    monkeypatch.setattr(check, "SCHEMAS", schemas)
    monkeypatch.setattr(check, "_docs", {})
    errors = check.check_implementation_alignment()
    assert any(
        "implemented operation missing from runtime OpenAPI" in error
        and "/hidden" in error
        for error in errors
    )


def test_alignment_flags_runtime_route_not_exported_as_implemented(
    tmp_path: Path, monkeypatch,
) -> None:
    root, schemas = _fixture(
        tmp_path,
        implemented=[("GET", "/api/v1/items")],
        runtime=[("GET", "/api/v1/items"), ("GET", "/api/v1/readyz")],
    )
    monkeypatch.setattr(check, "ROOT", root)
    monkeypatch.setattr(check, "SCHEMAS", schemas)
    monkeypatch.setattr(check, "_docs", {})
    errors = check.check_implementation_alignment()
    assert any(
        "runtime OpenAPI operation not in implemented.json" in error
        and "/readyz" in error
        for error in errors
    )

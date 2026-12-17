"""P1-06: generated TS route metadata stays in sync with runtime OpenAPI."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import generate_openapi_ts as tsgen  # noqa: E402


def test_openapi_ts_is_in_sync() -> None:
    assert tsgen.check() == []


def test_every_runtime_operation_has_a_ts_route_key() -> None:
    runtime = json.loads(tsgen.RUNTIME_OPENAPI.read_text(encoding="utf-8"))
    text = tsgen.render()
    for path, methods in runtime["paths"].items():
        for method in methods:
            if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                continue
            assert f'"{method.upper()} {path}"' in text


def test_schema_and_operation_types_are_generated() -> None:
    text = tsgen.render()
    assert "export interface LoginBody" in text
    assert "export interface OpenApiOperations" in text
    assert "requestBody: LoginBody;" in text
    assert '"POST /api/v1/auth/login"' in text

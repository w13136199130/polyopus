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


def test_target_domain_responses_are_typed_from_runtime_openapi() -> None:
    runtime = json.loads(tsgen.RUNTIME_OPENAPI.read_text(encoding="utf-8"))
    schemas = runtime["components"]["schemas"]
    for name in (
        "SessionUser", "Thread", "Message", "AgentRow", "KnowledgeBaseRow",
        "ConnectorInstanceRow",
    ):
        assert name in schemas
    thread_list = runtime["paths"]["/api/v1/threads"]["get"]["responses"]["200"]
    assert thread_list["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ThreadListResponse",
    }
    login = runtime["paths"]["/api/v1/auth/login"]["post"]["responses"]["200"]
    assert login["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/LoginResponse",
    }
    text = tsgen.render()
    assert "export type OpenApiResponse" in text
    assert "export type OpenApiRequestBody" in text
    assert 'response: ThreadListResponse;' in text
    assert 'response: AgentListResponse;' in text
    assert 'path: { thread_id: string };' in text
    assert "query: { status?: string; q?: string | null };" in text or (
        "status?: string | null" in text and "q?: string | null" in text
    )

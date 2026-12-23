"""LV3-03 runtime contract gate (Schemathesis-equivalent release check).

Boots the real FastAPI app in-process with an isolated SQLite database and:
  1. verifies the live OpenAPI document matches the committed
     ``schemas/api/runtime_openapi.json`` snapshot;
  2. exercises real endpoints (health, readyz, login, me, threads) and
     validates response bodies against the live OpenAPI schemas using a
     small, dependency-free JSON Schema subset validator.

This complements ``contracts.check`` (static drift) with an executable
runtime contract smoke suitable for release gates on both OSes.

Usage:
    uv run python tools/runtime_contract_gate.py
    uv run python tools/runtime_contract_gate.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# O-11: explicit test env for the isolated in-process gate.
os.environ.setdefault("POLY_ENV", "test")

PASSWORD = "runtime-contract-pw"
SECRET = "runtime-contract-secret-not-for-production"


class ContractMismatch(AssertionError):
    pass


def _resolve_ref(doc: dict[str, Any], ref: str) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ContractMismatch(f"unsupported external $ref: {ref}")
    node: Any = doc
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        node = node[key]
    return node  # type: ignore[no-any-return]


def _json_type_matches(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return True


def validate_schema(
    value: Any, schema: dict[str, Any], doc: dict[str, Any], path: str = "$",
) -> None:
    """Validate a JSON value against the OpenAPI subset used by this repo."""
    if "$ref" in schema:
        validate_schema(value, _resolve_ref(doc, str(schema["$ref"])), doc, path)
        return
    if "anyOf" in schema:
        errors: list[str] = []
        for option in schema["anyOf"]:
            try:
                validate_schema(value, option, doc, path)
                return
            except ContractMismatch as exc:
                errors.append(str(exc))
        raise ContractMismatch(f"{path}: no anyOf branch matched: {errors[:2]}")
    if "oneOf" in schema:
        matched = 0
        for option in schema["oneOf"]:
            try:
                validate_schema(value, option, doc, path)
                matched += 1
            except ContractMismatch:
                pass
        if matched != 1:
            raise ContractMismatch(f"{path}: expected one oneOf match, got {matched}")
        return
    if "allOf" in schema:
        for option in schema["allOf"]:
            validate_schema(value, option, doc, path)
    expected = schema.get("type")
    if isinstance(expected, list):
        if not any(_json_type_matches(value, item) for item in expected):
            raise ContractMismatch(
                f"{path}: expected one of {expected}, got {type(value).__name__}"
            )
    elif isinstance(expected, str) and not _json_type_matches(value, expected):
        raise ContractMismatch(
            f"{path}: expected {expected}, got {type(value).__name__}"
        )
    if "enum" in schema and value not in schema["enum"]:
        raise ContractMismatch(f"{path}: {value!r} not in enum")
    if isinstance(value, dict):
        for name in schema.get("required") or []:
            if name not in value:
                raise ContractMismatch(f"{path}: missing required field {name}")
        properties = schema.get("properties") or {}
        additional = schema.get("additionalProperties")
        for name, item in value.items():
            if name in properties:
                validate_schema(item, properties[name], doc, f"{path}.{name}")
            elif isinstance(additional, dict):
                validate_schema(item, additional, doc, f"{path}.{name}")
            elif additional is False:
                raise ContractMismatch(f"{path}: unexpected field {name}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            validate_schema(item, schema["items"], doc, f"{path}[{index}]")


def _response_schema(
    doc: dict[str, Any], method: str, path: str, status: int,
) -> dict[str, Any]:
    operation = doc["paths"][path][method.lower()]
    response = operation["responses"].get(str(status))
    if response is None:
        raise ContractMismatch(f"{method} {path}: response {status} not contracted")
    return response.get("content", {}).get(
        "application/json", {},
    ).get("schema", {})


def run_gate() -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from polyopus.api.app import create_app
    from polyopus.config import Settings
    from polyopus.platform.db import migrator as m
    from polyopus.platform.db.seed import ensure_admin

    snapshot_path = ROOT / "schemas" / "api" / "runtime_openapi.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    checks: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="polyopus-runtime-contract-") as tmp:
        temp = Path(tmp)
        db_path = temp / "contract.db"
        workspace = temp / "workspace"
        workspace.mkdir()
        conn = m.connect(db_path)
        m.apply(conn, m.discover(ROOT / "migrations"))
        ensure_admin(conn, password=PASSWORD)
        conn.close()
        settings = Settings(
            env="test",
            db_path=db_path,
            workspace_dir=workspace,
            secret_key=SECRET,
            access_ttl_seconds=3600,
            session_ttl_seconds=86400,
            embedded_worker=False,
        )
        with TestClient(create_app(settings)) as client:
            live = client.app.openapi()
            if live != snapshot:
                raise ContractMismatch(
                    "live OpenAPI differs from schemas/api/runtime_openapi.json"
                )
            checks.append({"check": "openapi snapshot", "ok": True})

            def check_json(
                name: str, method: str, path: str, *, expected_status: int = 200,
                body: dict[str, Any] | None = None,
            ) -> dict[str, Any]:
                response = client.request(method, path, json=body)
                if response.status_code != expected_status:
                    raise ContractMismatch(
                        f"{method} {path}: expected {expected_status}, "
                        f"got {response.status_code}: {response.text[:200]}"
                    )
                payload = response.json()
                schema = _response_schema(
                    live, method, path, expected_status,
                )
                if schema:
                    validate_schema(payload, schema, live)
                checks.append({
                    "check": name, "method": method, "path": path,
                    "status": response.status_code, "ok": True,
                })
                return payload

            health = check_json("healthz", "GET", "/healthz")
            if not isinstance(health, dict) or "version" not in health:
                raise ContractMismatch("healthz payload missing version")
            ready = check_json("readyz", "GET", "/readyz")
            if not isinstance(ready, dict) or "status" not in ready:
                raise ContractMismatch("readyz payload missing status")
            login = check_json(
                "login", "POST", "/api/v1/auth/login",
                body={"username": "admin", "password": PASSWORD},
            )
            if not isinstance(login, dict) or "user" not in login:
                raise ContractMismatch("login payload missing user")
            check_json("auth/me", "GET", "/api/v1/auth/me")
            check_json("threads list", "GET", "/api/v1/threads")
            check_json(
                "thread create", "POST", "/api/v1/threads",
                expected_status=201, body={"title": "contract smoke"},
            )
            check_json("agents list", "GET", "/api/v1/agents")

    return {"version": 1, "ok": True, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LV3-03 runtime contract gate")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run_gate()
    except Exception as exc:  # noqa: BLE001 - gate reports any failure
        report = {"version": 1, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"RUNTIME CONTRACT GATE: FAIL — {report['error']}")
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["checks"]:
            print(f"ok    {item['check']}")
        print("RUNTIME CONTRACT GATE: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

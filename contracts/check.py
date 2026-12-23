"""Validate the contract artifacts.

Checks:
  1. generated files are in sync with contracts/spec/*
  2. every event schema is valid JSON with an index entry
  3. examples validate against their JSON Schema (mini validator, stdlib only)
  4. OpenAPI: unique operationIds, path params declared, refs resolve
  5. Pydantic output compiles; TS output has 68 event types

Usage:
    python -m contracts.check
"""

from __future__ import annotations

import json
import py_compile
import re
import sys
from pathlib import Path
from typing import Any

from . import capabilities, schema_reconciliation
from .generate import ROOT, build

SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "contracts" / "examples"
GEN = ROOT / "generated"


# ---------------------------------------------------------------------------
# JSON loading & refs
# ---------------------------------------------------------------------------

_docs: dict[Path, Any] = {}


def load(path: Path) -> Any:
    path = path.resolve()
    if path not in _docs:
        _docs[path] = json.loads(path.read_text(encoding="utf-8"))
    return _docs[path]


def resolve_ref(ref: str, base: Path) -> tuple[Any, Path]:
    file_part, _, pointer = ref.partition("#")
    if file_part:
        target = (base.parent / file_part).resolve()
        doc = load(target)
        base = target
    else:
        doc = load(base)
    node: Any = doc
    for part in pointer.strip("/").split("/"):
        if not part:
            continue
        part = part.replace("~1", "/").replace("~0", "~")
        node = node[part]
    return node, base


# ---------------------------------------------------------------------------
# mini JSON Schema validator (subset used by our generated schemas)
# ---------------------------------------------------------------------------

def _type_ok(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def validate(value: Any, schema: dict[str, Any], base: Path, path: str = "$") -> list[str]:
    errors: list[str] = []

    if "$ref" in schema:
        target, target_base = resolve_ref(schema["$ref"], base)
        return validate(value, target, target_base, path)

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum {schema['enum']}")

    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_type_ok(value, t) for t in types):
            errors.append(f"{path}: expected type {expected}, got {type(value).__name__}")
            return errors

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: does not match pattern {schema['pattern']}")
        if schema.get("format") == "date-time" and not re.search(
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$", value
        ):
            errors.append(f"{path}: not an RFC3339 date-time")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")

    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required property {key!r}")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}: unexpected property {key!r}")
        for key, sub in props.items():
            if key in value:
                errors.extend(validate(value[key], sub, base, f"{path}.{key}"))

    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors.extend(validate(item, schema["items"], base, f"{path}[{i}]"))

    return errors


# ---------------------------------------------------------------------------
# checks
# ---------------------------------------------------------------------------

def check_sync() -> list[str]:
    expected = build()
    stale = [p for p, content in expected.items() if not p.exists() or p.read_text(encoding="utf-8") != content]
    return [f"stale generated file: {p.relative_to(ROOT)}" for p in stale]


def check_index() -> list[str]:
    errors: list[str] = []
    index = load(SCHEMAS / "events" / "index.json")
    events = index["events"]
    if len(events) != 68:
        errors.append(f"index has {len(events)} events, expected 61")
    if len({e['type'] for e in events}) != len(events):
        errors.append("index has duplicate event types")
    for e in events:
        path = ROOT / e["schema"]
        if not path.exists():
            errors.append(f"missing schema for {e['type']}")
            continue
        doc = load(path)
        if doc.get("title") != e["type"]:
            errors.append(f"{e['type']}: title mismatch")
        if doc["properties"]["type"].get("const") != e["type"]:
            errors.append(f"{e['type']}: type const mismatch")
        if doc["properties"]["stream_id"]["pattern"] != r"^(conv|ticket|src|user|sys):.+$":
            errors.append(f"{e['type']}: stream pattern mismatch")
    return errors


API_EXAMPLES = {
    "ticket.json": "Ticket",
    "ticket-list.json": "TicketList",
    "attention.json": "Attention",
}


def check_examples() -> list[str]:
    errors: list[str] = []
    openapi_path = SCHEMAS / "api" / "openapi.json"
    openapi = load(openapi_path)
    for path in sorted(EXAMPLES.glob("*.json")):
        data = load(path)
        etype = data.get("type")
        if etype:
            schema_path = SCHEMAS / "events" / _group_for(etype) / f"{etype}.schema.json"
            if not schema_path.exists():
                errors.append(f"{path.name}: no schema for {etype}")
                continue
            errs = validate(data, load(schema_path), schema_path, path.name)
        else:
            component = API_EXAMPLES.get(path.name)
            if component is None:
                errors.append(f"{path.name}: unknown API example (add it to API_EXAMPLES)")
                continue
            schema = openapi["components"]["schemas"][component]
            errs = validate(data, schema, openapi_path, path.name)
        errors.extend(errs)
    return errors


def _group_for(etype: str) -> str:
    groups = {
        "conv": ["turn", "message", "reasoning", "tool", "approval", "steer", "context", "plan", "artifact", "error"],
        "intake": ["trigger", "eval"],
        "ticket": ["ticket", "assignment", "channel"],
        "user": ["attention"],
        "sys": ["watchdog", "usage"],
    }
    domain = etype.split(".", 1)[0]
    for group, domains in groups.items():
        if domain in domains:
            return group
    raise KeyError(etype)


def check_openapi() -> list[str]:
    errors: list[str] = []
    path = SCHEMAS / "api" / "openapi.json"
    doc = load(path)
    if not str(doc.get("openapi", "")).startswith("3.1"):
        errors.append("openapi version must be 3.1.x")

    op_ids: set[str] = set()
    for route, methods in doc["paths"].items():
        for method, op in methods.items():
            if op["operationId"] in op_ids:
                errors.append(f"duplicate operationId {op['operationId']}")
            op_ids.add(op["operationId"])
            if "200" not in op["responses"]:
                errors.append(f"{op['operationId']}: missing 200")
            declared = {p["name"] for p in op.get("parameters", []) if p["in"] == "path"}
            for name in re.findall(r"\{([^}]+)\}", route):
                if name not in declared:
                    errors.append(f"{op['operationId']}: path param {name} not declared")
            if op.get("requestBody"):
                ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
                if ref.split("/")[-1] not in doc["components"]["schemas"]:
                    errors.append(f"{op['operationId']}: unknown body ref {ref}")
            for code, resp in op["responses"].items():
                if "$ref" in resp:
                    name = resp["$ref"].split("/")[-1]
                    if name not in doc["components"]["responses"]:
                        errors.append(f"{op['operationId']}: unknown response ref {name}")

    for name, schema in doc["components"]["schemas"].items():
        _walk_refs(schema, doc, errors, f"components.{name}")
    return errors


def _walk_refs(node: Any, doc: dict[str, Any], errors: list[str], path: str) -> None:
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if ref.startswith("#/components/schemas/"):
                target = ref.split("/")[-1]
                if target not in doc["components"]["schemas"]:
                    errors.append(f"{path}: unresolved ref {ref}")
        for key, value in node.items():
            _walk_refs(value, doc, errors, f"{path}.{key}")
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _walk_refs(item, doc, errors, f"{path}[{i}]")


def _norm_endpoint_path(path: str) -> str:
    path = path.split("?", 1)[0].rstrip("*")
    path = re.sub(r"\{[^}]+\}", "{}", path)
    if path.startswith("/api/v1"):
        path = path[len("/api/v1"):]
    return path or "/"


def check_implementation_alignment() -> list[str]:
    """OpenAPI and implemented endpoints must match in both directions."""
    errors: list[str] = []
    openapi = load(SCHEMAS / "api" / "openapi.json")
    implemented_path = SCHEMAS / "api" / "implemented.json"
    planned_path = ROOT / "contracts" / "planned_endpoints.json"
    if not implemented_path.exists():
        return ["schemas/api/implemented.json missing; run tools/export_implemented.py"]
    if not planned_path.exists():
        return ["contracts/planned_endpoints.json missing"]
    implemented_doc = load(implemented_path)
    planned_doc = load(planned_path)
    implemented = {
        (str(op["method"]).upper(), _norm_endpoint_path(str(op["path"])))
        for op in implemented_doc.get("ops", [])
    }
    openapi_ops = {
        (method.upper(), _norm_endpoint_path(path))
        for path, methods in openapi.get("paths", {}).items()
        for method in methods
        if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    }
    planned: set[tuple[str, str]] = set()
    seen_planned: set[tuple[str, str]] = set()
    for entry in planned_doc.get("endpoints", []):
        method = str(entry.get("method", "")).upper()
        path = str(entry.get("path", ""))
        key = (method, _norm_endpoint_path(path))
        if not method or not path.startswith("/"):
            errors.append(f"planned endpoint entry malformed: {entry!r}")
            continue
        if not str(entry.get("reason", "")).strip():
            errors.append(f"planned endpoint {method} {path}: reason required")
        if key in seen_planned:
            errors.append(f"planned endpoint duplicated: {method} {path}")
        seen_planned.add(key)
        if key not in openapi_ops:
            errors.append(f"planned endpoint not in OpenAPI (stale): {method} {path}")
        if key in implemented:
            errors.append(
                f"planned endpoint is implemented; remove from planned_endpoints.json: "
                f"{method} {path}"
            )
        planned.add(key)
    for method, path in sorted(openapi_ops):
        if (method, path) not in implemented and (method, path) not in planned:
            errors.append(
                f"OpenAPI operation is neither implemented nor planned: {method} {path}"
            )
    # Reverse direction (P1-06): every implemented endpoint must exist in the
    # runtime OpenAPI document exported from the live FastAPI app. Without
    # this, a route hidden via include_in_schema=False or a stale route table
    # could drift away from the published OpenAPI document.
    runtime_path = SCHEMAS / "api" / "runtime_openapi.json"
    if not runtime_path.exists():
        errors.append(
            "schemas/api/runtime_openapi.json missing; "
            "run tools/export_implemented.py"
        )
        return errors
    runtime_doc = load(runtime_path)
    runtime_ops = {
        (method.upper(), _norm_endpoint_path(path))
        for path, methods in runtime_doc.get("paths", {}).items()
        for method in methods
        if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    }
    for method, path in sorted(implemented):
        if (method, path) not in runtime_ops:
            errors.append(
                f"implemented operation missing from runtime OpenAPI: {method} {path}"
            )
    for method, path in sorted(runtime_ops):
        if (method, path) not in implemented:
            errors.append(
                f"runtime OpenAPI operation not in implemented.json: {method} {path}"
            )
    return errors


def check_capabilities() -> list[str]:
    """Capability manifest must drive planned endpoints and frontend metadata."""
    manifest_path = ROOT / "contracts" / "capabilities.json"
    if not manifest_path.is_file():
        return ["contracts/capabilities.json missing"]
    try:
        doc = capabilities.load(ROOT)
    except (OSError, ValueError) as exc:
        return [f"contracts/capabilities.json invalid: {exc}"]
    errors = capabilities.validate_manifest(doc)
    if errors:
        return errors
    errors.extend(capabilities.check_outputs(doc, ROOT))

    openapi_path = SCHEMAS / "api" / "openapi.json"
    implemented_path = SCHEMAS / "api" / "implemented.json"
    if not openapi_path.is_file() or not implemented_path.is_file():
        errors.append("OpenAPI or implemented.json missing; cannot cross-check capabilities")
        return errors
    openapi = load(openapi_path)
    openapi_ops = {
        (method.upper(), _norm_endpoint_path(path))
        for path, methods in openapi.get("paths", {}).items()
        for method in methods
        if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    }
    implemented = {
        (str(op["method"]).upper(), _norm_endpoint_path(str(op["path"])))
        for op in load(implemented_path).get("ops", [])
    }
    for cap in doc.get("capabilities", []):
        if cap.get("kind") != "api":
            continue
        status = cap.get("status")
        for endpoint in cap.get("api", []):
            method = str(endpoint.get("method", "")).upper()
            path = str(endpoint.get("path", ""))
            key = (method, _norm_endpoint_path(path))
            if key not in openapi_ops:
                errors.append(
                    f"capability {cap.get('id')}: endpoint not in OpenAPI: {method} {path}"
                )
            if status == "planned" and key in implemented:
                errors.append(
                    f"capability {cap.get('id')}: planned endpoint is implemented: {method} {path}"
                )
            if status == "implemented" and key not in implemented:
                errors.append(
                    f"capability {cap.get('id')}: implemented endpoint missing from implemented.json: "
                    f"{method} {path}"
                )
    return errors


def check_schema_reconciliation() -> list[str]:
    """Docs/31 tables, migrations, and SQL references must agree (D-01)."""
    return schema_reconciliation.check(ROOT)


def check_generated() -> list[str]:
    errors: list[str] = []
    for rel in ("generated/py/poly_contracts/events.py", "generated/py/poly_contracts/api_models.py"):
        path = ROOT / rel
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append(f"{rel}: {exc.msg}")

    ts = (ROOT / "generated/ts/src/events.gen.ts").read_text(encoding="utf-8")
    event_types = re.findall(r'^  type: "([a-z]+(?:\.[a-z_]+)?)";$', ts, re.M)
    if len(event_types) != 68:
        errors.append(f"events.gen.ts: expected 68 event interfaces, found {len(event_types)}")
    names = re.findall(r"export interface (\w+)", ts)
    if len(names) != len(set(names)):
        errors.append("events.gen.ts: duplicate interface names")
    members = re.findall(r"^\s*\| (\w+)", ts.split("export type PolyEvent =", 1)[1].split(";", 1)[0], re.M)
    if len(members) != 68:
        errors.append(f"events.gen.ts: PolyEvent union has {len(members)} members")
    return errors


def main() -> int:
    checks = [
        ("generated in sync", check_sync),
        ("event index", check_index),
        ("examples", check_examples),
        ("openapi", check_openapi),
        ("implementation alignment", check_implementation_alignment),
        ("capabilities", check_capabilities),
        ("schema reconciliation", check_schema_reconciliation),
        ("generated code", check_generated),
    ]
    failed = 0
    for name, fn in checks:
        errors = fn()
        if errors:
            failed += 1
            print(f"FAIL  {name}")
            for e in errors[:20]:
                print(f"      {e}")
        else:
            print(f"ok    {name}")
    if failed:
        print(f"\n{failed} check group(s) failed")
        return 1
    print("\nall contract checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

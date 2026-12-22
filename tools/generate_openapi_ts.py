"""Generate read-only TypeScript route metadata and types from runtime OpenAPI (P1-06).

The hand-written endpoint wrappers can drift from what the backend serves.
This tool derives a generated TS module from ``schemas/api/runtime_openapi.json``
(which itself is checked against the live FastAPI app by export_implemented.py)
so the frontend gains one generated artifact for routes, request bodies and
response schema types. Unknown/complex JSON Schema constructs degrade to
``unknown``/``Record<string, unknown>`` rather than blocking generation.

Usage:
    python tools/generate_openapi_ts.py          # write web/src/lib/api/openapi.gen.ts
    python tools/generate_openapi_ts.py --check  # fail if the generated file is stale
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RUNTIME_OPENAPI = ROOT / "schemas" / "api" / "runtime_openapi.json"
OUT = ROOT / "web" / "src" / "lib" / "api" / "openapi.gen.ts"

_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
_IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_RESERVED = {
    "break", "case", "catch", "class", "const", "continue", "debugger",
    "default", "delete", "do", "else", "enum", "export", "extends", "false",
    "finally", "for", "function", "if", "import", "in", "instanceof", "new",
    "null", "return", "super", "switch", "this", "throw", "true", "try",
    "typeof", "var", "void", "while", "with", "as", "implements", "interface",
    "let", "package", "private", "protected", "public", "static", "yield",
}


def _prop_key(name: str) -> str:
    if _IDENT.match(name) and name not in _RESERVED:
        return name
    return json.dumps(name, ensure_ascii=False)


def _safe_name(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_$]", "_", name)
    if not clean or clean[0].isdigit() or clean in _RESERVED:
        clean = f"_{clean}"
    return clean


def _ref_name(ref: str) -> str:
    return _safe_name(ref.rsplit("/", 1)[-1])


def _ts_type(schema: Any) -> str:
    if not isinstance(schema, dict):
        return "unknown"
    if "$ref" in schema:
        return _ref_name(str(schema["$ref"]))
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    if "enum" in schema:
        values = [
            json.dumps(item, ensure_ascii=False) for item in schema["enum"]
        ]
        return " | ".join(values) if values else "never"
    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        parts = [_ts_type(item) for item in schema["anyOf"]]
        return " | ".join(dict.fromkeys(parts)) if parts else "unknown"
    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        parts = [_ts_type(item) for item in schema["oneOf"]]
        return " | ".join(dict.fromkeys(parts)) if parts else "unknown"
    if "allOf" in schema and isinstance(schema["allOf"], list):
        parts = [_ts_type(item) for item in schema["allOf"]]
        return " & ".join(parts) if parts else "unknown"
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(
            _ts_type({**schema, "type": item}) for item in kind
        )
    if kind == "string":
        return "string"
    if kind in ("integer", "number"):
        return "number"
    if kind == "boolean":
        return "boolean"
    if kind == "null":
        return "null"
    if kind == "array":
        return f"Array<{_ts_type(schema.get('items', {}))}>"
    if kind == "object" or "properties" in schema:
        props = schema.get("properties")
        if isinstance(props, dict) and props:
            required = set(schema.get("required") or [])
            members = []
            for name in sorted(props):
                optional = "" if name in required else "?"
                members.append(
                    f"{_prop_key(str(name))}{optional}: {_ts_type(props[name])}"
                )
            extra = schema.get("additionalProperties")
            if extra is True or extra == {}:
                members.append("[key: string]: unknown")
            elif isinstance(extra, dict):
                members.append(f"[key: string]: {_ts_type(extra)}")
            return "{ " + "; ".join(members) + " }"
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict):
            return f"Record<string, {_ts_type(extra)}>"
        if extra is False:
            return "Record<string, never>"
        return "Record<string, unknown>"
    return "unknown"


def _body_type(operation: dict[str, Any]) -> tuple[str | None, bool]:
    body = operation.get("requestBody")
    if not isinstance(body, dict):
        return None, False
    content = body.get("content")
    schema: Any = None
    if isinstance(content, dict):
        for media in ("application/json", *sorted(content)):
            entry = content.get(media)
            if isinstance(entry, dict) and "schema" in entry:
                schema = entry["schema"]
                break
    return _ts_type(schema), bool(body.get("required"))


def _response_type(response: Any) -> str:
    if not isinstance(response, dict):
        return "unknown"
    content = response.get("content")
    if not isinstance(content, dict):
        return "unknown"
    entry = content.get("application/json")
    if not isinstance(entry, dict):
        entry = next(
            (value for value in content.values() if isinstance(value, dict)),
            None,
        )
    if not isinstance(entry, dict) or "schema" not in entry:
        return "unknown"
    return _ts_type(entry["schema"])


def _parameter_types(operation: dict[str, Any]) -> tuple[str, str]:
    """Render path/query parameter object types from OpenAPI parameters."""
    groups: dict[str, dict[str, str]] = {"path": {}, "query": {}}
    required: dict[str, set[str]] = {"path": set(), "query": set()}
    for param in operation.get("parameters", []):
        if not isinstance(param, dict):
            continue
        location = str(param.get("in") or "")
        if location not in groups:
            continue
        name = str(param.get("name") or "")
        if not name:
            continue
        groups[location][name] = _ts_type(param.get("schema") or {})
        if param.get("required"):
            required[location].add(name)
    def render_group(location: str) -> str:
        props = groups[location]
        if not props:
            return "Record<string, never>"
        members = []
        for name in sorted(props):
            optional = "" if name in required[location] else "?"
            members.append(f"{_prop_key(name)}{optional}: {props[name]}")
        return "{ " + "; ".join(members) + " }"
    return render_group("path"), render_group("query")


def _success_response_type(operation: dict[str, Any]) -> str:
    responses = operation.get("responses")
    if not isinstance(responses, dict):
        return "unknown"
    for code in sorted(responses, key=str):
        if str(code).startswith("2"):
            return _response_type(responses[code])
    return _response_type(responses.get("200"))


def render() -> str:
    doc = json.loads(RUNTIME_OPENAPI.read_text(encoding="utf-8"))
    schemas = doc.get("components", {}).get("schemas", {})
    lines = [
        "// GENERATED by tools/generate_openapi_ts.py — do not edit.",
        "// Source: schemas/api/runtime_openapi.json (checked against FastAPI).",
        "",
    ]
    seen_names: set[str] = set()
    for raw_name in sorted(schemas):
        name = _safe_name(str(raw_name))
        if name in seen_names:
            continue
        seen_names.add(name)
        schema = schemas[raw_name]
        if isinstance(schema, dict) and schema.get("type") == "object" and isinstance(
            schema.get("properties"), dict
        ):
            lines.append(f"export interface {name} {_ts_type(schema)}")
        else:
            lines.append(f"export type {name} = {_ts_type(schema)};")
    lines.extend(["", "export const OPENAPI_ROUTES = {"])
    routes: dict[str, str] = {}
    operations: list[tuple[str, str, dict[str, Any]]] = []
    for path, methods in doc.get("paths", {}).items():
        for method, op in methods.items():
            if method.upper() not in _METHODS:
                continue
            key = f"{method.upper()} {path}"
            op_id = str(op.get("operationId") or key)
            routes[key] = op_id
            operations.append((key, op_id, op))
    for key in sorted(routes):
        lines.append(f"  {json.dumps(key)}: {json.dumps(routes[key])},")
    lines.extend([
        "} as const;",
        "",
        "export type OpenApiRouteKey = keyof typeof OPENAPI_ROUTES;",
        "",
        "export interface OpenApiOperation {",
        "  operationId: string;",
        "  method: string;",
        "  path: string;",
        "  requestBody?: unknown;",
        "  parameters: { path: Record<string, unknown>; query: Record<string, unknown> };",
        "  response: unknown;",
        "  responses: Record<string, unknown>;",
        "}",
        "",
        "export interface OpenApiOperations {",
    ])
    for key, op_id, op in sorted(operations):
        method, path = key.split(" ", 1)
        body_type, body_required = _body_type(op)
        body_member = ""
        if body_type is not None:
            body_member = f"  requestBody{'' if body_required else '?'}: {body_type};"
        path_type, query_type = _parameter_types(op)
        resp_members = []
        for code in sorted(op.get("responses", {})):
            resp_members.append(
                f"    {json.dumps(str(code))}: {_response_type(op['responses'][code])};"
            )
        lines.append(f"  {json.dumps(key)}: {{")
        lines.append(f"    operationId: {json.dumps(op_id)};")
        lines.append(f"    method: {json.dumps(method)};")
        lines.append(f"    path: {json.dumps(path)};")
        if body_member:
            lines.append(body_member)
        lines.append("    parameters: {")
        lines.append(f"      path: {path_type};")
        lines.append(f"      query: {query_type};")
        lines.append("    };")
        lines.append(f"    response: {_success_response_type(op)};")
        if resp_members:
            lines.append("    responses: {")
            lines.extend(resp_members)
            lines.append("    };")
        else:
            lines.append("    responses: Record<string, unknown>;")
        lines.append("  };")
    lines.extend([
        "}",
        "",
        "export type OpenApiResponse<K extends OpenApiRouteKey> =",
        '  OpenApiOperations[K]["response"];',
        "export type OpenApiRequestBody<K extends OpenApiRouteKey> =",
        '  "requestBody" extends keyof OpenApiOperations[K]',
        '    ? OpenApiOperations[K]["requestBody"]',
        "    : never;",
        "export type OpenApiPathParams<K extends OpenApiRouteKey> =",
        '  OpenApiOperations[K]["parameters"]["path"];',
        "export type OpenApiQuery<K extends OpenApiRouteKey> =",
        '  OpenApiOperations[K]["parameters"]["query"];',
        "",
    ])
    return "\n".join(lines)


def check() -> list[str]:
    if not RUNTIME_OPENAPI.exists():
        return ["runtime_openapi.json missing; run tools/export_implemented.py"]
    expected = render()
    if not OUT.exists():
        return [f"{OUT.relative_to(ROOT)} missing; run tools/generate_openapi_ts.py"]
    if OUT.read_text(encoding="utf-8") != expected:
        return [f"{OUT.relative_to(ROOT)} is stale; run tools/generate_openapi_ts.py"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="generate_openapi_ts")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        if problems:
            return 1
        print("openapi.gen.ts in sync")
        return 0
    content = render()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Single capability manifest for planned endpoints and ComingSoon pages (P2-11).

``contracts/capabilities.json`` is the authoring source. This module validates
it and renders the two generated artifacts:

- ``contracts/planned_endpoints.json`` (consumed by ``contracts.check``)
- ``web/src/lib/capabilities.gen.ts`` (consumed by router/nav and UI badges)

Pure stdlib; no app imports.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_REL = Path("contracts/capabilities.json")
PLANNED_REL = Path("contracts/planned_endpoints.json")
TS_REL = Path("web/src/lib/capabilities.gen.ts")

STATUSES = {"implemented", "planned"}
KINDS = {"api", "page"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
MILESTONE_RE = re.compile(r"^v\d+\.\d+(?:\.\d+)?$")

PLANNED_COMMENT = (
    "OpenAPI operations documented for planned capabilities that the FastAPI app "
    "does not implement yet. GENERATED from contracts/capabilities.json by "
    "tools/generate_capabilities.py; do not edit by hand. contracts.check fails "
    "when an OpenAPI operation is neither implemented nor listed here, or when a "
    "listed operation becomes implemented."
)


def manifest_path(root: Path = ROOT) -> Path:
    return root / MANIFEST_REL


def load(root: Path = ROOT) -> dict[str, Any]:
    path = manifest_path(root)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("contracts/capabilities.json must be a JSON object")
    return data


def endpoint_key(method: str, path: str) -> tuple[str, str]:
    path = path.split("?", 1)[0].rstrip("*")
    path = re.sub(r"\{[^}]+\}", "{}", path)
    if path.startswith("/api/v1"):
        path = path[len("/api/v1"):]
    return method.upper(), path or "/"


def validate_manifest(doc: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    caps = doc.get("capabilities")
    if not isinstance(caps, list) or not caps:
        return ["capabilities manifest must contain a non-empty capabilities array"]

    ids: set[str] = set()
    routes: set[str] = set()
    endpoints: set[tuple[str, str]] = set()
    for index, cap in enumerate(caps):
        where = f"capabilities[{index}]"
        if not isinstance(cap, dict):
            errors.append(f"{where}: must be an object")
            continue
        cap_id = str(cap.get("id", "")).strip()
        if not cap_id:
            errors.append(f"{where}: id required")
        elif cap_id in ids:
            errors.append(f"{where}: duplicate capability id {cap_id!r}")
        ids.add(cap_id)
        if cap_id and not cap_id.startswith("api-") and not cap_id.startswith("ui-"):
            errors.append(f"{cap_id}: id must start with api- or ui-")

        for field in ("title", "milestone", "owner"):
            if not str(cap.get(field, "")).strip():
                errors.append(f"{cap_id or where}: {field} required")
        milestone = str(cap.get("milestone", ""))
        if milestone and not MILESTONE_RE.match(milestone):
            errors.append(f"{cap_id or where}: invalid milestone {milestone!r}")
        status = cap.get("status")
        if status not in STATUSES:
            errors.append(f"{cap_id or where}: status must be implemented|planned")
        kind = cap.get("kind")
        if kind not in KINDS:
            errors.append(f"{cap_id or where}: kind must be api|page")
        if status == "planned" and not str(cap.get("reason", "")).strip():
            errors.append(f"{cap_id or where}: planned capability requires reason")

        if kind == "page":
            route = str(cap.get("route", ""))
            if not route.startswith("/"):
                errors.append(f"{cap_id or where}: page capability requires route")
            elif route in routes:
                errors.append(f"{cap_id or where}: duplicate route {route!r}")
            else:
                routes.add(route)
            if not str(cap.get("note", "")).strip():
                errors.append(f"{cap_id or where}: page capability requires note")
        elif kind == "api":
            api = cap.get("api")
            if not isinstance(api, list) or not api:
                errors.append(f"{cap_id or where}: api capability requires non-empty api")
                continue
            for endpoint in api:
                if not isinstance(endpoint, dict):
                    errors.append(f"{cap_id or where}: api entry must be an object")
                    continue
                method = str(endpoint.get("method", "")).upper()
                path = str(endpoint.get("path", ""))
                if method not in METHODS:
                    errors.append(f"{cap_id or where}: invalid method {method!r}")
                if not path.startswith("/"):
                    errors.append(f"{cap_id or where}: invalid path {path!r}")
                key = endpoint_key(method, path)
                if key in endpoints:
                    errors.append(f"{cap_id or where}: duplicate api endpoint {method} {path}")
                endpoints.add(key)
    return errors


def _ordered_capability(cap: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in (
        "id",
        "title",
        "kind",
        "status",
        "implemented",
        "milestone",
        "owner",
        "route",
        "note",
        "reason",
        "api",
    ):
        if field == "implemented":
            out[field] = cap.get("status") == "implemented"
        elif field in cap:
            out[field] = cap[field]
    return out


def planned_entries(doc: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for cap in doc.get("capabilities", []):
        if cap.get("status") != "planned" or cap.get("kind") != "api":
            continue
        for endpoint in cap.get("api", []):
            entries.append(
                {
                    "method": str(endpoint["method"]).upper(),
                    "path": str(endpoint["path"]),
                    "milestone": cap["milestone"],
                    "reason": cap["reason"],
                    "implemented": False,
                }
            )
    return entries


def render_planned_endpoints(doc: dict[str, Any]) -> str:
    lines = [
        "{",
        f'  "comment": {json.dumps(PLANNED_COMMENT, ensure_ascii=False)},',
        '  "endpoints": [',
    ]
    entries = planned_entries(doc)
    for index, entry in enumerate(entries):
        comma = "," if index < len(entries) - 1 else ""
        lines.append("    " + json.dumps(entry, ensure_ascii=False) + comma)
    lines.extend(["  ]", "}", ""])
    return "\n".join(lines)


def render_frontend(doc: dict[str, Any]) -> str:
    caps = [_ordered_capability(cap) for cap in doc.get("capabilities", [])]
    entries = json.dumps(caps, ensure_ascii=False, indent=2)
    lines = [
        "// GENERATED by tools/generate_capabilities.py -- DO NOT EDIT.",
        "// Source: contracts/capabilities.json",
        "",
        'export type CapabilityStatus = "implemented" | "planned";',
        'export type CapabilityKind = "api" | "page";',
        "",
        "export interface CapabilityApiEndpoint {",
        "  readonly method: string;",
        "  readonly path: string;",
        "}",
        "",
        "export interface Capability {",
        "  readonly id: string;",
        "  readonly title: string;",
        "  readonly kind: CapabilityKind;",
        "  readonly status: CapabilityStatus;",
        "  readonly implemented: boolean;",
        "  readonly milestone: string;",
        "  readonly owner: string;",
        "  readonly route?: string;",
        "  readonly note?: string;",
        "  readonly reason?: string;",
        "  readonly api?: readonly CapabilityApiEndpoint[];",
        "}",
        "",
        "export const CAPABILITIES: readonly Capability[] = " + entries + ";",
        "",
        "export const PLANNED_ROUTES: ReadonlySet<string> = new Set(",
        "  CAPABILITIES.flatMap((item) =>",
        '    item.kind === "page" && item.status === "planned" && item.route',
        "      ? [item.route]",
        "      : [],",
        "  ),",
        ");",
        "",
    ]
    return "\n".join(lines)


def expected_outputs(doc: dict[str, Any], root: Path = ROOT) -> dict[Path, str]:
    return {
        root / PLANNED_REL: render_planned_endpoints(doc),
        root / TS_REL: render_frontend(doc),
    }


def check_outputs(doc: dict[str, Any], root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for path, expected in expected_outputs(doc, root).items():
        rel = path.relative_to(root)
        if not path.is_file():
            errors.append(f"{rel} missing; run tools/generate_capabilities.py")
        elif path.read_text(encoding="utf-8").replace("\r\n", "\n") != expected:
            errors.append(
                f"{rel} stale; run tools/generate_capabilities.py"
            )
    return errors


def write_outputs(doc: dict[str, Any], root: Path = ROOT) -> list[Path]:
    written: list[Path] = []
    for path, content in expected_outputs(doc, root).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(path)
    return written

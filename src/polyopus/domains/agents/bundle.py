"""CAP-23: portable single-expert bundles and capability tiers.

A bundle is the published (or draft) *manifest* plus the handful of inputs the
manifest cannot reconstruct: the prompt text, the expert profile and the
subagent definitions. It never carries secrets, memory content, channels or
connector credentials — those are deployment/external references and are
listed in `external` instead.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from polyopus.domains.agents import service as agents_service
from polyopus.domains.capabilities import manifest as capability_manifest
from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

BUNDLE_FORMAT = "polyopus.agent-bundle"
BUNDLE_VERSION = 1
EXTERNAL_KEYS = ("connectors", "channels", "memory")
SIGNATURE_ALG = "hmac-sha256"


def _signing_payload(bundle: Mapping[str, Any]) -> bytes:
    unsigned = {
        str(key): value for key, value in bundle.items() if key != "signature"
    }
    canonical = json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, default=str,
    )
    return canonical.encode("utf-8")


def sign_bundle(
    bundle: Mapping[str, Any], keyring: secretbox.Keyring,
) -> dict[str, Any]:
    """Attach an HMAC-SHA256 signature bound to the active keyring key."""
    signed = dict(bundle)
    signed.pop("signature", None)
    entry = keyring.active
    value = hmac.new(
        entry.secret.encode("utf-8"), _signing_payload(signed), hashlib.sha256,
    ).hexdigest()
    signed["signature"] = {
        "alg": SIGNATURE_ALG,
        "keyId": entry.kid,
        "keyVersion": entry.version,
        "value": value,
    }
    return signed


def verify_bundle_signature(
    bundle: Mapping[str, Any], keyring: secretbox.Keyring,
) -> bool:
    """Verify a bundle signature, including rotated previous keys."""
    raw = bundle.get("signature")
    if not isinstance(raw, Mapping):
        return False
    if str(raw.get("alg") or "") != SIGNATURE_ALG:
        return False
    entry = keyring.by_kid(str(raw.get("keyId") or ""))
    if entry is None:
        return False
    expected = hmac.new(
        entry.secret.encode("utf-8"), _signing_payload(bundle), hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, str(raw.get("value") or ""))

CAPABILITY_TIERS: tuple[dict[str, Any], ...] = (
    {
        "id": "basic",
        "name": "基础档",
        "description": "仅基线工具；不启用子智能体、知识库或连接器。",
        "tools": "baseline",
        "maxSubagents": 0,
        "allowKnowledge": False,
        "allowConnectors": False,
    },
    {
        "id": "standard",
        "name": "标准档",
        "description": "基线 + 按需工具；最多 3 个子智能体，可用知识库与连接器。",
        "tools": "all",
        "maxSubagents": 3,
        "allowKnowledge": True,
        "allowConnectors": True,
    },
    {
        "id": "unrestricted",
        "name": "不受限",
        "description": "目录内全部能力；仅建议管理员维护的专家使用。",
        "tools": "all",
        "maxSubagents": None,
        "allowKnowledge": True,
        "allowConnectors": True,
    },
)


def _version_config(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    version_id: str | None,
) -> dict[str, Any]:
    row = None
    if version_id:
        row = conn.execute(
            "SELECT config_json FROM agent_versions WHERE tenant_id = ?"
            " AND agent_id = ? AND CAST(id AS TEXT) = ?",
            (tenant_id, agent_id, version_id),
        ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT config_json FROM agent_versions WHERE tenant_id = ?"
            " AND agent_id = ? AND is_current = 1 ORDER BY version DESC LIMIT 1",
            (tenant_id, agent_id),
        ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT config_json FROM agent_versions WHERE tenant_id = ?"
            " AND agent_id = ? AND version = 0",
            (tenant_id, agent_id),
        ).fetchone()
    if row is None or not row[0]:
        return {}
    try:
        parsed = json.loads(str(row[0]))
    except ValueError:
        return {}
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}


def export_bundle(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    version_id: str | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """A portable snapshot; external refs are listed but not exported."""
    view = agents_service.get_agent(
        conn, tenant_id=tenant_id, agent_id=agent_id,
    )
    resolved = resolve_capabilities(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        version_id=version_id, workspace_root=workspace_root,
    )
    manifest = capability_manifest.build_manifest(resolved)
    config = _version_config(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        version_id=resolved.version_id,
    )
    return {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "source": {
            "agentId": agent_id,
            "versionId": resolved.version_id,
        },
        "agent": {
            "name": str(view["name"]),
            "description": str(view.get("description") or ""),
            "systemPrompt": str(config.get("systemPrompt") or ""),
            "model": resolved.model or "",
            "mbti": str(view.get("mbti") or ""),
        },
        "manifest": manifest,
        "external": list(EXTERNAL_KEYS),
        "dependencies": dependencies_of(manifest),
    }


def dependencies_of(manifest: Mapping[str, Any]) -> dict[str, list[str]]:
    """Reference ids an importer must resolve before the bundle is usable."""
    return {
        "tools": _ids(manifest, "tools"),
        "skills": _ids(manifest, "skills"),
        "knowledge": _ids(manifest, "knowledge"),
        "connectors": _ids(manifest, "connectors"),
        "channels": _ids(manifest, "channels"),
    }


def _envelope(bundle: Mapping[str, Any]) -> dict[str, Any]:
    if str(bundle.get("format") or "") != BUNDLE_FORMAT:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "format", "expected": BUNDLE_FORMAT},
        )
    try:
        version = int(bundle.get("version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version != BUNDLE_VERSION:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "version", "expected": BUNDLE_VERSION},
        )
    meta = bundle.get("agent")
    manifest = bundle.get("manifest")
    if not isinstance(meta, Mapping) or not str(meta.get("name") or "").strip():
        raise AppError("VALIDATION_FAILED", details={"field": "agent.name"})
    if not isinstance(manifest, Mapping):
        raise AppError("VALIDATION_FAILED", details={"field": "manifest"})
    problems = list(capability_manifest.validate_manifest(manifest))
    problems.extend(capability_manifest.validate_against_registry(manifest))
    if problems:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "manifest", "problems": problems[:20]},
        )
    return {"agent": dict(meta), "manifest": dict(manifest)}


def _ids(manifest: Mapping[str, Any], key: str) -> list[str]:
    value = manifest.get(key)
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value]


def _validate_refs(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    manifest: Mapping[str, Any],
    workspace_root: Path | None,
) -> None:
    from polyopus.domains.skills import service as skills_service
    from polyopus.domains.tools import service as tools_service

    tools_service.ensure_builtin_tools(conn)
    known_tools = {
        str(row[0]) for row in conn.execute("SELECT tool_key FROM tools").fetchall()
    }
    missing_tools = [key for key in _ids(manifest, "tools") if key not in known_tools]

    library = (
        skills_service.all_skills(workspace_root, tenant_id=tenant_id)
        if workspace_root is not None else {}
    )
    missing_skills = [
        key for key in _ids(manifest, "skills") if key not in library
    ]

    kb_ids = _ids(manifest, "knowledge")
    found_kbs: set[str] = set()
    if kb_ids:
        marks = ",".join("?" for _ in kb_ids)
        found_kbs = {
            str(row[0]) for row in conn.execute(
                "SELECT kb_id FROM knowledge_bases WHERE tenant_id = ?"
                " AND deleted_at IS NULL" f" AND kb_id IN ({marks})",
                (tenant_id, *kb_ids),
            ).fetchall()
        }
    missing_kbs = [key for key in kb_ids if key not in found_kbs]

    connector_ids = _ids(manifest, "connectors")
    found_connectors: set[str] = set()
    if connector_ids:
        marks = ",".join("?" for _ in connector_ids)
        found_connectors = {
            str(row[0]) for row in conn.execute(
                "SELECT instance_id FROM connector_instances WHERE tenant_id = ?"
                f" AND instance_id IN ({marks})",
                (tenant_id, *connector_ids),
            ).fetchall()
        }
    missing_connectors = [
        key for key in connector_ids if key not in found_connectors
    ]

    channel_ids = _ids(manifest, "channels")
    found_channels: set[str] = set()
    if channel_ids:
        marks = ",".join("?" for _ in channel_ids)
        found_channels = {
            str(row[0]) for row in conn.execute(
                "SELECT channel_id FROM channels WHERE tenant_id = ?"
                f" AND channel_id IN ({marks})",
                (tenant_id, *channel_ids),
            ).fetchall()
        }
    missing_channels = [key for key in channel_ids if key not in found_channels]

    problems = {
        "tools": missing_tools,
        "skills": missing_skills,
        "knowledge": missing_kbs,
        "connectors": missing_connectors,
        "channels": missing_channels,
    }
    if any(problems.values()):
        missing = sorted(
            f"{kind}:{item}"
            for kind, items in problems.items() for item in items
        )
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "references",
                "unknown": {key: value for key, value in problems.items() if value},
                "missing": missing,
            },
        )


def _apply_subagents(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    manifest: Mapping[str, Any],
    by: str,
) -> None:
    from polyopus.domains.subagents import service as subagents_service

    raw_specs = manifest.get("subagentSpecs")
    specs = (
        {str(key): dict(value) for key, value in raw_specs.items()}
        if isinstance(raw_specs, Mapping) else {}
    )
    existing = {
        str(item["subagentId"]): item
        for item in subagents_service.list_subagents(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
    }
    # Rebuild exactly: create_agent seeds 通用子智能体, and update_subagent
    # cannot clear a model back to NULL, so delete then create is the honest
    # way to make the imported manifest byte-identical.
    for slug in sorted(existing):
        subagents_service.delete_subagent(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            subagent_id=slug, by=by,
        )
    for slug, spec in sorted(specs.items()):
        capabilities = spec.get("capabilities")
        subagents_service.create_subagent(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            slug=slug,
            name=str(spec.get("name") or slug),
            description=str(spec.get("description") or ""),
            instructions=str(spec.get("instructions") or ""),
            model=str(spec["model"]) if spec.get("model") else None,
            capabilities=(
                capabilities if isinstance(capabilities, Mapping) else None
            ),
            source="imported", by=by,
        )


def _apply_tools(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    manifest: Mapping[str, Any],
    by: str,
) -> None:
    from polyopus.domains.tools import service as tools_service

    tools_service.ensure_builtin_tools(conn)
    allowed = set(_ids(manifest, "tools"))
    keys = [
        str(row[0]) for row in conn.execute(
            "SELECT tool_key FROM tools ORDER BY tool_key",
        ).fetchall()
    ]
    tools_service.set_agent_bindings(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        items=[
            {"toolKey": key, "enabled": key in allowed, "config": {}}
            for key in keys
        ],
        by=by,
    )


def _internal_hash(manifest: Mapping[str, Any]) -> str:
    internal = {
        key: value for key, value in manifest.items()
        if key not in EXTERNAL_KEYS
    }
    return capability_manifest.capabilities_hash(internal)


def import_bundle(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    bundle: Mapping[str, Any],
    created_by: str,
    workspace_root: Path | None,
    name: str | None = None,
    by: str | None = None,
    keyring: secretbox.Keyring | None = None,
    require_signature: bool = False,
) -> dict[str, Any]:
    """Create a new expert from a bundle and publish it.

    External references (connectors/channels/memory) are validated to exist
    but are not re-bound: they belong to the target deployment. When a keyring
    is supplied, a present signature must verify; ``require_signature`` also
    rejects unsigned legacy packages (the ``.poly`` import endpoint does).
    """
    from polyopus.domains.skills import service as skills_service

    signature = bundle.get("signature")
    if keyring is not None:
        if signature is not None and not verify_bundle_signature(bundle, keyring):
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "signature",
                    "reason": "bundle_signature_invalid",
                },
            )
        if require_signature and signature is None:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "signature",
                    "reason": "bundle_signature_required",
                },
            )
    elif require_signature and signature is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "signature", "reason": "bundle_signature_required"},
        )
    parsed = _envelope(bundle)
    meta = parsed["agent"]
    manifest = parsed["manifest"]
    _validate_refs(
        conn, tenant_id=tenant_id, manifest=manifest,
        workspace_root=workspace_root,
    )

    actor = by or created_by
    created = agents_service.create_agent(
        conn, tenant_id=tenant_id, created_by=created_by,
        name=(name or str(meta["name"])).strip(),
        description=str(meta.get("description") or "") or None,
        model=str(meta.get("model") or "") or None,
        system_prompt=str(meta.get("systemPrompt") or ""),
        workspace_root=workspace_root,
    )
    agent_id = str(created["agentId"])
    try:
        agents_service.update_agent(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            description=str(meta.get("description") or ""),
            system_prompt=str(meta.get("systemPrompt") or ""),
            model=str(meta.get("model") or ""),
            mbti=str(meta.get("mbti") or "") or None,
            knowledge=_ids(manifest, "knowledge"),
            by=actor,
        )
        _apply_subagents(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            manifest=manifest, by=actor,
        )
        if _ids(manifest, "skills"):
            skills_service.set_agent_bindings(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                skill_ids=_ids(manifest, "skills"),
                enabled={key: True for key in _ids(manifest, "skills")},
                by=actor, workspace_root=workspace_root,
            )
        _apply_tools(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            manifest=manifest, by=actor,
        )
        agents_service.publish_agent(
            conn, tenant_id=tenant_id, agent_id=agent_id, by=actor,
            workspace_root=workspace_root,
        )
        imported = resolve_capabilities(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
    except Exception:
        try:
            agents_service.delete_agent(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                workspace_root=workspace_root, by=actor,
            )
        except Exception:  # noqa: BLE001 - keep the original import error
            pass
        raise

    imported_manifest = capability_manifest.build_manifest(imported)
    source_hash = capability_manifest.capabilities_hash(manifest)
    imported_hash = capability_manifest.capabilities_hash(imported_manifest)
    warnings = []
    if _ids(manifest, "connectors") or _ids(manifest, "channels"):
        warnings.append("连接器/通道属于外部引用，已校验但未重新绑定。")
    if signature is None:
        warnings.append("包未签名（旧版或手工构造），仅按内容校验导入。")
    return {
        "agentId": agent_id,
        "name": str(created["name"]),
        "versionId": imported.version_id,
        "capabilitiesHash": imported_hash,
        "sourceHash": source_hash,
        "hashMatched": _internal_hash(manifest) == _internal_hash(imported_manifest),
        "warnings": warnings,
    }


__all__ = [
    "BUNDLE_FORMAT", "BUNDLE_VERSION", "CAPABILITY_TIERS", "EXTERNAL_KEYS",
    "SIGNATURE_ALG", "dependencies_of", "export_bundle", "import_bundle",
    "sign_bundle", "verify_bundle_signature",
]

"""Copy / reset an expert's personalization configuration.

Memory *content* is never copied; only the per-user extraction settings can be
copied when the caller explicitly selects the memory module. Channels are
single-owner, so copying them moves the channel from the source expert to the
target expert and the response carries a warning.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents_service
from polyopus.domains.memory import api as memory_api
from polyopus.domains.subagents import service as subagents_service
from polyopus.platform.errors import AppError

MODULES = ("skills", "subagents", "tools", "plugins", "mbti", "channels", "memory")


def _clean_modules(raw: list[str]) -> list[str]:
    wanted: list[str] = []
    for item in raw:
        key = str(item).strip()
        if key not in MODULES:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "modules", "unknown": key},
            )
        if key not in wanted:
            wanted.append(key)
    if not wanted:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "modules", "reason": "required"},
        )
    return wanted


def copy_config(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    target_agent_id: str,
    source_agent_id: str,
    modules: list[str],
    workspace_root: Path | None,
    user_id: str,
    by: str = "system",
) -> dict[str, Any]:
    if source_agent_id == target_agent_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "sourceAgentId", "reason": "same_agent"},
        )
    agents_service.get_agent(
        conn, tenant_id=tenant_id, agent_id=target_agent_id,
    )
    source = agents_service.get_agent(
        conn, tenant_id=tenant_id, agent_id=source_agent_id,
    )
    selected = _clean_modules(modules)
    copied: dict[str, int] = {}
    skipped: dict[str, int] = {}
    warnings: list[str] = []

    for module in selected:
        if module == "skills":
            from polyopus.domains.skills import service as skills_service

            source_items = skills_service.agent_bindings(
                conn, tenant_id=tenant_id, agent_id=source_agent_id,
                workspace_root=workspace_root,
            )
            skill_ids = [str(item["skillId"]) for item in source_items]
            enabled = {
                str(item["skillId"]): bool(item["enabled"])
                for item in source_items
            }
            skills_service.set_agent_bindings(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
                skill_ids=skill_ids, enabled=enabled, by=by,
                workspace_root=workspace_root,
            )
            copied["skills"] = len(skill_ids)
        elif module == "subagents":
            source_items = subagents_service.list_subagents(
                conn, tenant_id=tenant_id, agent_id=source_agent_id,
            )
            target_items = subagents_service.list_subagents(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
            )
            existing_ids = {item["subagentId"] for item in target_items}
            existing_catalog = {
                item["catalogId"] for item in target_items if item["catalogId"]
            }
            count = 0
            skipped_count = 0
            for item in source_items:
                catalog_id = item.get("catalogId")
                if item["subagentId"] in existing_ids or (
                    catalog_id and catalog_id in existing_catalog
                ):
                    skipped_count += 1
                    continue
                subagents_service.create_subagent(
                    conn, tenant_id=tenant_id, agent_id=target_agent_id,
                    slug=item["subagentId"], name=item["name"],
                    description=item["description"], instructions=item["instructions"],
                    emoji=item["emoji"], color=item["color"],
                    model=item["model"], source=item["source"],
                    catalog_id=catalog_id,
                    catalog_version=item.get("catalogVersion"),
                    content_hash=item.get("catalogHash"),
                    by=by,
                )
                count += 1
            copied["subagents"] = count
            skipped["subagents"] = skipped_count
        elif module == "tools":
            from polyopus.domains.tools import service as tools_service

            source_items = tools_service.agent_bindings(
                conn, tenant_id=tenant_id, agent_id=source_agent_id,
            )["items"]
            tools_service.set_agent_bindings(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
                items=source_items,
            )
            copied["tools"] = len(source_items)
        elif module == "plugins":
            from polyopus.domains.plugins import service as plugins_service
            from polyopus.domains.tools import service as tools_service

            plugin_tools: set[str] = set()
            for plugin in plugins_service.list_plugins(
                conn, tenant_id=tenant_id,
            ):
                plugin_tools.update(str(key) for key in plugin["tools"])
            if not plugin_tools:
                copied["plugins"] = 0
                continue
            source_map = {
                item["toolKey"]: bool(item["enabled"])
                for item in tools_service.agent_bindings(
                    conn, tenant_id=tenant_id, agent_id=source_agent_id,
                )["items"]
            }
            target_items = tools_service.agent_bindings(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
            )["items"]
            changed = 0
            for item in target_items:
                if item["toolKey"] in plugin_tools:
                    item["enabled"] = source_map.get(
                        item["toolKey"], item["enabled"],
                    )
                    changed += 1
            tools_service.set_agent_bindings(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
                items=target_items,
            )
            copied["plugins"] = changed
        elif module == "mbti":
            value = str(source.get("mbti") or "")
            agents_service.update_agent(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
                mbti=value,
            )
            copied["mbti"] = 1 if value else 0
        elif module == "channels":
            from polyopus.domains.channels import service as channel_service

            source_channels = channel_service.list_agent_channels(
                conn, tenant_id=tenant_id, agent_id=source_agent_id,
            )
            channel_ids = [
                item["channelId"] for item in source_channels if item["enabled"]
            ]
            channel_service.set_agent_channels(
                conn, tenant_id=tenant_id, agent_id=target_agent_id,
                channel_ids=channel_ids, by=by,
            )
            copied["channels"] = len(channel_ids)
            if channel_ids:
                warnings.append(
                    "通道已从源专家转移到目标专家，源专家已解绑这些通道。"
                )
        elif module == "memory":
            settings = memory_api.get_settings(
                conn, tenant_id, user_id, source_agent_id,
            )
            memory_api.set_settings(
                conn, tenant_id, user_id, agent_id=target_agent_id,
                enabled=settings["enabled"],
                capture_mode=settings["captureMode"],
                idle_minutes=settings["idleMinutes"],
                interval_minutes=settings["intervalMinutes"],
                extractor_model=settings["extractorModel"],
            )
            copied["memory"] = 1

    return {
        "sourceAgentId": source_agent_id,
        "targetAgentId": target_agent_id,
        "modules": selected,
        "copied": copied,
        "skipped": skipped,
        "warnings": warnings,
    }


def reset_module(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    module: str,
    workspace_root: Path | None,
    user_id: str,
    by: str = "system",
) -> dict[str, Any]:
    agents_service.get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    if module not in MODULES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "module", "unknown": module},
        )
    cleared = 0
    if module == "skills":
        from polyopus.domains.skills import service as skills_service

        cleared = len(skills_service.agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        ))
        skills_service.set_agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            skill_ids=[], by=by, workspace_root=workspace_root,
        )
    elif module == "subagents":
        items = subagents_service.list_subagents(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
        for item in items:
            subagents_service.delete_subagent(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                subagent_id=item["subagentId"], by=by,
            )
        subagents_service.ensure_default_subagent(
            conn, tenant_id=tenant_id, agent_id=agent_id, by=by,
        )
        cleared = len(items)
    elif module == "tools":
        from polyopus.domains.tools import service as tools_service

        cleared = len(tools_service.agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )["items"])
        tools_service.set_agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id, items=[],
        )
    elif module == "plugins":
        from polyopus.domains.plugins import service as plugins_service
        from polyopus.domains.tools import service as tools_service

        plugin_tools: set[str] = set()
        for plugin in plugins_service.list_plugins(conn, tenant_id=tenant_id):
            plugin_tools.update(str(key) for key in plugin["tools"])
        items = tools_service.agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )["items"]
        for item in items:
            if item["toolKey"] in plugin_tools and item["enabled"]:
                item["enabled"] = False
                cleared += 1
        tools_service.set_agent_bindings(
            conn, tenant_id=tenant_id, agent_id=agent_id, items=items,
        )
    elif module == "mbti":
        agents_service.update_agent(
            conn, tenant_id=tenant_id, agent_id=agent_id, mbti="",
        )
        cleared = 1
    elif module == "channels":
        from polyopus.domains.channels import service as channel_service

        items = channel_service.list_agent_channels(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
        cleared = sum(1 for item in items if item["enabled"])
        channel_service.set_agent_channels(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            channel_ids=[], by=by,
        )
    elif module == "memory":
        memory_api.reset_settings(
            conn, tenant_id, user_id, agent_id,
        )
        cleared = 1
    conn.commit()
    return {"agentId": agent_id, "module": module, "cleared": cleared}

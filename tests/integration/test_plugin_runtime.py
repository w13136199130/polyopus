"""D3: signed MCP plugin runtime discovery, per-expert gating and calls."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.plugins import runtime
from polyopus.domains.plugins import service as plugins
from polyopus.domains.plugins import trust as plugin_trust
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
SECRET = "plugin-test-secret"
PLUGIN_ID = "example.echo.runtime"


def _manifest(**overrides: object) -> dict:
    manifest: dict[str, object] = {
        "id": PLUGIN_ID,
        "name": "Echo Runtime",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "polyopus.domains.plugins.example_mcp"],
            "cwd": str(ROOT),
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }
    manifest.update(overrides)
    return manifest


@dataclass(frozen=True)
class World:
    db: Path
    conn: sqlite3.Connection
    agent_id: str
    workspace: Path


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    db = tmp_path / "plugin.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="plugin-pass")
    admin = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin, name="插件专家",
        model="fake", system_prompt="x", workspace_root=workspace,
    )
    try:
        yield World(db=db, conn=conn, agent_id=str(agent["agentId"]),
                    workspace=workspace)
    finally:
        conn.close()


def _install(
    world: World, manifest: dict | None = None, *, overwrite: bool = False,
) -> dict:
    manifest = manifest or _manifest()
    return plugins.install_plugin(
        world.conn, tenant_id=TENANT, manifest=manifest,
        signature=plugins.sign_manifest(manifest, SECRET), secret_key=SECRET,
        overwrite=overwrite,
    )


def _enable_for_expert(world: World, key: str) -> None:
    world.conn.execute(
        "INSERT INTO tool_settings (tenant_id, agent_id, tool_key, enabled,"
        " config_json, updated_at) VALUES (?, ?, ?, 1, '{}', 0)",
        (TENANT, world.agent_id, key),
    )
    world.conn.commit()


def test_install_discovers_tools_and_calls_them(world: World) -> None:
    view = _install(world)
    assert view["status"] == "ready"
    assert view["runtimeKind"] == "mcp"
    assert view["runtimeReady"] is True
    assert view["tools"] == [f"plugin.{PLUGIN_ID}.echo"]

    row = world.conn.execute(
        "SELECT tool_key, wire_name FROM plugin_tools WHERE plugin_id = ?",
        (PLUGIN_ID,),
    ).fetchone()
    assert row is not None
    tool = world.conn.execute(
        "SELECT source, spec_json FROM tools WHERE tool_key = ?",
        (str(row["tool_key"]),),
    ).fetchone()
    assert tool is not None and str(tool["source"]) == "plugin"

    result = runtime.call_tool(
        world.conn, tenant_id=TENANT, plugin_id=PLUGIN_ID,
        tool_name="echo", arguments={"text": "hello"},
    )
    assert result["content"][0]["text"] == "hello"


def test_expert_must_enable_the_plugin_tool(world: World) -> None:
    _install(world)
    key = f"plugin.{PLUGIN_ID}.echo"
    without = engine._runtime_tools(
        world.conn, tenant_id=TENANT, workspace=world.workspace,
        agent_id=world.agent_id, session={},
    )
    assert key not in without

    _enable_for_expert(world, key)
    with_tool = engine._runtime_tools(
        world.conn, tenant_id=TENANT, workspace=world.workspace,
        agent_id=world.agent_id, session={},
    )
    assert key in with_tool
    assert with_tool[key].policy.risk == "high"
    assert with_tool[key].policy.side_effects is True
    assert with_tool[key].plugin is not None


def test_disabled_plugin_refuses_calls_and_disappears(world: World) -> None:
    _install(world)
    key = f"plugin.{PLUGIN_ID}.echo"
    _enable_for_expert(world, key)
    plugins.set_enabled(
        world.conn, tenant_id=TENANT, plugin_id=PLUGIN_ID, enabled=False,
    )
    with pytest.raises(AppError) as raised:
        runtime.call_tool(
            world.conn, tenant_id=TENANT, plugin_id=PLUGIN_ID,
            tool_name="echo", arguments={"text": "x"},
        )
    assert raised.value.code == "TOOL_DISABLED"
    assert engine._runtime_tools(
        world.conn, tenant_id=TENANT, workspace=world.workspace,
        agent_id=world.agent_id, session={},
    ).get(key) is None


def test_ed25519_public_key_trust_and_default_reject_unsigned(
    world: World,
) -> None:
    # External publishers without a strong sandbox backend are tested on the
    # manifest-only path here; executable third-party runtimes are rejected
    # unless container/wasm is available (see LV1-06A sandbox tests).
    manifest = _manifest(apiVersion="1.0")
    with pytest.raises(AppError) as unsigned:
        plugins.install_plugin(
            world.conn, tenant_id=TENANT, manifest=manifest,
            signature=None, secret_key=SECRET,
        )
    assert unsigned.value.code == "PLUGIN_SIGNATURE_INVALID"
    assert unsigned.value.details["reason"] == "unsigned"

    private_key, public_key = plugin_trust.generate_signing_keypair()
    signed = plugin_trust.sign_manifest(
        manifest, private_key, signer="publisher",
    )
    with pytest.raises(AppError) as untrusted:
        plugins.install_plugin(
            world.conn, tenant_id=TENANT, manifest=manifest,
            signature=signed, secret_key=SECRET, signer="publisher",
        )
    assert untrusted.value.code == "PLUGIN_SIGNATURE_INVALID"
    assert untrusted.value.details["reason"] == "untrusted_signer"

    view = plugins.install_plugin(
        world.conn, tenant_id=TENANT, manifest=manifest,
        signature=signed, secret_key=SECRET, signer="publisher",
        trusted_keys={"publisher": public_key},
    )
    assert view["signatureVerified"] is True
    assert view["trustState"] == "verified"
    assert view["signatureAlgorithm"] == "ed25519"
    assert view["signer"] == "publisher"

    tampered = _manifest(apiVersion="1.0", name="Tampered")
    with pytest.raises(AppError) as rejected:
        plugins.install_plugin(
            world.conn, tenant_id=TENANT, manifest=tampered,
            signature=signed, secret_key=SECRET, signer="publisher",
            trusted_keys={"publisher": public_key}, overwrite=True,
        )
    assert rejected.value.code == "PLUGIN_SIGNATURE_INVALID"
    assert rejected.value.details["reason"] == "bad_signature"


def test_legacy_signature_fails_closed_and_reload_reverifies(
    world: World,
) -> None:
    _install(world)
    key = f"plugin.{PLUGIN_ID}.echo"
    _enable_for_expert(world, key)
    world.conn.execute(
        "UPDATE plugins SET signature = ? WHERE plugin_id = ?",
        ("a" * 64, PLUGIN_ID),
    )
    world.conn.commit()
    view = next(
        item for item in plugins.list_plugins(world.conn, tenant_id=TENANT)
        if item["pluginId"] == PLUGIN_ID
    )
    assert view["trustState"] == "untrusted"
    assert view["signatureVerified"] is False
    with pytest.raises(AppError) as legacy:
        runtime.call_tool(
            world.conn, tenant_id=TENANT, plugin_id=PLUGIN_ID,
            tool_name="echo", arguments={"text": "x"},
        )
    assert legacy.value.code == "PLUGIN_SIGNATURE_INVALID"
    assert runtime.bindings(world.conn, tenant_id=TENANT) == []

    # Re-install a valid plugin, then tamper the stored manifest and reload.
    _install(world, overwrite=True)
    world.conn.execute(
        "UPDATE plugins SET manifest_json = json_set(manifest_json,"
        " '$.name', 'Tampered') WHERE plugin_id = ?", (PLUGIN_ID,),
    )
    world.conn.commit()
    plugins.reload_plugins(
        world.conn, tenant_id=TENANT, secret_key=SECRET,
    )
    reloaded = next(
        item for item in plugins.list_plugins(world.conn, tenant_id=TENANT)
        if item["pluginId"] == PLUGIN_ID
    )
    assert reloaded["status"] == "failed"
    assert reloaded["lastError"].startswith("signature_invalid:")
    assert reloaded["signatureVerified"] is False
    tool = world.conn.execute(
        "SELECT enabled_global FROM tools WHERE tool_key = ?", (key,),
    ).fetchone()
    assert tool is not None and int(tool["enabled_global"]) == 0


def test_runtime_path_env_and_timeout_limits(
    world: World, tmp_path: Path,
) -> None:
    package = tmp_path / "plugin-package"
    package.mkdir()
    base = {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "polyopus.domains.plugins.example_mcp"],
        "timeoutSeconds": 15,
    }
    escaped = _manifest(
        packagePath=str(package),
        runtime={**base, "cwd": ".."},
    )
    with pytest.raises(AppError) as cwd_escape:
        runtime.server_of(PLUGIN_ID, escaped)
    assert cwd_escape.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
    assert cwd_escape.value.details["reason"] == "unsafe_runtime_cwd"

    resolved = runtime.server_of(
        PLUGIN_ID, _manifest(
            packagePath=str(package), runtime={**base, "cwd": "."},
        ),
    )
    assert resolved.cwd == str(package.resolve())
    assert resolved.sandbox is True

    dangerous = _manifest(
        runtime={**base, "env": {"LD_PRELOAD": "/tmp/evil.so"}},
    )
    with pytest.raises(AppError) as env_denied:
        runtime.server_of(PLUGIN_ID, dangerous)
    assert env_denied.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
    assert env_denied.value.details["reason"] == "dangerous_env_name"

    bad_timeout = _manifest(runtime={**base, "timeoutSeconds": float("nan")})
    with pytest.raises(AppError) as timeout_denied:
        runtime.server_of(PLUGIN_ID, bad_timeout)
    assert timeout_denied.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
    assert timeout_denied.value.details["reason"] == "invalid_timeout"

    with pytest.raises(AppError) as invalid_install:
        plugins.install_plugin(
            world.conn, tenant_id=TENANT,
            manifest=_manifest(
                runtime={**base, "timeoutSeconds": 999},
            ),
            signature=plugins.sign_manifest(
                _manifest(runtime={**base, "timeoutSeconds": 999}), SECRET,
            ),
            secret_key=SECRET,
        )
    assert invalid_install.value.code == "PLUGIN_INVALID_ARCHIVE"
    assert invalid_install.value.details["reason"] == "out_of_range"


_SLOW_SERVER = """import json
import os
import sys
import time

def emit(request_id, result):
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": request_id, "result": result,
    }) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        emit(rid, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "slow", "version": "1.0.0"},
        })
    elif method == "tools/list":
        emit(rid, {"tools": [{
            "name": "env",
            "description": "return home or sleep",
            "inputSchema": {
                "type": "object",
                "properties": {"mode": {"type": "string"}},
            },
        }]})
    elif method == "tools/call":
        args = (msg.get("params") or {}).get("arguments") or {}
        if args.get("mode") == "sleep":
            time.sleep(5)
        emit(rid, {"content": [{
            "type": "text", "text": str(os.environ.get("HOME", "")),
        }]})
    elif rid is not None:
        emit(rid, {"content": []})
"""


def test_plugin_sandbox_home_and_timeout(
    world: World, tmp_path: Path,
) -> None:
    package = tmp_path / "slow-pkg"
    package.mkdir()
    (package / "server.py").write_text(_SLOW_SERVER, encoding="utf-8")
    manifest = _manifest(
        id="example.slow",
        name="Slow",
        packagePath=str(package),
        runtime={
            "transport": "stdio",
            "command": sys.executable,
            "args": ["server.py"],
            "cwd": ".",
            "timeoutSeconds": 1,
        },
        tools=["env"],
    )
    installed = plugins.install_plugin(
        world.conn, tenant_id=TENANT, manifest=manifest,
        signature=plugins.sign_manifest(manifest, SECRET),
        secret_key=SECRET,
    )
    assert installed["status"] == "ready"
    home = runtime.call_tool(
        world.conn, tenant_id=TENANT, plugin_id="example.slow",
        tool_name="env", arguments={},
    )
    assert "poly-plugin-" in home["content"][0]["text"]
    with pytest.raises(AppError) as timed_out:
        runtime.call_tool(
            world.conn, tenant_id=TENANT, plugin_id="example.slow",
            tool_name="env", arguments={"mode": "sleep"},
        )
    assert timed_out.value.code == "PLUGIN_CALL_FAILED"
    assert "timeout" in str(timed_out.value.details.get("message", "")).lower()


def test_bad_signature_and_broken_runtime_are_rejected(world: World) -> None:
    manifest = _manifest()
    with pytest.raises(AppError) as signed:
        plugins.install_plugin(
            world.conn, tenant_id=TENANT, manifest=manifest,
            signature="deadbeef", secret_key=SECRET,
        )
    assert signed.value.code == "PLUGIN_SIGNATURE_INVALID"

    broken = _manifest(
        id="example.broken", version="1.0.0",
        runtime={"transport": "stdio", "command": "definitely-not-a-command"},
    )
    with pytest.raises(AppError) as failed:
        plugins.install_plugin(
            world.conn, tenant_id=TENANT, manifest=broken,
            signature=plugins.sign_manifest(broken, SECRET),
            secret_key=SECRET,
        )
    assert failed.value.code == "PLUGIN_INSTALL_FAILED"
    assert world.conn.execute(
        "SELECT 1 FROM plugins WHERE plugin_id = 'example.broken'",
    ).fetchone() is None


def test_uninstall_removes_plugin_tools(world: World) -> None:
    _install(world)
    key = f"plugin.{PLUGIN_ID}.echo"
    plugins.uninstall_plugin(
        world.conn, tenant_id=TENANT, plugin_id=PLUGIN_ID,
    )
    assert world.conn.execute(
        "SELECT 1 FROM plugin_tools WHERE plugin_id = ?", (PLUGIN_ID,),
    ).fetchone() is None
    row = world.conn.execute(
        "SELECT enabled_global FROM tools WHERE tool_key = ?", (key,),
    ).fetchone()
    assert row is not None and int(row[0]) == 0


def test_new_expert_keeps_plugin_tools_disabled_by_default(
    world: World,
) -> None:
    from polyopus.domains.tools import service as tools_service

    _install(world)
    admin_id = str(world.conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    created = agents.create_agent(
        world.conn, tenant_id=TENANT, created_by=admin_id, name="默认关闭专家",
        model="fake", system_prompt="x", workspace_root=world.workspace,
    )
    bindings = {
        str(item["toolKey"]): bool(item["enabled"])
        for item in tools_service.agent_bindings(
            world.conn, tenant_id=TENANT, agent_id=str(created["agentId"]),
        )["items"]
    }
    plugin_key = f"plugin.{PLUGIN_ID}.echo"
    assert bindings[plugin_key] is False
    assert bindings["fs.read"] is True


def test_runtime_env_is_allowlisted_and_permissions_are_enforced() -> None:
    base_runtime = {
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "polyopus.domains.plugins.example_mcp"],
        "timeoutSeconds": 15,
    }
    manifest = _manifest(
        permissions=["tools:call", "env:PUBLIC_FLAG"],
        runtime={**base_runtime, "envVars": ["PUBLIC_FLAG"]},
    )
    server = runtime.server_of(
        PLUGIN_ID, manifest,
        extra_env={"PUBLIC_FLAG": "on", "STORED_SECRET": "must-not-leak"},
    )
    assert server.env["PUBLIC_FLAG"] == "on"
    assert "STORED_SECRET" not in server.env
    assert server.sandbox is True

    # Without an explicit envVars allowlist no tenant variable is injected.
    plain = runtime.server_of(
        PLUGIN_ID, _manifest(runtime=base_runtime),
        extra_env={"STORED_SECRET": "must-not-leak"},
    )
    assert "STORED_SECRET" not in plain.env

    with pytest.raises(AppError) as denied:
        runtime.server_of(PLUGIN_ID, _manifest(permissions=[]))
    assert denied.value.code == "FORBIDDEN"
    assert denied.value.details["reason"] == "plugin_permission_missing"

    http_without_network = _manifest(
        permissions=["tools:call"],
        runtime={
            "transport": "http",
            "url": "https://mcp.example.com/mcp",
        },
    )
    with pytest.raises(AppError) as network_denied:
        runtime.server_of(PLUGIN_ID, http_without_network)
    assert network_denied.value.code == "FORBIDDEN"
    assert network_denied.value.details["permission"] == "network"


# T-PLUG-01


def test_api_installs_the_runtime_example(world: World) -> None:
    settings = Settings(
        db_path=world.db, secret_key=SECRET, access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "plugin-pass",
        })
        assert login.status_code == 200, login.text
        installed = client.post("/api/v1/plugins/examples/install-runtime")
        assert installed.status_code == 200, installed.text
        assert installed.json()["runtimeReady"] is True
        listed = client.get("/api/v1/plugins")
    assert listed.status_code == 200
    assert any(item["runtimeReady"] for item in listed.json()["items"])

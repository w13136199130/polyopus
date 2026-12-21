"""LV1-06A: plugin permissions, revocation, dependencies, sandbox and audit."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.plugins import dependencies, permissions, revocations, runtime, trust
from polyopus.domains.plugins import service as plugins
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
SECRET = "lv1-06a-secret"
PASSWORD = "plugin-pass"


def _manifest(
    plugin_id: str = "lv1.echo", *, version: str = "1.0.0",
    permissions_list: list[str] | None = None,
    runtime_cfg: dict | None = None,
    **extra: object,
) -> dict:
    manifest: dict[str, object] = {
        "id": plugin_id,
        "name": "LV1 Echo",
        "version": version,
        "apiVersion": "2.0",
        "permissions": (
            list(permissions_list)
            if permissions_list is not None else ["tools:call"]
        ),
        "runtime": runtime_cfg or {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "polyopus.domains.plugins.example_mcp"],
            "cwd": str(ROOT),
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }
    manifest.update(extra)
    return manifest


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db = tmp_path / "plugin-lv1.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    runtime.configure_sandbox_mode("auto")
    settings = Settings(
        db_path=db, secret_key=SECRET, access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        data_dir=tmp_path / "data", workspace_dir=tmp_path / "workspace",
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, db


def _install(
    conn, manifest: dict, *, signer: str = "local",
    signing_key: str = SECRET,
    trusted_keys: dict[str, str] | None = None,
    overwrite: bool = False,
) -> dict:
    return plugins.install_plugin(
        conn, tenant_id="default", manifest=manifest,
        signature=plugins.sign_manifest(manifest, signing_key, signer),
        secret_key=SECRET, signer=signer, trusted_keys=trusted_keys,
        overwrite=overwrite,
    )


def _conn(client: TestClient):
    return m.connect(client.app.state.settings.resolved_db_path())


def test_missing_network_fs_env_permissions_are_rejected(
    world: tuple[TestClient, Path],
) -> None:
    client, _db = world
    conn = _conn(client)
    try:
        # HTTP runtime without network permission.
        http_missing = _manifest(
            "lv1.http", permissions_list=["tools:call"],
            runtime_cfg={"transport": "http", "url": "https://api.example.com/mcp"},
        )
        with pytest.raises(AppError) as net:
            _install(conn, http_missing)
        assert net.value.code == "PLUGIN_INVALID_ARCHIVE"
        assert net.value.details["reason"] == "network_permission_required"

        # Allowlisted host works; unlisted host is rejected; missing allowlist
        # fails closed for HTTP runtimes.
        http_ok = _manifest(
            "lv1.http", permissions_list=["tools:call", "network:api.example.com"],
            runtime_cfg={"transport": "http", "url": "https://api.example.com/mcp"},
        )
        server = runtime.server_of("lv1.http", http_ok, signer="local")
        assert server.allowed_hosts == ("api.example.com",)
        other = _manifest(
            "lv1.http",
            permissions_list=["tools:call", "network:api.example.com"],
            runtime_cfg={"transport": "http", "url": "https://evil.example/mcp"},
        )
        with pytest.raises(AppError) as host_denied:
            runtime.server_of("lv1.http", other, signer="local")
        assert host_denied.value.code == "FORBIDDEN"
        assert host_denied.value.details["reason"] == "network_host_not_allowed"
        bare_network = _manifest(
            "lv1.http", permissions_list=["tools:call", "network"],
            runtime_cfg={"transport": "http", "url": "https://api.example.com/mcp"},
        )
        with pytest.raises(AppError) as no_allowlist:
            runtime.server_of("lv1.http", bare_network, signer="local")
        assert no_allowlist.value.details["reason"] == "network_allowlist_required"

        # envVars require an explicit env permission.
        env_missing = _manifest(
            "lv1.env",
            runtime_cfg={
                "transport": "stdio", "command": sys.executable,
                "args": ["-m", "polyopus.domains.plugins.example_mcp"],
                "envVars": ["PUBLIC_FLAG"], "timeoutSeconds": 15,
            },
        )
        with pytest.raises(AppError) as env_denied:
            _install(conn, env_missing)
        assert env_denied.value.code == "PLUGIN_INVALID_ARCHIVE"
        assert env_denied.value.details["reason"] == "env_permission_required"
        assert env_denied.value.details["envVar"] == "PUBLIC_FLAG"
        env_ok = _manifest(
            "lv1.env", permissions_list=["tools:call", "env:PUBLIC_FLAG"],
            runtime_cfg=env_missing["runtime"],
        )
        server = runtime.server_of(
            "lv1.env", env_ok, signer="local",
            extra_env={"PUBLIC_FLAG": "on", "SECRET": "must-not-leak"},
        )
        assert server.env == {"PUBLIC_FLAG": "on"}

        # Explicit task workspace access requires fs permission.
        fs_missing = _manifest(
            "lv1.fs",
            runtime_cfg={**_manifest()["runtime"], "workspaceAccess": "write"},
        )
        with pytest.raises(AppError) as fs_denied:
            _install(conn, fs_missing)
        assert fs_denied.value.code == "PLUGIN_INVALID_ARCHIVE"
        assert fs_denied.value.details["reason"] == "fs_permission_required"
        assert fs_denied.value.details["permission"] == "fs:workspace:read"
        fs_ok = _manifest(
            "lv1.fs",
            permissions_list=[
                "tools:call", "fs:plugin:read",
                "fs:workspace:read", "fs:workspace:write",
            ],
            runtime_cfg={**_manifest()["runtime"], "workspaceAccess": "write"},
        )
        view = _install(conn, fs_ok)
        assert view["permissionSummary"]["fsWorkspaceWrite"] is True
        # Direct server_of also fails closed when permissions are removed.
        with pytest.raises(AppError) as fs_direct:
            runtime.server_of("lv1.fs", fs_missing, signer="local")
        assert fs_direct.value.code == "FORBIDDEN"
        assert fs_direct.value.details["permission"] == "fs:workspace:read"
    finally:
        conn.close()


def test_revoked_plugin_is_rejected_and_unrevoked(
    world: tuple[TestClient, Path],
) -> None:
    client, _db = world
    conn = _conn(client)
    try:
        _install(conn, _manifest())
        result = runtime.call_tool(
            conn, tenant_id="default", plugin_id="lv1.echo",
            tool_name="echo", arguments={"text": "hello"},
        )
        assert result["content"][0]["text"] == "hello"
    finally:
        conn.close()

    revoked = client.patch("/api/v1/plugins/lv1.echo", json={
        "revoked": True, "reason": "security incident",
    })
    assert revoked.status_code == 200, revoked.text
    body = revoked.json()
    assert body["revoked"] is True
    assert body["status"] == "disabled"
    assert body["revocationReason"] == "security incident"
    assert body["isolationLevel"] == "process"
    assert body["sandboxMode"] == "process"

    conn = _conn(client)
    try:
        with pytest.raises(AppError) as denied:
            runtime.call_tool(
                conn, tenant_id="default", plugin_id="lv1.echo",
                tool_name="echo", arguments={"text": "nope"},
            )
        assert denied.value.code == "PLUGIN_REVOKED"
        assert runtime.bindings(conn, tenant_id="default") == []
        with pytest.raises(AppError) as reenabled:
            plugins.set_enabled(
                conn, tenant_id="default", plugin_id="lv1.echo", enabled=True,
            )
        assert reenabled.value.code == "PLUGIN_REVOKED"
        with pytest.raises(AppError) as reinstall:
            _install(conn, _manifest(), overwrite=True)
        assert reinstall.value.code == "PLUGIN_REVOKED"

        rows = conn.execute(
            "SELECT result, detail_json FROM audit_log WHERE action = 'plugin.call'"
            " ORDER BY id DESC",
        ).fetchall()
        assert rows
        texts = [(str(row["result"]), str(row["detail_json"])) for row in rows]
        assert any(result == "denied" for result, _ in texts)
        joined = " ".join(text for _, text in texts)
        assert "isolationLevel" in joined and "sandboxMode" in joined
        assert "nope" not in joined and SECRET not in joined
    finally:
        conn.close()

    restored = client.patch("/api/v1/plugins/lv1.echo", json={"revoked": False})
    assert restored.status_code == 200, restored.text
    assert restored.json()["revoked"] is False
    conn = _conn(client)
    try:
        result = runtime.call_tool(
            conn, tenant_id="default", plugin_id="lv1.echo",
            tool_name="echo", arguments={"text": "again"},
        )
        assert result["content"][0]["text"] == "again"
    finally:
        conn.close()


def test_version_specific_revocation_and_reload_fail_closed(
    world: tuple[TestClient, Path],
) -> None:
    client, _db = world
    conn = _conn(client)
    try:
        _install(conn, _manifest(version="1.0.0"))
        revocations.revoke_plugin(
            conn, tenant_id="default", plugin_id="lv1.echo",
            version="1.0.0", reason="bad release", by="admin",
        )
        reloaded = plugins.reload_plugins(
            conn, tenant_id="default", secret_key=SECRET,
        )
        item = next(row for row in reloaded if row["pluginId"] == "lv1.echo")
        assert item["revoked"] is True
        assert item["status"] == "disabled"
        # A newer version is not blocked by a version-specific revocation.
        view = _install(conn, _manifest(version="1.1.0"), overwrite=True)
        assert view["revoked"] is False
        assert view["version"] == "1.1.0"
        with pytest.raises(AppError) as lower:
            _install(conn, _manifest(version="1.0.0"), overwrite=True)
        assert lower.value.code == "PLUGIN_REVOKED"
    finally:
        conn.close()


def test_dependencies_missing_mismatch_and_transitive(
    world: tuple[TestClient, Path],
) -> None:
    client, _db = world
    conn = _conn(client)
    try:
        dependent = _manifest(
            "lv1.dependent", dependencies={"lv1.base": ">=2.0.0"},
        )
        with pytest.raises(AppError) as missing:
            _install(conn, dependent)
        assert missing.value.code == "PLUGIN_DEPENDENCY_MISSING"
        assert missing.value.details["issues"][0]["reason"] == "missing"

        _install(conn, _manifest("lv1.base", version="1.5.0"))
        with pytest.raises(AppError) as mismatch:
            _install(conn, dependent)
        assert mismatch.value.code == "PLUGIN_DEPENDENCY_MISSING"
        assert mismatch.value.details["issues"][0]["reason"] == "version_mismatch"

        dependent_ok = _manifest(
            "lv1.dependent", dependencies={"lv1.base": "^1.0.0"},
        )
        view = _install(conn, dependent_ok)
        assert view["dependencies"] == {"lv1.base": "^1.0.0"}
        plugins.set_enabled(
            conn, tenant_id="default", plugin_id="lv1.base", enabled=False,
        )
        with pytest.raises(AppError) as disabled_dep_call:
            runtime.call_tool(
                conn, tenant_id="default", plugin_id="lv1.dependent",
                tool_name="echo", arguments={"text": "dep"},
            )
        assert disabled_dep_call.value.code == "PLUGIN_DEPENDENCY_MISSING"
        assert disabled_dep_call.value.details["issues"][0]["reason"] == "not_enabled"
        with pytest.raises(AppError) as disabled_dep:
            _install(conn, _manifest(
                "lv1.other", dependencies={"lv1.base": "^1.0.0"},
            ))
        assert disabled_dep.value.code == "PLUGIN_DEPENDENCY_MISSING"
        assert disabled_dep.value.details["issues"][0]["reason"] == "not_enabled"
    finally:
        conn.close()


def test_sandbox_mode_rejects_third_party_and_unavailable_backends(
    world: tuple[TestClient, Path],
) -> None:
    client, _db = world
    conn = _conn(client)
    try:
        local = _install(conn, _manifest())
        assert local["sandboxMode"] == "process"
        assert local["isolationLevel"] == "process"
        assert local["osSandboxed"] is False

        private_key, public_key = trust.generate_signing_keypair()
        external = _manifest("lv1.external")
        with pytest.raises(AppError) as third_party:
            _install(
                conn, external, signer="publisher",
                signing_key=private_key,
                trusted_keys={"publisher": public_key},
            )
        assert third_party.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
        assert third_party.value.details["reason"] == "sandbox_mode_insufficient"
        assert third_party.value.details["thirdParty"] is True

        runtime.configure_sandbox_mode("process")
        with pytest.raises(AppError) as explicit_process:
            runtime.server_of("lv1.external", external, signer="publisher")
        assert explicit_process.value.details["reason"] == "sandbox_mode_insufficient"

        runtime.configure_sandbox_mode("container")
        with pytest.raises(AppError) as no_container:
            runtime.server_of("lv1.echo", _manifest(), signer="local")
        assert no_container.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
        assert no_container.value.details["reason"] == "sandbox_backend_unavailable"
    finally:
        runtime.configure_sandbox_mode("auto")
        conn.close()


def test_call_time_signature_tamper_is_rejected_and_audited(
    world: tuple[TestClient, Path],
) -> None:
    client, _db = world
    conn = _conn(client)
    try:
        _install(conn, _manifest())
        conn.execute(
            "UPDATE plugins SET manifest_json = json_set(manifest_json,"
            " '$.name', 'Tampered After Install') WHERE plugin_id = 'lv1.echo'",
        )
        conn.commit()
        with pytest.raises(AppError) as invalid:
            runtime.call_tool(
                conn, tenant_id="default", plugin_id="lv1.echo",
                tool_name="echo", arguments={"text": "x"},
            )
        assert invalid.value.code == "PLUGIN_SIGNATURE_INVALID"
        assert invalid.value.details["reason"] == "bad_signature"
        row = conn.execute(
            "SELECT result, detail_json FROM audit_log WHERE action = 'plugin.call'"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
        assert row is not None and str(row["result"]) == "denied"
        assert "isolationLevel" in str(row["detail_json"])
    finally:
        conn.close()


def test_permission_parser_and_dependency_version_ranges() -> None:
    parsed = permissions.parse_permissions({
        "permissions": [
            "tools:call", "network:api.example.com,*.internal.example",
            "env:FLAG", "fs:workspace:write",
        ],
        "runtime": {"networkAllowlist": ["cdn.example.com"]},
    })
    assert parsed.allows_network_host("api.example.com")
    assert parsed.allows_network_host("sub.internal.example")
    assert parsed.allows_network_host("cdn.example.com")
    assert not parsed.allows_network_host("evil.example")
    assert parsed.allows_env("FLAG")
    assert not parsed.allows_env("OTHER")
    assert parsed.fs_workspace_write is True
    assert dependencies.version_satisfies("1.2.3", "^1.0.0")
    assert not dependencies.version_satisfies("2.0.0", "^1.0.0")
    assert dependencies.version_satisfies("1.2.3", ">=1.0.0 <2.0.0")
    with pytest.raises(ValueError):
        dependencies.parse_dependencies({"dependencies": {"x": "not-a-range"}})

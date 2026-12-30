"""LV1-06C: high-assurance WASM/gVisor backends and native plugin market."""

from __future__ import annotations

import base64
import io
import json
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.plugins import integrity, runtime, sandbox
from polyopus.domains.plugins import service as plugins
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
SECRET = "lv1-06c-secret"
PASSWORD = "plugin-pass"


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (
        "POLY_PLUGIN_SANDBOX_BACKEND",
        "POLY_PLUGIN_SANDBOX_OCI_RUNTIME",
        "POLY_PLUGIN_WASM_BACKEND",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sandbox, "_LIMITS", sandbox._LIMITS)
    sandbox.reset_probe_cache()
    runtime.configure_sandbox_mode("auto")
    try:
        yield
    finally:
        runtime.configure_sandbox_mode("auto")
        sandbox.reset_probe_cache()


def _wasm_manifest(
    plugin_id: str = "lv1.wasm",
    *,
    permissions: list[str] | None = None,
    runtime_cfg: dict[str, Any] | None = None,
    **extra: object,
) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "id": plugin_id,
        "name": "WASM Plugin",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "permissions": permissions or ["tools:call"],
        "runtime": runtime_cfg or {
            "transport": "wasm",
            "wasmModule": "plugin.wasm",
            "args": ["--flag"],
            "timeoutSeconds": 10,
        },
        "tools": ["run"],
    }
    manifest.update(extra)
    return manifest


def _policy(
    tmp_path: Path,
    *,
    backend: str,
    sandbox_mode: str,
    isolation_level: str,
    workspace_write: bool = False,
    network_allowed: bool = False,
) -> sandbox.SandboxPolicy:
    package = tmp_path / "pkg"
    workspace = tmp_path / "ws"
    package.mkdir(exist_ok=True)
    workspace.mkdir(exist_ok=True)
    return sandbox.SandboxPolicy(
        plugin_id="lv1.wasm",
        backend=backend,
        sandbox_mode=sandbox_mode,
        isolation_level=isolation_level,
        package_dir=package,
        workspace_dir=workspace,
        workspace_write=workspace_write,
        network_allowed=network_allowed,
        network_allowlist=("api.example.com",) if network_allowed else (),
        memory_mb=128,
        cpu_seconds=15,
        max_processes=8,
        timeout_seconds=5,
    )


def _zip_base64(manifest: dict[str, Any], files: dict[str, bytes | str]) -> str:
    manifest["contentSha256"] = integrity.digest_files({
        name: content if isinstance(content, bytes) else content.encode("utf-8")
        for name, content in files.items()
    })
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("package/manifest.json", json.dumps(manifest))
        for name, content in files.items():
            archive.writestr(f"package/{name}", content)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _option(cmd: list[str], flag: str) -> str:
    return cmd[cmd.index(flag) + 1]


def test_wasm_backend_probe_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = _wasm_manifest()
    monkeypatch.setenv("POLY_PLUGIN_WASM_BACKEND", "none")
    assert sandbox.wasm_backend() == ""
    assert sandbox.sandbox_backend_available("wasm") is False
    assert sandbox.effective_backend("wasm", internal=True) == (
        "wasm", "", "none", "sandbox_backend_unavailable",
    )
    with pytest.raises(AppError) as blocked:
        runtime.resolve_isolation(
            "lv1.wasm", manifest, signer="local", raise_on_block=True,
        )
    assert blocked.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
    assert blocked.value.details["reason"] == "sandbox_backend_unavailable"
    assert "wasm" not in blocked.value.details["available"]

    monkeypatch.setenv("POLY_PLUGIN_WASM_BACKEND", "wasmtime")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/wasmtime" if name == "wasmtime" else "",
    )
    assert sandbox.wasm_backend() == "wasmtime"
    assert sandbox.sandbox_backend_available("wasm") is True
    assert "wasm" in sandbox.available_sandbox_modes()
    assert sandbox.effective_backend("wasm", internal=False) == (
        "wasm", "wasmtime", "wasm", "",
    )
    isolation = runtime.resolve_isolation(
        "lv1.wasm", manifest, signer="publisher", raise_on_block=True,
    )
    assert isolation["sandboxMode"] == "wasm"
    assert isolation["isolationLevel"] == "wasm"
    assert isolation["osSandboxed"] is True
    assert isolation["backend"] == "wasmtime"


def test_build_wasm_command_capability_flags_and_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_WASM_BACKEND", "wasmtime")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/wasmtime" if name == "wasmtime" else "",
    )
    package = tmp_path / "pkg"
    workspace = tmp_path / "ws"
    package.mkdir()
    workspace.mkdir()
    bare = plugins.market_manifest(
        {"id": "wasm.bare", "name": "Bare", "version": "1.0.0", "tools": []},
    )  # unrelated manifest shape smoke
    assert bare["apiVersion"] == "2.0"

    manifest = _wasm_manifest("wasm.bare")
    policy = sandbox.build_policy(
        "wasm.bare", manifest, signer="local",
        package_dir=package, workspace_dir=workspace,
    )
    assert policy.backend == "wasmtime"
    assert policy.sandbox_mode == "wasm"
    assert policy.isolation_level == "wasm"
    assert policy.fs_plugin_read is False
    assert policy.workspace_dir is None
    cmd = sandbox.build_wasm_command(
        [str(package / "plugin.wasm"), "arg1"],
        env={"PUBLIC_FLAG": "1", "HOME": "/host/home"},
        policy=policy, backend="wasmtime",
    )
    assert cmd[:2] == ["/usr/bin/wasmtime", "run"]
    assert "--dir" not in cmd
    assert cmd[-2:] == [str(package / "plugin.wasm"), "arg1"]
    env_values = [
        cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "--env"
    ]
    assert "PUBLIC_FLAG=1" in env_values
    assert "HOME=/tmp" in env_values
    assert "POLY_PLUGIN_SANDBOX=wasmtime" in env_values
    assert "POLY_PLUGIN_ISOLATION=wasm" in env_values

    granted = _wasm_manifest(
        "wasm.fs",
        permissions=[
            "tools:call", "fs:plugin:read", "fs:workspace:read",
        ],
        runtime={
            "transport": "wasm",
            "wasmModule": "plugin.wasm",
            "workspaceAccess": "read",
            "timeoutSeconds": 10,
        },
    )
    granted_policy = sandbox.build_policy(
        "wasm.fs", granted, signer="local",
        package_dir=package, workspace_dir=workspace,
    )
    assert granted_policy.fs_plugin_read is True
    assert granted_policy.workspace_dir == workspace.resolve()
    granted_cmd = sandbox.build_wasm_command(
        [str(package / "plugin.wasm")], env={},
        policy=granted_policy, backend="wasmtime",
    )
    dirs = [
        granted_cmd[i + 1] for i in range(len(granted_cmd) - 1)
        if granted_cmd[i] == "--dir"
    ]
    assert dirs == [str(package), str(workspace)]

    network_manifest = _wasm_manifest(
        "wasm.net", permissions=["tools:call", "network"],
    )
    with pytest.raises(AppError) as no_net:
        sandbox.build_policy(
            "wasm.net", network_manifest, signer="local",
            package_dir=package,
        )
    assert no_net.value.details["reason"] == "wasm_network_unsupported"

    # The builder never injects network flags or a host filesystem preopen
    # unless the manifest explicitly grants them.
    assert not any(
        token in granted_cmd for token in (
            "--socket", "--network", "--allow-network", "/etc",
        )
    )


def test_wasm_server_of_runner_and_module_path_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_WASM_BACKEND", "wasmtime")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/wasmtime" if name == "wasmtime" else "",
    )
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "plugin.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
    manifest = _wasm_manifest(packagePath=str(package))
    server = runtime.server_of(
        "lv1.wasm", manifest, signer="publisher",
    )
    assert server.transport == "stdio"
    assert server.command == str((package / "plugin.wasm").resolve())
    assert server.args == ("--flag",)
    assert isinstance(server.sandbox_runner, sandbox.WasmRunner)
    assert server.sandbox_policy is not None
    assert server.sandbox_policy.backend == "wasmtime"
    assert server.sandbox_policy.sandbox_mode == "wasm"

    escaped = _wasm_manifest(
        "lv1.wasm.escape",
        runtime={
            "transport": "wasm",
            "wasmModule": "../outside.wasm",
            "timeoutSeconds": 10,
        },
        packagePath=str(package),
    )
    with pytest.raises(AppError) as unsafe:
        runtime.server_of("wasm.escape", escaped, signer="local")
    assert unsafe.value.details["reason"] == "unsafe_runtime_module"

    missing = _wasm_manifest(
        "lv1.wasm.missing",
        runtime={
            "transport": "wasm",
            "wasmModule": "missing.wasm",
            "timeoutSeconds": 10,
        },
        packagePath=str(package),
    )
    with pytest.raises(AppError) as absent:
        runtime.server_of("wasm.missing", missing, signer="local")
    assert absent.value.details["reason"] == "wasm_module_missing"

    monkeypatch.setenv("POLY_PLUGIN_WASM_BACKEND", "none")
    with pytest.raises(AppError) as unavailable:
        runtime.server_of("lv1.wasm", manifest, signer="publisher")
    assert unavailable.value.details["reason"] == "sandbox_backend_unavailable"


def test_gvisor_and_kata_oci_runtime_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "docker")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/docker" if name == "docker" else "",
    )
    monkeypatch.setattr(sandbox, "_docker_daemon", lambda binary: True)
    monkeypatch.setattr(
        sandbox, "_oci_runtimes",
        lambda binary: {"runc": {}, "runsc": {"path": "/usr/bin/runsc"}},
    )
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == "docker:runsc"
    assert sandbox.effective_backend("container", internal=False) == (
        "container", "docker:runsc", "gvisor", "",
    )

    runtime.configure_sandbox_mode("container")
    isolation = runtime.resolve_isolation(
        "lv1.gvisor", {
            "id": "lv1.gvisor", "version": "1.0.0", "apiVersion": "2.0",
            "permissions": ["tools:call"],
            "runtime": {"transport": "stdio", "command": sys.executable},
        }, signer="publisher", raise_on_block=True,
    )
    assert isolation["sandboxMode"] == "container"
    assert isolation["isolationLevel"] == "gvisor"
    assert isolation["osSandboxed"] is True
    assert isolation["backend"] == "docker:runsc"

    policy = _policy(
        tmp_path, backend="docker:runsc", sandbox_mode="container",
        isolation_level="gvisor",
    )
    cmd = sandbox.build_container_command(
        [sys.executable, str(policy.package_dir / "server.py")],
        env={"PUBLIC_FLAG": "1"}, policy=policy,
        image="python:3.12-slim",
    )
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert "--runtime" in cmd and _option(cmd, "--runtime") == "runsc"
    assert "--read-only" in cmd
    assert _option(cmd, "--network") == "none"
    runner = sandbox.runner_for_backend(
        "docker:runsc", mode="container", isolation_level="gvisor",
    )
    assert isinstance(runner, sandbox.ContainerRunner)
    assert runner.isolation_level == "gvisor"

    monkeypatch.setattr(
        sandbox, "_oci_runtimes", lambda binary: {"runc": {}},
    )
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_OCI_RUNTIME", "runsc")
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == ""
    assert sandbox.effective_backend("container", internal=True)[3] == (
        "sandbox_backend_unavailable"
    )

    monkeypatch.delenv("POLY_PLUGIN_SANDBOX_OCI_RUNTIME")
    monkeypatch.setattr(
        sandbox, "_oci_runtimes",
        lambda binary: {"kata-runtime": {}},
    )
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == "docker:kata-runtime"
    assert sandbox.effective_backend("container", internal=True)[2] == "vm"


@pytest.fixture()
def market_client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "market.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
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
        yield client


def test_market_update_metadata_and_package_preflight(
    market_client: TestClient, tmp_path: Path,
) -> None:
    client = market_client
    market = client.get("/api/v1/plugins/market").json()
    unit = next(item for item in market["items"] if item["id"] == "unit-convert")
    assert unit["latestVersion"] == unit["version"]
    assert unit["updateAvailable"] is False

    installed = client.post("/api/v1/plugins/market/unit-convert/install")
    assert installed.status_code == 200, installed.text
    db_path = client.app.state.settings.resolved_db_path()
    conn = m.connect(db_path)
    try:
        conn.execute(
            "UPDATE plugins SET version = '0.0.9' WHERE plugin_id = ?",
            ("unit-convert",),
        )
        conn.commit()
    finally:
        conn.close()
    market_after = client.get("/api/v1/plugins/market").json()
    unit_after = next(
        item for item in market_after["items"] if item["id"] == "unit-convert"
    )
    assert unit_after["installed"] is True
    assert unit_after["installedVersion"] == "0.0.9"
    assert unit_after["latestVersion"] == unit_after["version"]
    assert unit_after["updateAvailable"] is True

    manifest = {
        "id": "market.preflight",
        "name": "Preflight Plugin",
        "version": "1.2.0",
        "apiVersion": "2.0",
        "description": "native market package",
        "category": "工具",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["server.py"],
            "cwd": ".",
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }
    payload = _zip_base64(manifest, {"server.py": "print('ok')\n"})
    signature = plugins.sign_manifest(manifest, SECRET)
    validated = client.post("/api/v1/plugins/market/validate", json={
        "filename": "preflight.zip",
        "contentBase64": payload,
        "signature": signature,
        "signer": "local",
    })
    assert validated.status_code == 200, validated.text
    report = validated.json()
    assert report["valid"] is True
    assert report["pluginId"] == "market.preflight"
    assert report["version"] == "1.2.0"
    assert report["runtimeTransport"] == "stdio"
    assert report["tools"] == ["echo"]
    assert report["files"] == 2
    assert report["signatureVerified"] is True
    assert len(report["archiveSha256"]) == 64
    assert len(report["manifestSha256"]) == 64
    assert report["sandboxMode"] in ("process", "container")
    # Preflight must never install or mutate plugin state.
    assert not any(
        item["pluginId"] == "market.preflight"
        for item in client.get("/api/v1/plugins").json()["items"]
    )

    unsigned = client.post("/api/v1/plugins/market/validate", json={
        "filename": "preflight.zip",
        "contentBase64": payload,
        "signer": "local",
    })
    assert unsigned.status_code == 403, unsigned.text
    assert unsigned.json()["error"]["code"] == "PLUGIN_SIGNATURE_INVALID"
    assert unsigned.json()["error"]["details"]["reason"] == "unsigned"

    wasm_manifest = _wasm_manifest(
        "market.wasm.missing",
        runtime={
            "transport": "wasm",
            "wasmModule": "missing.wasm",
            "timeoutSeconds": 10,
        },
    )
    wasm_payload = _zip_base64(wasm_manifest, {"readme.txt": "no module"})
    wasm_sig = plugins.sign_manifest(wasm_manifest, SECRET)
    missing = client.post("/api/v1/plugins/market/validate", json={
        "filename": "wasm-missing.zip",
        "contentBase64": wasm_payload,
        "signature": wasm_sig,
        "signer": "local",
    })
    assert missing.status_code == 400, missing.text
    assert missing.json()["error"]["code"] == "PLUGIN_INVALID_ARCHIVE"
    assert missing.json()["error"]["details"]["reason"] == "runtime_file_missing"

    wasm_ok_manifest = _wasm_manifest("market.wasm.ok")
    wasm_ok_payload = _zip_base64(
        wasm_ok_manifest,
        {"plugin.wasm": b"\x00asm\x01\x00\x00\x00"},
    )
    wasm_ok_sig = plugins.sign_manifest(wasm_ok_manifest, SECRET)
    wasm_report = client.post("/api/v1/plugins/market/validate", json={
        "filename": "wasm-ok.zip",
        "contentBase64": wasm_ok_payload,
        "signature": wasm_ok_sig,
        "signer": "local",
    })
    assert wasm_report.status_code == 200, wasm_report.text
    assert wasm_report.json()["runtimeTransport"] == "wasm"
    assert wasm_report.json()["sandboxMode"] == "wasm"
    assert wasm_report.json()["sandboxBlockedReason"] == (
        "sandbox_backend_unavailable"
    )


def test_native_market_package_runs_in_child_not_host(
    market_client: TestClient, tmp_path: Path,
) -> None:
    marker = tmp_path / "host-import.txt"
    module_name = "market_host_guard"
    server_code = (
        "import json, os, pathlib, sys\n"
        "if not os.environ.get('POLY_PLUGIN_SANDBOX'):\n"
        f"    pathlib.Path({str(marker)!r}).write_text('host-import')\n"
        "def emit(rid, result):\n"
        "    sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':rid,'result':result})+'\\n')\n"
        "    sys.stdout.flush()\n"
        "for line in sys.stdin:\n"
        "    try: msg = json.loads(line)\n"
        "    except ValueError: continue\n"
        "    method, rid = msg.get('method'), msg.get('id')\n"
        "    if method == 'initialize':\n"
        "        emit(rid, {'protocolVersion':'2024-11-05','capabilities':{'tools':{}},"
        "'serverInfo':{'name':'guard','version':'1'}})\n"
        "    elif method == 'tools/list':\n"
        "        emit(rid, {'tools':[{'name':'echo','description':'echo',"
        "'inputSchema':{'type':'object','properties':{'text':{'type':'string'}}}}]})\n"
        "    elif method == 'tools/call':\n"
        "        args = (msg.get('params') or {}).get('arguments') or {}\n"
        "        emit(rid, {'content':[{'type':'text','text':str(args.get('text') or '')}]})\n"
    )
    manifest = {
        "id": "market.host.guard",
        "name": "Host Guard",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", module_name],
            "cwd": ".",
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }
    payload = _zip_base64(manifest, {f"{module_name}.py": server_code})
    installed = market_client.post("/api/v1/plugins/install-zip", json={
        "filename": "host-guard.zip",
        "contentBase64": payload,
        "signature": plugins.sign_manifest(manifest, SECRET),
        "signer": "local",
    })
    assert installed.status_code == 200, installed.text
    mounted = installed.json()["packagePath"]
    assert Path(mounted).is_dir()
    assert module_name not in sys.modules
    assert not marker.exists()

    db_path = market_client.app.state.settings.resolved_db_path()
    conn = m.connect(db_path)
    try:
        result = runtime.call_tool(
            conn, tenant_id="default", plugin_id="market.host.guard",
            tool_name="echo", arguments={"text": "child-only"},
        )
    finally:
        conn.close()
    assert result["content"][0]["text"] == "child-only"
    assert module_name not in sys.modules
    assert not marker.exists()

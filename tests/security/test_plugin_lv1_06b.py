"""LV1-06B: cross-platform plugin SandboxRunner and backend hardening."""

from __future__ import annotations

import http.client
import os
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyopus.domains.connectors import mcp
from polyopus.domains.plugins import runtime, sandbox
from polyopus.platform.errors import AppError
from polyopus.platform.security import egress

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _reset_sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("POLY_PLUGIN_SANDBOX_BACKEND", raising=False)
    monkeypatch.setattr(sandbox, "_LIMITS", sandbox._LIMITS)
    sandbox.reset_probe_cache()
    runtime.configure_sandbox_mode("auto")
    try:
        yield
    finally:
        runtime.configure_sandbox_mode("auto")
        sandbox.reset_probe_cache()


def _manifest(
    plugin_id: str = "lv1.sandbox",
    *,
    permissions_list: list[str] | None = None,
    runtime_cfg: dict | None = None,
    **extra: object,
) -> dict:
    manifest: dict[str, object] = {
        "id": plugin_id,
        "name": "Sandbox Echo",
        "version": "1.0.0",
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


def _policy(
    tmp_path: Path,
    *,
    backend: str,
    sandbox_mode: str = "process",
    isolation_level: str = "process",
    workspace_write: bool = False,
    network_allowed: bool = False,
    memory_mb: int = 128,
    max_processes: int = 8,
) -> sandbox.SandboxPolicy:
    package = tmp_path / "pkg"
    workspace = tmp_path / "ws"
    package.mkdir(exist_ok=True)
    workspace.mkdir(exist_ok=True)
    return sandbox.SandboxPolicy(
        plugin_id="lv1.sandbox",
        backend=backend,
        sandbox_mode=sandbox_mode,
        isolation_level=isolation_level,
        package_dir=package,
        workspace_dir=workspace,
        workspace_write=workspace_write,
        network_allowed=network_allowed,
        network_allowlist=("api.example.com",) if network_allowed else (),
        memory_mb=memory_mb,
        cpu_seconds=15,
        max_processes=max_processes,
        timeout_seconds=5,
    )


def _runtime_env() -> dict[str, str]:
    keys = (
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "HOME", "USERPROFILE", "LANG", "LC_ALL", "PYTHONIOENCODING",
        "PYTHONUTF8",
    )
    return {key: os.environ[key] for key in keys if key in os.environ}


def _option(cmd: list[str], flag: str) -> str:
    return cmd[cmd.index(flag) + 1]


def test_backend_probe_and_effective_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "none")
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == ""
    mode, backend, isolation, blocked = sandbox.effective_backend(
        "auto", internal=False,
    )
    assert (mode, backend, isolation, blocked) == (
        "auto", "", "none", "sandbox_mode_insufficient",
    )
    mode, backend, isolation, blocked = sandbox.effective_backend(
        "auto", internal=True,
    )
    assert mode == "process"
    assert backend == sandbox._process_backend()
    assert isolation == "process"
    assert blocked == ""
    assert sandbox.effective_backend("container", internal=True)[3] == (
        "sandbox_backend_unavailable"
    )
    assert sandbox.effective_backend("wasm", internal=True)[3] == (
        "sandbox_backend_unavailable"
    )
    assert sandbox.effective_backend("process", internal=False)[3] == (
        "sandbox_mode_insufficient"
    )

    # Linux namespace backend (bwrap/nsjail).
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "bwrap")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/bwrap" if name == "bwrap" else "",
    )
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == "bwrap"
    mode, backend, isolation, blocked = sandbox.effective_backend(
        "auto", internal=False,
    )
    assert (mode, backend, isolation, blocked) == (
        "container", "bwrap", "namespace", "",
    )

    # Container backend via docker daemon probe.
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "docker")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/docker" if name == "docker" else "",
    )
    monkeypatch.setattr(sandbox, "_docker_daemon", lambda binary: True)
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == "docker"
    assert sandbox.effective_backend("container", internal=False)[:3] == (
        "container", "docker", "container",
    )

    # macOS Seatbelt backend.
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "sandbox-exec")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/sandbox-exec"
        if name == "sandbox-exec" else "",
    )
    sandbox.reset_probe_cache()
    assert sandbox.container_backend() == "sandbox-exec"
    assert sandbox.effective_backend("auto", internal=False)[:3] == (
        "container", "sandbox-exec", "seatbelt",
    )


def test_resolve_isolation_uses_backend_and_keeps_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "bwrap")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/bwrap" if name == "bwrap" else "",
    )
    sandbox.reset_probe_cache()
    manifest = _manifest()
    local = runtime.resolve_isolation(
        "lv1.sandbox", manifest, signer="local", raise_on_block=True,
    )
    assert local["sandboxMode"] == "container"
    assert local["isolationLevel"] == "namespace"
    assert local["osSandboxed"] is True
    assert local["backend"] == "bwrap"

    external = runtime.resolve_isolation(
        "lv1.external", manifest, signer="publisher", raise_on_block=False,
    )
    assert external["blocked"] is False
    assert external["isolationLevel"] == "namespace"

    runtime.configure_sandbox_mode("process")
    with pytest.raises(AppError) as process_blocked:
        runtime.resolve_isolation(
            "lv1.external", manifest, signer="publisher", raise_on_block=True,
        )
    assert process_blocked.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
    assert process_blocked.value.details["reason"] == "sandbox_mode_insufficient"
    assert "container" in process_blocked.value.details["available"]


def test_server_of_attaches_namespace_runner_without_spawning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "bwrap")
    monkeypatch.setattr(
        sandbox, "_which",
        lambda name: "/usr/bin/bwrap" if name == "bwrap" else "",
    )
    sandbox.reset_probe_cache()
    server = runtime.server_of(
        "lv1.sandbox", _manifest(), signer="publisher",
    )
    assert isinstance(server.sandbox_runner, sandbox.BubblewrapRunner)
    assert server.sandbox_policy is not None
    assert server.sandbox_policy.backend == "bwrap"
    assert server.sandbox_policy.isolation_level == "namespace"


def test_bwrap_builder_isolates_fs_and_network(tmp_path: Path) -> None:
    policy = _policy(
        tmp_path, backend="bwrap", sandbox_mode="container",
        isolation_level="namespace", workspace_write=True,
    )
    pkg = policy.package_dir
    assert pkg is not None
    script = pkg / "server.py"
    argv = [
        sys.executable,
        str(script),
        str(policy.workspace_dir),
    ]
    cmd, cwd = sandbox.build_bwrap_command(
        argv, cwd=str(pkg), env={"PUBLIC_FLAG": "on"}, policy=policy,
    )
    assert "--unshare-all" in cmd
    assert "--die-with-parent" in cmd
    assert "--tmpfs" in cmd and _option(cmd, "--tmpfs") == "/"
    triples = [cmd[i:i + 3] for i in range(len(cmd) - 2)]
    assert ["--ro-bind-try", "/usr", "/usr"] in triples
    assert ["--ro-bind", "/", "/"] not in triples
    assert "--cap-drop" in cmd and _option(cmd, "--cap-drop") == "ALL"
    assert "--unshare-net" in cmd
    assert "--share-net" not in cmd
    assert "--clearenv" in cmd
    assert "--tmpfs" in cmd
    assert "/tmp/plugin-home" in cmd
    # Package is read-only, workspace is writable.
    assert ["--ro-bind", str(pkg), "/plugin"] in triples
    assert ["--bind", str(policy.workspace_dir), "/workspace"] in triples
    assert cwd == "/plugin"
    assert _option(cmd, "--chdir") == "/plugin"
    assert cmd[-4] == "--"
    assert cmd[-3:] == [
        sys.executable, "/plugin/server.py", "/workspace",
    ]
    setenv_pairs = [
        cmd[i + 1:i + 3] for i in range(len(cmd) - 2)
        if cmd[i] == "--setenv"
    ]
    assert ["PUBLIC_FLAG", "on"] in setenv_pairs
    assert ["HOME", "/tmp/plugin-home"] in setenv_pairs
    assert ["POLY_PLUGIN_ISOLATION", "namespace"] in setenv_pairs

    network_policy = _policy(
        tmp_path, backend="bwrap", sandbox_mode="container",
        isolation_level="namespace", workspace_write=False,
        network_allowed=True,
    )
    net_cmd, _ = sandbox.build_bwrap_command(
        argv, cwd=str(pkg), env={}, policy=network_policy,
    )
    assert "--share-net" in net_cmd
    assert "--unshare-net" not in net_cmd
    bind_pairs = [
        net_cmd[i:i + 3] for i in range(len(net_cmd) - 2)
    ]
    assert [
        "--ro-bind", str(network_policy.workspace_dir), "/workspace",
    ] in bind_pairs


def test_nsjail_builder_limits_and_network(tmp_path: Path) -> None:
    policy = _policy(
        tmp_path, backend="nsjail", sandbox_mode="container",
        isolation_level="namespace", workspace_write=True,
    )
    pkg = policy.package_dir
    assert pkg is not None
    cmd, cwd = sandbox.build_nsjail_command(
        [sys.executable, str(pkg / "server.py")],
        cwd=str(pkg), env={"PUBLIC_FLAG": "1"}, policy=policy,
    )
    assert "--mode" in cmd and _option(cmd, "--mode") == "o"
    assert _option(cmd, "--time_limit") == "5"
    assert _option(cmd, "--rlimit_as") == "128"
    assert _option(cmd, "--rlimit_nproc") == "8"
    assert "--disable_proc" in cmd
    assert "--disable_clone_newnet" not in cmd
    assert [
        "--bindmount_ro", str(pkg), "/plugin",
    ] == [
        cmd[i:i + 3] for i in range(len(cmd) - 2)
        if cmd[i:i + 3] == ["--bindmount_ro", str(pkg), "/plugin"]
    ][0]
    assert [
        "--bindmount", str(policy.workspace_dir), "/workspace",
    ] == [
        cmd[i:i + 3] for i in range(len(cmd) - 2)
        if cmd[i:i + 3] == [
            "--bindmount", str(policy.workspace_dir), "/workspace",
        ]
    ][0]
    assert "--clearenv" in cmd
    assert "PUBLIC_FLAG=1" in cmd
    assert cwd == "/plugin"
    assert "--cwd" in cmd and _option(cmd, "--cwd") == "/plugin"
    assert cmd[cmd.index("--") + 1:] == [
        sys.executable, "/plugin/server.py",
    ]

    network_policy = _policy(
        tmp_path, backend="nsjail", sandbox_mode="container",
        isolation_level="namespace", network_allowed=True,
    )
    net_cmd, _ = sandbox.build_nsjail_command(
        [sys.executable], cwd=str(pkg), env={}, policy=network_policy,
    )
    assert "--disable_clone_newnet" in net_cmd
    # Workspace access stays read-only when workspace_write is False.
    assert [
        "--bindmount_ro", str(network_policy.workspace_dir), "/workspace",
    ] == [
        net_cmd[i:i + 3] for i in range(len(net_cmd) - 2)
        if net_cmd[i:i + 3] == [
            "--bindmount_ro", str(network_policy.workspace_dir), "/workspace",
        ]
    ][0]


def test_container_builder_hardening_and_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = _policy(
        tmp_path, backend="docker", sandbox_mode="container",
        isolation_level="container", workspace_write=False, memory_mb=192,
        max_processes=7,
    )
    pkg = policy.package_dir
    assert pkg is not None
    cmd = sandbox.build_container_command(
        [sys.executable, str(pkg / "server.py")],
        env={"PUBLIC_FLAG": "on", "HOME": "/host/home"},
        policy=policy, image="python:3.12-slim",
    )
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert "--read-only" in cmd
    assert "--cap-drop" in cmd and _option(cmd, "--cap-drop") == "ALL"
    assert "--security-opt" in cmd
    assert _option(cmd, "--security-opt") == "no-new-privileges"
    assert "--network" in cmd and _option(cmd, "--network") == "none"
    assert "--memory" in cmd and _option(cmd, "--memory") == "192m"
    assert "--pids-limit" in cmd and _option(cmd, "--pids-limit") == "7"
    assert "--cpus" in cmd and _option(cmd, "--cpus") == "1"
    assert "--tmpfs" in cmd
    assert "--add-host" not in cmd
    mounts = [cmd[i + 1] for i in range(len(cmd)) if cmd[i] == "--mount"]
    assert f"type=bind,source={pkg},target=/plugin,readonly" in mounts
    assert any(
        f"source={policy.workspace_dir}" in mount
        and "target=/workspace" in mount
        and mount.endswith(",readonly")
        for mount in mounts
    )
    assert _option(cmd, "-w") == "/plugin"
    assert "python:3.12-slim" in cmd
    assert cmd[-1] == "/plugin/server.py"
    env_values = [
        cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "-e"
    ]
    assert "PUBLIC_FLAG=on" in env_values
    assert "HOME=/tmp" in env_values
    assert "POLY_PLUGIN_SANDBOX=docker" in env_values
    assert "POLY_PLUGIN_ISOLATION=container" in env_values
    assert env_values[-1] != "PATH=/host/path"

    net_policy = _policy(
        tmp_path, backend="docker", sandbox_mode="container",
        isolation_level="container", workspace_write=True,
        network_allowed=True,
    )
    net_cmd = sandbox.build_container_command(
        [sys.executable, str(pkg / "server.py")],
        env={"PUBLIC_FLAG": "on"}, policy=net_policy,
        image="python:3.12-slim", proxy_url="http://127.0.0.1:45678",
    )
    assert _option(net_cmd, "--network") == "bridge"
    assert "--add-host" in net_cmd
    assert _option(net_cmd, "--add-host") == "host.docker.internal:host-gateway"
    net_env = [
        net_cmd[i + 1] for i in range(len(net_cmd) - 1)
        if net_cmd[i] == "-e"
    ]
    assert "HTTP_PROXY=http://host.docker.internal:45678" in net_env
    assert "HTTPS_PROXY=http://host.docker.internal:45678" in net_env
    net_mounts = [
        net_cmd[i + 1] for i in range(len(net_cmd)) if net_cmd[i] == "--mount"
    ]
    assert any(
        f"type=bind,source={net_policy.workspace_dir},target=/workspace" == m
        for m in net_mounts
    )


def test_seatbelt_builder_profile(tmp_path: Path) -> None:
    policy = _policy(
        tmp_path, backend="sandbox-exec", sandbox_mode="container",
        isolation_level="seatbelt", workspace_write=True,
    )
    pkg = policy.package_dir
    assert pkg is not None
    cmd, cwd = sandbox.build_seatbelt_command(
        [sys.executable], cwd=str(pkg),
        env={"HOME": "/tmp/plugin-home"}, policy=policy,
    )
    assert cmd[0] == "sandbox-exec"
    assert cmd[1] == "-p"
    profile = cmd[2]
    assert "(deny default)" in profile
    assert "(deny network*)" in profile
    assert f'(subpath "{pkg}")' in profile
    assert f'(subpath "{policy.workspace_dir}")' in profile
    assert "file-write*" in profile
    assert cwd == str(pkg)

    net_policy = _policy(
        tmp_path, backend="sandbox-exec", sandbox_mode="container",
        isolation_level="seatbelt", network_allowed=True,
    )
    net_cmd, _ = sandbox.build_seatbelt_command(
        [sys.executable], cwd=str(pkg), env={}, policy=net_policy,
    )
    net_profile = net_cmd[2]
    assert '(allow network* (remote ip "localhost:*"))' in net_profile
    assert "(allow network*)" not in net_profile
    assert "(deny network*)" not in net_profile


def test_build_policy_enforces_permissions_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_PLUGIN_SANDBOX_BACKEND", "none")
    sandbox.reset_probe_cache()
    limits = SimpleNamespace(
        plugin_sandbox_memory_mb=192,
        plugin_sandbox_cpu_seconds=12,
        plugin_sandbox_max_processes=5,
        plugin_sandbox_image="custom:1",
    )
    monkeypatch.setattr(sandbox, "_LIMITS", sandbox.configure_limits(limits))
    package = tmp_path / "pkg"
    workspace = tmp_path / "ws"
    package.mkdir()
    workspace.mkdir()
    manifest = _manifest(
        permissions_list=[
            "tools:call", "network:api.example.com",
            "fs:workspace:read",
        ],
        runtime={
            "transport": "stdio",
            "command": sys.executable,
            "workspaceAccess": "read",
            "timeoutSeconds": 9,
        },
    )
    policy = sandbox.build_policy(
        "lv1.sandbox", manifest, signer="local",
        package_dir=package, workspace_dir=workspace,
    )
    assert policy.backend == sandbox._process_backend()
    assert policy.sandbox_mode == "process"
    assert policy.package_dir == package
    assert policy.workspace_dir == workspace.resolve()
    assert policy.workspace_write is False
    assert policy.network_allowed is True
    assert policy.network_allowlist == ("api.example.com",)
    assert policy.memory_mb == 192
    assert policy.cpu_seconds == 12
    assert policy.max_processes == 5
    assert policy.timeout_seconds == 9

    write_manifest = _manifest(
        permissions_list=[
            "tools:call", "network", "fs:workspace:write",
        ],
        runtime={
            "transport": "stdio", "command": sys.executable,
            "workspaceAccess": "write",
        },
    )
    write_policy = sandbox.build_policy(
        "lv1.sandbox", write_manifest, signer="local",
        package_dir=package, workspace_dir=workspace,
    )
    assert write_policy.workspace_write is True
    assert write_policy.network_allowlist == ("*",)

    no_fs_manifest = _manifest(
        runtime={
            "transport": "stdio", "command": sys.executable,
            "workspaceAccess": "write",
        },
    )
    no_fs_policy = sandbox.build_policy(
        "lv1.sandbox", no_fs_manifest, signer="local",
        package_dir=package, workspace_dir=workspace,
    )
    assert no_fs_policy.workspace_dir is None
    assert no_fs_policy.workspace_write is False

    with pytest.raises(AppError) as blocked:
        sandbox.build_policy(
            "lv1.external", manifest, signer="publisher",
            package_dir=package, workspace_dir=workspace,
        )
    assert blocked.value.code == "PLUGIN_RUNTIME_UNAVAILABLE"
    assert blocked.value.details["reason"] == "sandbox_mode_insufficient"
    assert blocked.value.details["thirdParty"] is True


def test_egress_proxy_denies_unlisted_hosts_and_forwards_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def fake_request(
        method: str, url: str, **kwargs: object,
    ) -> egress.PinnedResponse:
        calls.append((method, url))
        assert kwargs["require_https"] is False
        assert kwargs["dev"] is False
        return egress.PinnedResponse(
            status=201,
            headers={"content-type": "text/plain", "x-proxy": "1"},
            body=b"proxied",
        )

    monkeypatch.setattr(egress, "pinned_http_request", fake_request)
    proxy = sandbox.EgressProxy(("api.example.com", "*.cdn.example.com"))
    try:
        conn = http.client.HTTPConnection(
            "127.0.0.1", proxy.port, timeout=5,
        )
        conn.request("GET", "http://evil.example/secret")
        denied = conn.getresponse()
        assert denied.status == 403
        assert "host_not_in_allowlist" in denied.read().decode()
        conn.close()
        assert calls == []

        conn = http.client.HTTPConnection(
            "127.0.0.1", proxy.port, timeout=5,
        )
        conn.request("POST", "http://api.example.com/v1/items", body=b"{}")
        ok = conn.getresponse()
        assert ok.status == 201
        assert ok.read() == b"proxied"
        assert ok.getheader("x-proxy") == "1"
        conn.close()
        assert calls == [("POST", "http://api.example.com/v1/items")]

        conn = http.client.HTTPConnection(
            "127.0.0.1", proxy.port, timeout=5,
        )
        conn.request("GET", "http://img.cdn.example.com/a.png")
        ok2 = conn.getresponse()
        assert ok2.status == 201
        assert ok2.read() == b"proxied"
        conn.close()

        with socket.create_connection(
            ("127.0.0.1", proxy.port), timeout=5,
        ) as sock:
            sock.sendall(
                b"CONNECT blocked.example:443 HTTP/1.1\r\n"
                b"Host: blocked.example:443\r\n\r\n"
            )
            response = b""
            while b"host_not_in_allowlist" not in response:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        assert b"403" in response
        assert b"host_not_in_allowlist" in response
    finally:
        proxy.close()


def test_process_runner_spawns_with_and_without_egress_proxy(
    tmp_path: Path,
) -> None:
    runner = sandbox.ProcessSandboxRunner()
    code = (
        "import os, sys\n"
        "print(os.environ.get('POLY_PLUGIN_SANDBOX', ''), flush=True)\n"
        "print(os.environ.get('POLY_PLUGIN_ISOLATION', ''), flush=True)\n"
        "print(os.environ.get('HTTP_PROXY', ''), flush=True)\n"
    )
    denied = _policy(
        tmp_path, backend=sandbox._process_backend(), max_processes=16,
    )
    denied_proc = runner.spawn(
        [sys.executable, "-c", code], env=_runtime_env(), cwd=None,
        policy=denied, timeout_seconds=5,
    )
    try:
        lines = [
            denied_proc.process.stdout.readline().strip()
            for _ in range(3)
        ]
        assert lines[0] == denied.backend
        assert lines[1] == "process"
        assert lines[2] == ""
        if os.name == "nt":
            assert denied_proc.job_object_attached is True
    finally:
        denied_proc.close()

    allowed = _policy(
        tmp_path, backend=sandbox._process_backend(),
        network_allowed=True, max_processes=16,
    )
    allowed_proc = runner.spawn(
        [sys.executable, "-c", code], env=_runtime_env(), cwd=None,
        policy=allowed, timeout_seconds=5,
    )
    try:
        lines = [
            allowed_proc.process.stdout.readline().strip()
            for _ in range(3)
        ]
        assert lines[2].startswith("http://127.0.0.1:")
        assert lines[2] != "http://127.0.0.1:"
    finally:
        allowed_proc.close()


def test_plugin_call_passes_through_sandbox_runner_and_audits_backend() -> None:
    server = runtime.server_of(
        "lv1.sandbox", _manifest(), signer="local",
    )
    assert server.sandbox_runner is not None
    assert server.sandbox_policy is not None
    assert server.sandbox_policy.backend == sandbox._process_backend()
    result = mcp.call(server, "echo", {"text": "sandboxed-ok"})
    assert result["content"][0]["text"] == "sandboxed-ok"

    isolation = runtime.resolve_isolation(
        "lv1.sandbox", _manifest(), signer="local", raise_on_block=True,
    )
    assert isolation["sandboxMode"] == "process"
    assert isolation["backend"] == sandbox._process_backend()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object smoke test")
def test_windows_job_object_process_memory_and_kill(tmp_path: Path) -> None:
    python = Path(sys.base_prefix) / "python.exe"
    interpreter = str(python if python.is_file() else sys.executable)
    runner = sandbox.ProcessSandboxRunner()

    # ActiveProcessLimit blocks spawning a grandchild process.
    limit_policy = _policy(
        tmp_path, backend="windows-job-object", max_processes=1,
        memory_mb=256,
    )
    spawn_code = (
        "import subprocess, sys\n"
        "print('ready', flush=True)\n"
        "sys.stdin.readline()\n"
        "try:\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'print(1)'])\n"
        "    child.wait()\n"
        "    print('spawned', flush=True)\n"
        "except OSError as exc:\n"
        "    print('blocked', getattr(exc, 'winerror', 0), flush=True)\n"
    )
    proc = runner.spawn(
        [interpreter, "-c", spawn_code], env=_runtime_env(), cwd=None,
        policy=limit_policy, timeout_seconds=5,
    )
    try:
        assert proc.job_object_attached is True
        assert proc.process.stdout.readline().strip() == "ready"
        proc.process.stdin.write("go\n")
        proc.process.stdin.flush()
        assert proc.process.stdout.readline().strip() == "blocked 1816"
    finally:
        proc.close()

    # Job memory limit makes an oversized allocation fail.
    memory_policy = _policy(
        tmp_path, backend="windows-job-object", max_processes=4,
        memory_mb=64,
    )
    memory_code = (
        "try:\n"
        "    buf = bytearray(256 * 1024 * 1024)\n"
        "    for i in range(0, len(buf), 4096):\n"
        "        buf[i] = 1\n"
        "    print('allocated', flush=True)\n"
        "except MemoryError:\n"
        "    print('memoryerror', flush=True)\n"
    )
    mem_proc = runner.spawn(
        [interpreter, "-c", memory_code], env=_runtime_env(), cwd=None,
        policy=memory_policy, timeout_seconds=5,
    )
    try:
        assert mem_proc.job_object_attached is True
        assert mem_proc.process.stdout.readline().strip() == "memoryerror"
    finally:
        mem_proc.close()

    # Closing the runner kills a still-running child (kill-on-job-close).
    block_policy = _policy(
        tmp_path, backend="windows-job-object", max_processes=4,
        memory_mb=256,
    )
    block_code = (
        "import sys\n"
        "print('started', flush=True)\n"
        "sys.stdin.readline()\n"
    )
    blocked = runner.spawn(
        [interpreter, "-c", block_code], env=_runtime_env(), cwd=None,
        policy=block_policy, timeout_seconds=5,
    )
    assert blocked.job_object_attached is True
    assert blocked.process.stdout.readline().strip() == "started"
    blocked.close()
    blocked.process.wait(timeout=5)
    assert blocked.process.poll() is not None

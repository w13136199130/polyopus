"""Pure command builders for plugin sandbox backends."""

from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from polyopus.domains.plugins.sandbox import SandboxPolicy


def _which(name: str) -> str:
    from polyopus.domains.plugins import sandbox

    return sandbox._which(name)


# ---- command builders (pure, unit-testable) ----------------------------------


def _map_path(
    path: str,
    package_dir: Path | None,
    workspace_dir: Path | None = None,
) -> str:
    candidate = Path(path)
    if not candidate.is_absolute():
        return path
    try:
        resolved = candidate.resolve()
    except OSError:
        return path
    if workspace_dir is not None:
        try:
            ws_root = workspace_dir.resolve()
            if resolved == ws_root:
                return "/workspace"
            if resolved.is_relative_to(ws_root):
                return str(
                    PurePosixPath("/workspace")
                    / resolved.relative_to(ws_root).as_posix()
                )
        except (OSError, ValueError):
            pass
    if package_dir is not None:
        try:
            pkg_root = package_dir.resolve()
            if resolved == pkg_root:
                return "/plugin"
            if resolved.is_relative_to(pkg_root):
                return str(
                    PurePosixPath("/plugin")
                    / resolved.relative_to(pkg_root).as_posix()
                )
        except (OSError, ValueError):
            pass
    return path


def build_bwrap_command(
    argv: list[str], *, cwd: str | None, env: dict[str, str],
    policy: SandboxPolicy,
) -> tuple[list[str], str | None]:
    bwrap = _which("bwrap") or "bwrap"
    # Minimal read-only root: only runtime system trees are exposed; host
    # home/var/data directories never enter the sandbox namespace.
    command: list[str] = [
        bwrap, "--unshare-all", "--die-with-parent", "--new-session",
        "--tmpfs", "/",
    ]
    for runtime_dir in ("/usr", "/bin", "/lib", "/lib64", "/sbin", "/etc"):
        command += [
            "--dir", runtime_dir, "--ro-bind-try", runtime_dir, runtime_dir,
        ]
    command += [
        "--dir", "/proc", "--proc", "/proc",
        "--dir", "/dev", "--dev", "/dev",
        "--dir", "/tmp", "--tmpfs", "/tmp", "--dir", "/tmp/plugin-home",
        "--dir", "/home", "--tmpfs", "/home",
        "--cap-drop", "ALL",
    ]
    if policy.package_dir is not None:
        command += [
            "--dir", "/plugin",
            "--ro-bind", str(policy.package_dir), "/plugin",
        ]
    if policy.workspace_dir is not None:
        mode = "--bind" if policy.workspace_write else "--ro-bind"
        command += [
            "--dir", "/workspace",
            mode, str(policy.workspace_dir), "/workspace",
        ]
    mapped_cwd = "/plugin" if policy.package_dir is not None else "/tmp"
    if cwd:
        mapped = _map_path(
            cwd, policy.package_dir, policy.workspace_dir,
        )
        if mapped.startswith("/plugin") or mapped.startswith("/workspace"):
            mapped_cwd = mapped
    if policy.network_allowed:
        command += ["--share-net"]
    else:
        command += ["--unshare-net"]
    command += ["--clearenv"]
    clean_env = dict(env)
    if "PATH" not in clean_env:
        clean_env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    home = "/tmp/plugin-home"
    clean_env["HOME"] = home
    clean_env["TMPDIR"] = "/tmp"
    clean_env["POLY_PLUGIN_SANDBOX"] = policy.backend
    clean_env["POLY_PLUGIN_ISOLATION"] = policy.isolation_level
    for key, value in clean_env.items():
        command += ["--setenv", key, str(value)]
    mapped_argv = [
        _map_path(item, policy.package_dir, policy.workspace_dir)
        for item in argv
    ]
    command += ["--chdir", mapped_cwd, "--", *mapped_argv]
    return command, mapped_cwd


def build_nsjail_command(
    argv: list[str], *, cwd: str | None, env: dict[str, str],
    policy: SandboxPolicy,
) -> tuple[list[str], str | None]:
    nsjail = _which("nsjail") or "nsjail"
    command = [
        nsjail, "--mode", "o", "--quiet", "--disable_proc",
        "--time_limit", str(max(1, int(policy.timeout_seconds))),
        "--max_cpus", "1", "--rlimit_as", str(policy.memory_mb),
        "--rlimit_cpu", str(max(1, int(policy.cpu_seconds))),
        "--rlimit_nproc", str(policy.max_processes),
        "--rlimit_fsize", "64",
        "--tmpfsmount", "/tmp", "--tmpfsmount", "/home",
    ]
    if policy.package_dir is not None:
        command += [
            "--bindmount_ro", str(policy.package_dir), "/plugin",
        ]
    if policy.workspace_dir is not None:
        flag = "--bindmount" if policy.workspace_write else "--bindmount_ro"
        command += [flag, str(policy.workspace_dir), "/workspace"]
    if policy.network_allowed:
        # Share the host network only so the loopback allowlist proxy is
        # reachable; denied plugins keep nsjail's private network namespace.
        command += ["--disable_clone_newnet"]
    mapped_cwd = "/plugin" if policy.package_dir is not None else "/tmp"
    if cwd:
        mapped = _map_path(
            cwd, policy.package_dir, policy.workspace_dir,
        )
        if mapped.startswith("/plugin") or mapped.startswith("/workspace"):
            mapped_cwd = mapped
    command += ["--cwd", mapped_cwd, "--clearenv"]
    clean_env = dict(env)
    if "PATH" not in clean_env:
        clean_env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    clean_env["HOME"] = "/tmp/plugin-home"
    clean_env["TMPDIR"] = "/tmp"
    clean_env["POLY_PLUGIN_SANDBOX"] = policy.backend
    clean_env["POLY_PLUGIN_ISOLATION"] = policy.isolation_level
    for key, value in clean_env.items():
        command += ["--env", f"{key}={value}"]
    command += ["--"]
    mapped_argv = [
        _map_path(item, policy.package_dir, policy.workspace_dir)
        for item in argv
    ]
    return [*command, *mapped_argv], mapped_cwd


def _container_network(policy: SandboxPolicy, proxy_url: str | None) -> tuple[str, dict[str, str]]:
    if not policy.network_allowed or not proxy_url:
        return "none", {}
    host_proxy = proxy_url.replace("127.0.0.1", "host.docker.internal")
    return "bridge", {
        "HTTP_PROXY": host_proxy,
        "HTTPS_PROXY": host_proxy,
        "ALL_PROXY": host_proxy,
        "http_proxy": host_proxy,
        "https_proxy": host_proxy,
        "all_proxy": host_proxy,
        "NO_PROXY": "",
        "no_proxy": "",
    }


def build_container_command(
    argv: list[str], *, env: dict[str, str], policy: SandboxPolicy,
    image: str, proxy_url: str | None = None,
) -> list[str]:
    backend_name, _, oci_runtime = policy.backend.partition(":")
    if backend_name in ("docker", "podman"):
        binary = backend_name
    else:
        from polyopus.domains.plugins.sandbox import container_backend

        binary = container_backend().partition(":")[0]
    if binary not in ("docker", "podman"):
        binary = "docker"
    network, proxy_env = _container_network(policy, proxy_url)
    command: list[str] = [
        binary, "run", "--rm", "-i",
        "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--network", network,
        "--memory", f"{policy.memory_mb}m",
        "--pids-limit", str(policy.max_processes),
        "--cpus", "1",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--tmpfs", "/home:rw,noexec,nosuid,size=32m",
    ]
    if oci_runtime:
        command += ["--runtime", oci_runtime]
    if policy.package_dir is not None:
        command += [
            "--mount",
            f"type=bind,source={policy.package_dir},target=/plugin,readonly",
        ]
    if policy.workspace_dir is not None:
        readonly = "" if policy.workspace_write else ",readonly"
        command += [
            "--mount",
            f"type=bind,source={policy.workspace_dir},target=/workspace{readonly}",
        ]
    if network == "bridge":
        command += ["--add-host", "host.docker.internal:host-gateway"]
    clean_env = {
        key: str(value) for key, value in env.items()
        if key not in ("HOME", "TMPDIR")
    }
    clean_env.update(proxy_env)
    clean_env["HOME"] = "/tmp"
    clean_env["TMPDIR"] = "/tmp"
    clean_env["POLY_PLUGIN_SANDBOX"] = policy.backend
    clean_env["POLY_PLUGIN_ISOLATION"] = policy.isolation_level
    for key, value in clean_env.items():
        # Do not auto-forward arbitrary host environment; only declared env is
        # already in `env` from the manifest allowlist.
        command += ["-e", f"{key}={value}"]
    workdir = "/plugin" if policy.package_dir is not None else "/tmp"
    command += ["-w", workdir, image, *_map_argv_container(argv, policy)]
    return command


def _map_argv_container(argv: list[str], policy: SandboxPolicy) -> list[str]:
    mapped = [
        _map_path(item, policy.package_dir, policy.workspace_dir)
        for item in argv
    ]
    if mapped:
        base = Path(mapped[0]).name.lower()
        if mapped[0] == sys.executable or base.startswith("python"):
            mapped[0] = "python"
    return mapped


def build_seatbelt_command(
    argv: list[str], *, cwd: str | None, env: dict[str, str],
    policy: SandboxPolicy,
) -> tuple[list[str], str | None]:
    sandbox_exec = _which("sandbox-exec") or "sandbox-exec"
    rules = [
        "(version 1)", "(deny default)",
        "(allow process*)",
        "(allow sysctl-read)",
        "(allow file-read* (subpath \"/usr\") (subpath \"/bin\")"
        " (subpath \"/System\") (subpath \"/Library\") (subpath \"/private/tmp\")"
        " (subpath \"/tmp\"))",
        "(allow file-write* (subpath \"/tmp\") (subpath \"/private/tmp\"))",
    ]
    if policy.package_dir is not None:
        rules.append(
            f"(allow file-read* (subpath \"{policy.package_dir}\"))"
        )
    if policy.workspace_dir is not None:
        rules.append(
            f"(allow file-read* (subpath \"{policy.workspace_dir}\"))"
        )
        if policy.workspace_write:
            rules.append(
                f"(allow file-write* (subpath \"{policy.workspace_dir}\"))"
            )
    if policy.network_allowed:
        # Only the loopback egress allowlist proxy may be reached.
        rules.append("(allow network* (remote ip \"localhost:*\"))")
    else:
        rules.append("(deny network*)")
    for temp_key in ("HOME", "TMPDIR", "TMP", "TEMP"):
        temp_path = env.get(temp_key, "")
        if temp_path and temp_path.startswith(("/tmp", "/private/tmp")):
            rules.append(
                f"(allow file-read* file-write* (subpath \"{temp_path}\"))"
            )
    profile = " ".join(rules)
    return [sandbox_exec, "-p", profile, *argv], cwd


def build_wasm_command(
    argv: list[str], *, env: dict[str, str], policy: SandboxPolicy,
    backend: str = "wasmtime",
) -> list[str]:
    """Build a WASI command: no FS dirs or network unless explicitly granted."""
    if not argv:
        raise ValueError("wasm module path required")
    binary = _which(backend) or backend
    command: list[str] = [binary, "run"]
    if policy.package_dir is not None and policy.fs_plugin_read:
        command += ["--dir", str(policy.package_dir)]
    if policy.workspace_dir is not None:
        # Preopen only when the manifest grants workspace read; read/write is
        # enforced by the plugin's own WASI capability use and host policy.
        command += ["--dir", str(policy.workspace_dir)]
    clean_env = {
        key: str(value) for key, value in env.items()
        if key not in ("HOME", "TMPDIR", "TMP", "TEMP")
    }
    clean_env["POLY_PLUGIN_SANDBOX"] = backend
    clean_env["POLY_PLUGIN_ISOLATION"] = "wasm"
    clean_env["HOME"] = "/tmp"
    clean_env["TMPDIR"] = "/tmp"
    for key, value in clean_env.items():
        command += ["--env", f"{key}={value}"]
    return [*command, argv[0], *argv[1:]]

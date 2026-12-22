"""Cross-platform plugin SandboxRunner (LV1-06B).

Backends (probed fail-closed):

- ``bwrap`` / ``nsjail`` on Linux: read-only root filesystem, private
  namespaces, tmpfs HOME/TMP, ``--cap-drop ALL``, no-new-privileges semantics,
  package dir read-only, explicit task workspace read/write, network namespace
  ``none`` unless a manifest allowlist is routed through the local egress proxy.
- rootless ``docker`` / ``podman``: ``--read-only``, cap drop, no-new-privileges,
  memory/PID limits, tmpfs, read-only plugin mount and optional workspace mount.
- macOS ``sandbox-exec`` Seatbelt profile with the same FS/network rules.
- Windows Job Object runner for process mode: memory/process limits and
  kill-on-close (strong AppContainer/container integration is opt-in via the
  container backend when available).

Network is denied by default. When a manifest grants network access, the child
receives a local allowlist-enforcing proxy backed by
``platform.security.egress`` (IP-pinned, private/loopback blocked).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from polyopus.domains.plugins.sandbox_commands import (
    _map_path as _map_path,
)
from polyopus.domains.plugins.sandbox_commands import (
    build_bwrap_command as build_bwrap_command,
)
from polyopus.domains.plugins.sandbox_commands import (
    build_container_command as build_container_command,
)
from polyopus.domains.plugins.sandbox_commands import (
    build_nsjail_command as build_nsjail_command,
)
from polyopus.domains.plugins.sandbox_commands import (
    build_seatbelt_command as build_seatbelt_command,
)
from polyopus.domains.plugins.sandbox_commands import (
    build_wasm_command as build_wasm_command,
)
from polyopus.domains.plugins.sandbox_proxy import (
    EgressProxy as EgressProxy,
)
from polyopus.domains.plugins.sandbox_proxy import (
    _proxy_env as _proxy_env,
)
from polyopus.domains.plugins.sandbox_windows import (
    _win_job_supported as _win_job_supported,
)
from polyopus.domains.plugins.sandbox_windows import (
    _WindowsJob as _WindowsJob,
)
from polyopus.platform.errors import AppError

SANDBOX_MODES = ("auto", "process", "container", "wasm")
_BACKEND_OVERRIDE_ENV = "POLY_PLUGIN_SANDBOX_BACKEND"
_OCI_RUNTIME_ENV = "POLY_PLUGIN_SANDBOX_OCI_RUNTIME"
_WASM_BACKEND_OVERRIDE_ENV = "POLY_PLUGIN_WASM_BACKEND"


@dataclass(frozen=True)
class SandboxLimits:
    memory_mb: int = 256
    cpu_seconds: int = 60
    max_processes: int = 16
    container_image: str = "python:3.12-slim"
    oci_runtime: str = "auto"


_LIMITS: SandboxLimits | None = None


def configure_limits(settings: Any | None = None) -> SandboxLimits:
    global _LIMITS
    effective = settings
    if effective is None:
        try:
            from polyopus.config import load_settings

            effective = load_settings()
        except Exception:  # noqa: BLE001
            effective = None

    def _positive(name: str, default: int) -> int:
        raw = getattr(effective, name, default) if effective is not None else default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
        return max(1, value)

    image = str(
        getattr(effective, "plugin_sandbox_image", "") if effective is not None
        else ""
    ).strip() or "python:3.12-slim"
    oci_runtime = str(
        getattr(effective, "plugin_sandbox_oci_runtime", "") if effective is not None
        else ""
    ).strip().lower() or "auto"
    _LIMITS = SandboxLimits(
        memory_mb=_positive("plugin_sandbox_memory_mb", 256),
        cpu_seconds=_positive("plugin_sandbox_cpu_seconds", 60),
        max_processes=_positive("plugin_sandbox_max_processes", 16),
        container_image=image,
        oci_runtime=oci_runtime,
    )
    return _LIMITS


def limits() -> SandboxLimits:
    return _LIMITS if _LIMITS is not None else configure_limits(None)


@dataclass(frozen=True)
class SandboxPolicy:
    plugin_id: str
    backend: str
    sandbox_mode: str
    isolation_level: str
    package_dir: Path | None = None
    workspace_dir: Path | None = None
    workspace_write: bool = False
    fs_plugin_read: bool = False
    network_allowed: bool = False
    network_allowlist: tuple[str, ...] = ()
    memory_mb: int = 256
    cpu_seconds: int = 60
    max_processes: int = 16
    timeout_seconds: float = 30.0


@dataclass
class SandboxProcess:
    process: subprocess.Popen[str]
    backend: str
    isolation_level: str
    _close_hooks: list[Any] = field(default_factory=list)
    job_object_attached: bool = False

    def close(self) -> None:
        for hook in reversed(self._close_hooks):
            try:
                hook()
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
        self._close_hooks.clear()


class PluginSandboxRunner(Protocol):
    mode: str
    backend: str
    isolation_level: str

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess: ...


# ---- capability probing -------------------------------------------------------


def reset_probe_cache() -> None:
    _probe_cache.clear()


_probe_cache: dict[str, Any] = {}


def _which(name: str) -> str:
    return shutil.which(name) or ""


def _docker_daemon(binary: str) -> bool:
    if not binary:
        return False
    try:
        proc = subprocess.run(
            [binary, "info", "--format", "{{.ServerVersion}}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=2.5, check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _oci_runtimes(binary: str) -> dict[str, Any]:
    """Return OCI runtimes reported by the container daemon (empty on error)."""
    if not binary:
        return {}
    try:
        proc = subprocess.run(
            [binary, "info", "--format", "{{json .Runtimes}}"],
            capture_output=True, text=True, timeout=2.5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    try:
        parsed = json.loads(proc.stdout.strip() or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _configured_oci_runtime() -> str:
    env = os.environ.get(_OCI_RUNTIME_ENV, "").strip().lower()
    if env:
        return env
    return (limits().oci_runtime or "auto").strip().lower()


def _select_oci_runtime(binary: str) -> str | None:
    """Pick a high-assurance OCI runtime; ``None`` means explicitly missing."""
    configured = _configured_oci_runtime()
    if configured in ("default", "runc", "none"):
        return ""
    runtimes = _oci_runtimes(binary)
    if configured and configured != "auto":
        return configured if configured in runtimes else None
    for candidate in ("runsc", "kata-runtime", "kata", "firecracker"):
        if candidate in runtimes:
            return candidate
    return ""


def _container_backend_for(binary: str) -> str:
    path = _which(binary)
    if not _docker_daemon(path):
        return ""
    runtime = _select_oci_runtime(path)
    if runtime is None:
        return ""
    return f"{binary}:{runtime}" if runtime else binary


def container_backend() -> str:
    override = os.environ.get(_BACKEND_OVERRIDE_ENV, "").strip().lower()
    return _container_backend_uncached(override)


def _container_backend_uncached(override: str) -> str:
    if override in ("none", "process", "wasm"):
        return ""
    if override in ("bwrap", "nsjail", "sandbox-exec"):
        return override if _which(override) else ""
    if override in ("docker", "podman"):
        return _container_backend_for(override)
    cached = _probe_cache.get("container_backend_value")
    if isinstance(cached, str):
        return cached
    backend = ""
    if sys.platform.startswith("linux"):
        if _which("bwrap"):
            backend = "bwrap"
        elif _which("nsjail"):
            backend = "nsjail"
        else:
            for binary in ("docker", "podman"):
                selected = _container_backend_for(binary)
                if selected:
                    backend = selected
                    break
                if _docker_daemon(_which(binary)):
                    break  # explicit OCI runtime requested but unavailable
    elif sys.platform == "darwin":
        if _which("sandbox-exec"):
            backend = "sandbox-exec"
    else:
        for binary in ("docker", "podman"):
            selected = _container_backend_for(binary)
            if selected:
                backend = selected
                break
            if _docker_daemon(_which(binary)):
                break
    _probe_cache["container_backend_value"] = backend
    return backend


def wasm_backend() -> str:
    override = os.environ.get(_WASM_BACKEND_OVERRIDE_ENV, "").strip().lower()
    if override in ("none", "off", "disabled"):
        return ""
    candidates = (
        (override,) if override and override != "auto"
        else ("wasmtime", "wasmer")
    )
    for candidate in candidates:
        if candidate in ("wasmtime", "wasmer") and _which(candidate):
            return candidate
    return ""


def available_sandbox_modes() -> list[str]:
    modes = ["process"]
    if container_backend():
        modes.append("container")
    if wasm_backend():
        modes.append("wasm")
    return modes


def sandbox_backend_available(mode: str) -> bool:
    if mode == "process":
        return True
    if mode == "wasm":
        return bool(wasm_backend())
    if mode == "container":
        return bool(container_backend())
    return False


def effective_backend(
    requested: str, *, internal: bool,
) -> tuple[str, str, str, str]:
    """Return (effective_mode, backend, isolation_level, blocked_reason)."""
    mode = (requested or "auto").strip().lower()
    if mode not in SANDBOX_MODES:
        mode = "auto"
    backend = container_backend() if mode in ("auto", "container") else ""
    if mode == "wasm":
        wasm = wasm_backend()
        if wasm:
            return "wasm", wasm, "wasm", ""
        return "wasm", "", "none", "sandbox_backend_unavailable"
    if mode == "container":
        if backend:
            return "container", backend, _isolation_for(backend), ""
        return "container", "", "none", "sandbox_backend_unavailable"
    if mode == "auto":
        if backend:
            return "container", backend, _isolation_for(backend), ""
        if internal:
            return "process", _process_backend(), _process_isolation(), ""
        return "auto", "", "none", "sandbox_mode_insufficient"
    # explicit process
    if internal:
        return "process", _process_backend(), _process_isolation(), ""
    return "process", "", "none", "sandbox_mode_insufficient"


def _isolation_for(backend: str) -> str:
    name, _, runtime = backend.partition(":")
    if name in ("wasmtime", "wasmer"):
        return "wasm"
    if runtime == "runsc":
        return "gvisor"
    if runtime in ("kata", "kata-runtime", "firecracker"):
        return "vm"
    if name in ("docker", "podman"):
        return "container"
    if name in ("bwrap", "nsjail"):
        return "namespace"
    if name == "sandbox-exec":
        return "seatbelt"
    return "process"


def _process_backend() -> str:
    if os.name == "nt":
        return "windows-job-object"
    return "process"


def _process_isolation() -> str:
    return "process"


_WIN_JOB_SUPPORTED: bool | None = None


def _popen_text(
    argv: list[str], *, env: dict[str, str], cwd: str | None,
) -> subprocess.Popen[str]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        argv,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1,
        encoding="utf-8", errors="replace",
        env=env, cwd=cwd, **kwargs,
    )


def _apply_posix_limits(proc: subprocess.Popen[str], policy: SandboxPolicy) -> None:
    if os.name == "nt":
        return
    try:
        import resource

        prlimit = getattr(resource, "prlimit", None)
        if prlimit is None:
            return
        memory = policy.memory_mb * 1024 * 1024
        for kind, values in (
            (getattr(resource, "RLIMIT_AS", None), (memory, memory)),
            (
                getattr(resource, "RLIMIT_CPU", None),
                (policy.cpu_seconds, policy.cpu_seconds + 1),
            ),
            (getattr(resource, "RLIMIT_CORE", None), (0, 0)),
            (
                getattr(resource, "RLIMIT_FSIZE", None),
                (64 * 1024 * 1024, 64 * 1024 * 1024),
            ),
        ):
            if kind is None:
                continue
            try:
                prlimit(proc.pid, kind, values)
            except (OSError, ValueError):
                continue
    except Exception:  # noqa: BLE001 - platform-specific best effort
        return


def _close_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            if killpg is not None and getpgid is not None:
                killpg(getpgid(proc.pid), 9)
    except OSError:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


# ---- runners ------------------------------------------------------------------


def _spawn_limited(
    argv: list[str], *, env: dict[str, str], cwd: str | None,
    policy: SandboxPolicy, proxy: EgressProxy | None = None,
) -> SandboxProcess:
    clean_env = {
        **env,
        **(_proxy_env(proxy) if proxy is not None else {}),
        "POLY_PLUGIN_SANDBOX": policy.backend,
        "POLY_PLUGIN_ISOLATION": policy.isolation_level,
    }
    job: _WindowsJob | None = None
    proc = _popen_text(argv, env=clean_env, cwd=cwd)
    hooks: list[Any] = [lambda: _close_process(proc)]
    if proxy is not None:
        hooks.append(proxy.close)
    try:
        _apply_posix_limits(proc, policy)
        if os.name == "nt" and _win_job_supported():
            job = _WindowsJob(
                memory_mb=policy.memory_mb,
                max_processes=policy.max_processes,
            )
            attached = job.assign(proc)
            hooks.append(job.close)
        else:
            attached = False
    except Exception:
        _close_process(proc)
        if proxy is not None:
            proxy.close()
        if job is not None:
            job.close()
        raise
    return SandboxProcess(
        process=proc, backend=policy.backend,
        isolation_level=policy.isolation_level,
        _close_hooks=hooks, job_object_attached=attached,
    )


class ProcessSandboxRunner:
    mode = "process"

    def __init__(self, *, backend: str = "", isolation_level: str = "") -> None:
        self.backend = backend or _process_backend()
        self.isolation_level = isolation_level or _process_isolation()

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess:
        proxy = (
            EgressProxy(policy.network_allowlist)
            if policy.network_allowed else None
        )
        return _spawn_limited(
            argv, env=env, cwd=cwd, policy=policy, proxy=proxy,
        )


class _WrappedRunner(ProcessSandboxRunner):
    def _wrap_command(
        self, argv: list[str], *, env: dict[str, str], cwd: str | None,
        policy: SandboxPolicy, proxy: EgressProxy | None = None,
    ) -> tuple[list[str], str | None]:
        raise NotImplementedError

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess:
        proxy = (
            EgressProxy(policy.network_allowlist)
            if policy.network_allowed else None
        )
        try:
            wrapped, wrapped_cwd = self._wrap_command(
                argv, env=env, cwd=cwd, policy=policy, proxy=proxy,
            )
        except Exception:
            if proxy is not None:
                proxy.close()
            raise
        clean_env = {
            **env,
            **(_proxy_env(proxy) if proxy is not None else {}),
            "POLY_PLUGIN_SANDBOX": policy.backend,
            "POLY_PLUGIN_ISOLATION": policy.isolation_level,
        }
        proc = _popen_text(wrapped, env=clean_env, cwd=wrapped_cwd)
        hooks: list[Any] = [lambda: _close_process(proc)]
        if proxy is not None:
            hooks.append(proxy.close)
        return SandboxProcess(
            process=proc, backend=policy.backend,
            isolation_level=policy.isolation_level,
            _close_hooks=hooks,
        )


class BubblewrapRunner(ProcessSandboxRunner):
    mode = "container"

    def __init__(self, backend: str = "bwrap") -> None:
        super().__init__(backend=backend, isolation_level=_isolation_for(backend))

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess:
        proxy = (
            EgressProxy(policy.network_allowlist)
            if policy.network_allowed else None
        )
        clean_env = dict(env)
        if proxy is not None:
            clean_env.update(_proxy_env(proxy))
        if policy.backend == "bwrap":
            wrapped, wrapped_cwd = build_bwrap_command(
                argv, cwd=cwd, env=clean_env, policy=policy,
            )
        else:
            wrapped, wrapped_cwd = build_nsjail_command(
                argv, cwd=cwd, env=clean_env, policy=policy,
            )
        proc = _popen_text(wrapped, env=clean_env, cwd=wrapped_cwd)
        hooks: list[Any] = [lambda: _close_process(proc)]
        if proxy is not None:
            hooks.append(proxy.close)
        return SandboxProcess(
            process=proc, backend=policy.backend,
            isolation_level=policy.isolation_level,
            _close_hooks=hooks,
        )


class ContainerRunner(ProcessSandboxRunner):
    mode = "container"

    def __init__(self, backend: str) -> None:
        super().__init__(
            backend=backend, isolation_level=_isolation_for(backend),
        )

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess:
        proxy = (
            EgressProxy(policy.network_allowlist)
            if policy.network_allowed else None
        )
        command = build_container_command(
            argv, env=env, policy=policy,
            image=limits().container_image,
            proxy_url=proxy.url if proxy is not None else None,
        )
        proc = _popen_text(command, env=dict(os.environ), cwd=None)
        hooks: list[Any] = [lambda: _close_process(proc)]
        if proxy is not None:
            hooks.append(proxy.close)
        return SandboxProcess(
            process=proc, backend=policy.backend,
            isolation_level=policy.isolation_level,
            _close_hooks=hooks,
        )


class SeatbeltRunner(ProcessSandboxRunner):
    mode = "container"

    def __init__(self) -> None:
        super().__init__(backend="sandbox-exec", isolation_level="seatbelt")

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess:
        proxy = (
            EgressProxy(policy.network_allowlist)
            if policy.network_allowed else None
        )
        clean_env = dict(env)
        if proxy is not None:
            clean_env.update(_proxy_env(proxy))
        wrapped, wrapped_cwd = build_seatbelt_command(
            argv, cwd=cwd, env=clean_env, policy=policy,
        )
        proc = _popen_text(wrapped, env=clean_env, cwd=wrapped_cwd)
        hooks: list[Any] = [lambda: _close_process(proc)]
        if proxy is not None:
            hooks.append(proxy.close)
        return SandboxProcess(
            process=proc, backend=policy.backend,
            isolation_level=policy.isolation_level,
            _close_hooks=hooks,
        )


class WasmRunner(ProcessSandboxRunner):
    mode = "wasm"

    def __init__(self, backend: str = "wasmtime") -> None:
        super().__init__(backend=backend, isolation_level="wasm")

    def spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        cwd: str | None,
        policy: SandboxPolicy,
        timeout_seconds: float,
    ) -> SandboxProcess:
        clean_env = {
            **env,
            "POLY_PLUGIN_SANDBOX": self.backend,
            "POLY_PLUGIN_ISOLATION": "wasm",
        }
        command = build_wasm_command(
            argv, env=clean_env, policy=policy, backend=self.backend,
        )
        return _spawn_limited(
            command, env=clean_env, cwd=cwd, policy=policy,
        )


def runner_for_backend(
    backend: str, *, mode: str, isolation_level: str,
) -> PluginSandboxRunner:
    if backend == "bwrap":
        return BubblewrapRunner("bwrap")
    if backend == "nsjail":
        return BubblewrapRunner("nsjail")
    if backend in ("docker", "podman") or backend.startswith(
        ("docker:", "podman:")
    ):
        return ContainerRunner(backend)
    if backend == "sandbox-exec":
        return SeatbeltRunner()
    if backend in ("wasmtime", "wasmer"):
        return WasmRunner(backend)
    return ProcessSandboxRunner(
        backend=backend or _process_backend(),
        isolation_level=isolation_level or _process_isolation(),
    )


def build_policy(
    plugin_id: str,
    manifest: dict[str, Any],
    *,
    signer: str,
    package_dir: Path | None = None,
    workspace_dir: Path | None = None,
) -> SandboxPolicy:
    from polyopus.domains.plugins import permissions

    runtime_cfg = manifest.get("runtime")
    transport = (
        str(runtime_cfg.get("transport") or "stdio")
        if isinstance(runtime_cfg, dict) else ""
    )
    requested = "auto"
    if transport == "wasm":
        requested = "wasm"
    else:
        try:
            from polyopus.domains.plugins import runtime as plugin_runtime

            requested = plugin_runtime.requested_sandbox_mode()
        except Exception:  # noqa: BLE001
            requested = "auto"
    if requested == "wasm" and transport != "wasm":
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={
                "pluginId": plugin_id,
                "reason": "wasm_transport_required",
                "requestedSandboxMode": requested,
                "available": available_sandbox_modes(),
                "thirdParty": (signer or "") != "local",
            },
        )
    mode, backend, isolation, blocked = effective_backend(
        requested, internal=(signer or "") == "local",
    )
    if blocked:
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={
                "pluginId": plugin_id, "reason": blocked,
                "requestedSandboxMode": requested,
                "required": ["container", "wasm"],
                "available": available_sandbox_modes(),
                "thirdParty": (signer or "") != "local",
            },
        )
    perms = permissions.parse_permissions(manifest)
    if transport == "wasm" and perms.network:
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={
                "pluginId": plugin_id,
                "reason": "wasm_network_unsupported",
                "requestedSandboxMode": requested,
                "available": available_sandbox_modes(),
                "thirdParty": (signer or "") != "local",
            },
        )
    access = permissions.workspace_access(manifest)
    ws_dir = Path(workspace_dir).resolve() if workspace_dir is not None else None
    if ws_dir is not None and access == "none":
        ws_dir = None
    if ws_dir is not None and not perms.fs_workspace_read:
        ws_dir = None
    limits_now = limits()
    timeout = 30.0
    if isinstance(runtime_cfg, dict) and runtime_cfg.get("timeoutSeconds") is not None:
        try:
            timeout = max(1.0, min(float(runtime_cfg["timeoutSeconds"]), 120.0))
        except (TypeError, ValueError):
            timeout = 30.0
    return SandboxPolicy(
        plugin_id=plugin_id,
        backend=backend,
        sandbox_mode=mode,
        isolation_level=isolation,
        package_dir=package_dir,
        workspace_dir=ws_dir,
        workspace_write=(
            access == "write" and perms.fs_workspace_write and ws_dir is not None
        ),
        fs_plugin_read=perms.fs_plugin_read,
        network_allowed=perms.network,
        network_allowlist=(
            perms.network_hosts if perms.network else ()
        ) or (("*",) if perms.network else ()),
        memory_mb=limits_now.memory_mb,
        cpu_seconds=limits_now.cpu_seconds,
        max_processes=limits_now.max_processes,
        timeout_seconds=timeout,
    )


def runner_for_plugin(
    plugin_id: str,
    manifest: dict[str, Any],
    *,
    signer: str,
    package_dir: Path | None = None,
    workspace_dir: Path | None = None,
) -> tuple[PluginSandboxRunner, SandboxPolicy]:
    policy = build_policy(
        plugin_id, manifest, signer=signer,
        package_dir=package_dir, workspace_dir=workspace_dir,
    )
    runner = runner_for_backend(
        policy.backend, mode=policy.sandbox_mode,
        isolation_level=policy.isolation_level,
    )
    return runner, policy


__all__ = [
    "BubblewrapRunner",
    "ContainerRunner",
    "EgressProxy",
    "PluginSandboxRunner",
    "ProcessSandboxRunner",
    "SANDBOX_MODES",
    "SandboxLimits",
    "SandboxPolicy",
    "SandboxProcess",
    "SeatbeltRunner",
    "WasmRunner",
    "available_sandbox_modes",
    "build_bwrap_command",
    "build_container_command",
    "build_nsjail_command",
    "build_policy",
    "build_seatbelt_command",
    "build_wasm_command",
    "configure_limits",
    "container_backend",
    "effective_backend",
    "limits",
    "reset_probe_cache",
    "runner_for_backend",
    "runner_for_plugin",
    "sandbox_backend_available",
    "wasm_backend",
]

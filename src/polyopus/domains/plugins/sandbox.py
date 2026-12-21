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

import ctypes
import fnmatch
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from polyopus.platform.errors import AppError
from polyopus.platform.security import egress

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


def _win_job_supported() -> bool:
    global _WIN_JOB_SUPPORTED
    if _WIN_JOB_SUPPORTED is not None:
        return _WIN_JOB_SUPPORTED
    if os.name != "nt":
        _WIN_JOB_SUPPORTED = False
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateJobObjectW
        create.restype = ctypes.c_void_p
        handle = create(None, None)
        if not handle:
            _WIN_JOB_SUPPORTED = False
            return False
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        _WIN_JOB_SUPPORTED = True
    except Exception:  # noqa: BLE001
        _WIN_JOB_SUPPORTED = False
    return _WIN_JOB_SUPPORTED


# ---- local egress allowlist proxy --------------------------------------------


class _EgressProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    allowlist: tuple[str, ...] = ()


class _EgressProxyHandler(BaseHTTPRequestHandler):
    server: _EgressProxyServer

    def log_message(self, *args: object) -> None:
        return

    def _allowed(self, host: str) -> bool:
        clean = (host or "").lower().rstrip(".")
        if not clean:
            return False
        return any(
            fnmatch.fnmatch(clean, pattern.lower().rstrip("."))
            for pattern in self.server.allowlist
        )

    def _deny(self, host: str, reason: str) -> None:
        body = f"egress blocked: {reason} ({host[:120]})".encode()
        self.send_response(403)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_CONNECT(self) -> None:  # noqa: N802
        host_port = self.path.split("/", 1)[0]
        host, _, port_raw = host_port.rpartition(":")
        if not host:
            host, port_raw = host_port, "443"
        try:
            port = int(port_raw)
        except ValueError:
            port = 443
        if not self._allowed(host):
            self._deny(host, "host_not_in_allowlist")
            return
        try:
            target = egress.resolve_pinned(
                f"https://{host}:{port}", dev=False, require_https=True,
            )
            upstream = socket.create_connection(
                (target.ip, target.port), timeout=10,
            )
        except Exception as exc:  # noqa: BLE001 - proxy denies with 403/502
            self._deny(host, f"blocked:{type(exc).__name__}")
            return
        self.send_response(200, "Connection Established")
        self.end_headers()
        client = self.connection

        def relay(source: socket.socket, sink: socket.socket) -> None:
            try:
                while True:
                    data = source.recv(65536)
                    if not data:
                        break
                    sink.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    sink.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        t1 = threading.Thread(target=relay, args=(client, upstream), daemon=True)
        t2 = threading.Thread(target=relay, args=(upstream, client), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        upstream.close()

    def _forward(self) -> None:
        parsed = self.path if self.path.startswith("http") else ""
        if not parsed:
            self._deny(self.headers.get("Host", ""), "absolute_url_required")
            return
        from urllib.parse import urlsplit

        parts = urlsplit(parsed)
        host = parts.hostname or ""
        if not self._allowed(host):
            self._deny(host, "host_not_in_allowlist")
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(min(length, 4_000_000)) if length > 0 else None
        headers = {
            key: value for key, value in self.headers.items()
            if key.lower() not in ("proxy-connection", "host", "content-length")
        }
        try:
            response = egress.pinned_http_request(
                self.command, parsed, body=body, headers=headers,
                timeout=20, max_bytes=16 * 1024 * 1024,
                dev=False, require_https=False,
            )
        except Exception as exc:  # noqa: BLE001 - report egress denial
            self._deny(host, f"blocked:{type(exc).__name__}")
            return
        self.send_response(response.status)
        for key, value in response.headers.items():
            if key.lower() in ("transfer-encoding", "connection", "content-length"):
                continue
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        self.wfile.write(response.body)

    do_GET = _forward
    do_POST = _forward
    do_PUT = _forward
    do_PATCH = _forward
    do_DELETE = _forward


class EgressProxy:
    """Local HTTP proxy bound to loopback with per-plugin host allowlist."""

    def __init__(self, allowlist: tuple[str, ...]) -> None:
        self.server = _EgressProxyServer(("127.0.0.1", 0), _EgressProxyHandler)
        self.server.allowlist = tuple(allowlist)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="plugin-egress-proxy",
            daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        try:
            self.server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.server.server_close()
        except Exception:  # noqa: BLE001
            pass


def _proxy_env(proxy: EgressProxy | None) -> dict[str, str]:
    if proxy is None:
        return {}
    return {
        "HTTP_PROXY": proxy.url,
        "HTTPS_PROXY": proxy.url,
        "ALL_PROXY": proxy.url,
        "http_proxy": proxy.url,
        "https_proxy": proxy.url,
        "all_proxy": proxy.url,
        "NO_PROXY": "",
        "no_proxy": "",
    }


# ---- Windows Job Object -------------------------------------------------------


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJob:
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x8
    JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200

    def __init__(self, *, memory_mb: int, max_processes: int) -> None:
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = self.kernel32.CreateJobObjectW
        create.restype = ctypes.c_void_p
        create.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        self.handle = create(None, None)
        if not self.handle:
            raise OSError("CreateJobObjectW failed")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | self.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | self.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | self.JOB_OBJECT_LIMIT_JOB_MEMORY
        )
        info.BasicLimitInformation.ActiveProcessLimit = max(1, max_processes)
        info.ProcessMemoryLimit = memory_mb * 1024 * 1024
        info.JobMemoryLimit = memory_mb * 1024 * 1024
        set_info = self.kernel32.SetInformationJobObject
        set_info.restype = ctypes.c_int
        if not set_info(
            ctypes.c_void_p(self.handle),
            self.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            self.close()
            raise OSError("SetInformationJobObject failed")

    def assign(self, process: subprocess.Popen[str]) -> bool:
        assign = self.kernel32.AssignProcessToJobObject
        assign.restype = ctypes.c_int
        handle = getattr(process, "_handle", None)
        if handle is None:
            return False
        return bool(assign(ctypes.c_void_p(self.handle), ctypes.c_void_p(int(handle))))

    def terminate(self) -> None:
        if not self.handle:
            return
        try:
            self.kernel32.TerminateJobObject(ctypes.c_void_p(self.handle), 1)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        if not self.handle:
            return
        handle = self.handle
        self.handle = None
        try:
            self.kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:  # noqa: BLE001
            pass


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
    binary = (
        backend_name if backend_name in ("docker", "podman")
        else container_backend().partition(":")[0]
    )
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

"""Minimal MCP client + tool discovery (HTTP and stdio transports).

Only the JSON-RPC subset needed by the tool loop is implemented:
`initialize`, `notifications/initialized`, `tools/list` and `tools/call`.
Every call is best-effort and reports a typed error; the engine converts it
into a normal tool failure so one bad connector never kills a turn.

Security: servers/commands are admin-configured, and every discovered tool is
advertised with risk=high + side_effects=True, so the existing policy gate
asks before execution by default.
"""

from __future__ import annotations

import fnmatch
import hashlib
import http.client
import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from polyopus.platform.errors import AppError
from polyopus.platform.security import egress

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "polyopus", "version": "1.0.1"}
TIMEOUT_SECONDS = 12.0
MAX_LINE_BYTES = 1_000_000


class McpError(RuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class McpServer:
    name: str
    transport: str
    url: str = ""
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    # D3 plugin isolation: declared env + minimal runtime vars only, sandbox
    # cwd, hard timeout, and a killable process group.
    cwd: str = ""
    timeout_seconds: float = TIMEOUT_SECONDS
    isolate_env: bool = False
    # P2-07 plugin baseline: dedicated temp HOME/TMP, strict env allowlist,
    # capped request/response framing and best-effort POSIX rlimits.
    sandbox: bool = False
    # SSRF protection: private/loopback/link-local targets require an explicit
    # admin opt-in on this server entry.
    allow_private_network: bool = False
    # Optional host allowlist (used by plugin HTTP runtimes; empty = any).
    allowed_hosts: tuple[str, ...] = ()
    # LV1-06B: optional cross-platform sandbox runner (namespace/container/
    # Job Object/process) used to spawn stdio runtimes.
    sandbox_runner: Any = None
    sandbox_policy: Any = None


@dataclass(frozen=True)
class McpTool:
    server: str
    name: str
    description: str
    input_schema: dict[str, Any]


def parse_servers(config: dict[str, Any]) -> list[McpServer]:
    root_headers = config.get("headers")
    shared_headers = (
        {str(k): str(v) for k, v in root_headers.items()}
        if isinstance(root_headers, dict) else {}
    )
    raw = config.get("servers", config)
    if not isinstance(raw, dict):
        return []
    servers: list[McpServer] = []
    for name, value in raw.items():
        if name in ("auth", "headers") or not isinstance(value, dict):
            continue
        transport = str(value.get("type") or value.get("transport") or "http")
        headers = dict(shared_headers)
        if isinstance(value.get("headers"), dict):
            headers.update({str(k): str(v) for k, v in value["headers"].items()})
        env = value.get("env")
        servers.append(McpServer(
            name=str(name),
            transport=transport,
            url=str(value.get("url") or ""),
            command=str(value.get("command") or ""),
            args=tuple(str(item) for item in (value.get("args") or [])),
            env={str(k): str(v) for k, v in env.items()}
            if isinstance(env, dict) else {},
            headers=headers,
            isolate_env=True,
            allow_private_network=bool(
                value.get("allowPrivateNetwork")
                or value.get("allow_private_network")
            ),
        ))
    return servers


def _egress_error(server: McpServer, exc: AppError) -> McpError:
    details = exc.details if isinstance(exc.details, dict) else {}
    reason = str(details.get("reason") or "")
    host = str(details.get("host") or "")
    if reason == "private_target_blocked":
        return McpError(
            f"{server.name}: private/reserved network target is blocked "
            f"({host}); set allowPrivateNetwork=true to opt in"
        )
    if reason == "cannot_resolve_host":
        return McpError(
            f"{server.name}: url resolve failed: "
            f"{str(details.get('message') or '')[:160]}"
        )
    if reason == "https_required":
        return McpError(f"{server.name}: https required for public targets")
    if reason == "credentials in url are not allowed":
        return McpError(f"{server.name}: credentials in url are not allowed")
    if reason == "invalid port":
        return McpError(f"{server.name}: invalid url port")
    return McpError(f"{server.name}: http(s) url required")


def _validate_http_url(server: McpServer, url: str) -> None:
    """Validate scheme, credentials and resolved address before any request."""
    if server.allowed_hosts:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        if not any(
            fnmatch.fnmatch(host, pattern.lower().rstrip("."))
            for pattern in server.allowed_hosts
        ):
            raise McpError(
                f"{server.name}: network host is not in the manifest allowlist "
                f"({host or 'unknown'})"
            )
    try:
        egress.validate_url(
            url,
            field="url",
            dev=False,
            require_https=not server.allow_private_network,
            allow_private=server.allow_private_network,
            resolve=not server.allow_private_network,
            fail_on_resolve_error=not server.allow_private_network,
        )
    except AppError as exc:
        raise _egress_error(server, exc) from exc


def _rpc_error(result: dict[str, Any]) -> None:
    error = result.get("error")
    if isinstance(error, dict):
        raise McpError(str(error.get("message") or error.get("code") or "MCP error"))


def _parse_body(content_type: str, body: str) -> dict[str, Any]:
    if "text/event-stream" in content_type:
        for line in body.splitlines():
            if line.startswith("data:"):
                try:
                    value = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if isinstance(value, dict) and ("result" in value or "error" in value):
                    return value
        raise McpError("MCP SSE response contained no JSON-RPC result")
    try:
        value = json.loads(body)
    except ValueError as exc:
        raise McpError(f"MCP response is not JSON: {body[:160]}") from exc
    if not isinstance(value, dict):
        raise McpError("MCP response is not an object")
    return value


class _HttpSession:
    def __init__(self, server: McpServer) -> None:
        _validate_http_url(server, server.url)
        self.server = server
        self.session_id: str | None = None
        self.next_id = 1

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        _validate_http_url(self.server, self.server.url)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.server.headers,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        try:
            response = egress.pinned_http_request(
                "POST",
                self.server.url,
                json_body=payload,
                headers=headers,
                timeout=self.server.timeout_seconds,
                field="url",
                max_bytes=MAX_LINE_BYTES,
                dev=False,
                require_https=not self.server.allow_private_network,
                allow_private=self.server.allow_private_network,
            )
        except AppError as exc:
            raise _egress_error(self.server, exc) from exc
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            raise McpError(f"{self.server.name}: {exc}") from exc
        if response.truncated:
            raise McpError(f"{self.server.name}: response too large")
        if 300 <= response.status < 400:
            raise McpError(
                f"{self.server.name}: redirects are not allowed "
                f"(HTTP {response.status})"
            )
        body = response.body.decode("utf-8", errors="replace")
        if response.status >= 400:
            raise McpError(
                f"{self.server.name}: HTTP {response.status} {body[:200]}"
            )
        session = response.headers.get("mcp-session-id")
        if session:
            self.session_id = session
        content_type = response.headers.get("content-type", "")
        result = _parse_body(content_type, body)
        _rpc_error(result)
        return result

    def initialize(self) -> None:
        self._post({
            "jsonrpc": "2.0", "id": self.next_id, "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        })
        self.next_id += 1
        # notification: no id, no response expected
        try:
            self._post({
                "jsonrpc": "2.0", "method": "notifications/initialized",
                "params": {},
            })
        except McpError:
            pass  # some stateless servers answer 202/empty

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0", "id": self.next_id, "method": method,
            "params": params,
        }
        self.next_id += 1
        return self._post(payload)

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params = {"cursor": cursor} if cursor else {}
            result = self.request("tools/list", params).get("result") or {}
            page = result.get("tools") if isinstance(result, dict) else None
            if isinstance(page, list):
                tools.extend(item for item in page if isinstance(item, dict))
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.request(
            "tools/call", {"name": name, "arguments": arguments}
        ).get("result") or {}
        return result if isinstance(result, dict) else {"content": result}


class _StdioSession:
    _RUNTIME_ENV = (
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "HOME", "USERPROFILE", "LANG", "LC_ALL",
    )

    def __init__(self, server: McpServer) -> None:
        if not server.command:
            raise McpError(f"{server.name}: stdio command required")
        if Path(server.command).is_file():
            args = [server.command]
        else:
            args = shlex.split(server.command)
        if not args:
            raise McpError(f"{server.name}: empty command")
        self._sandbox_dir: str | None = None
        self._sandbox_proc: Any = None
        if server.isolate_env:
            env = {
                key: os.environ[key] for key in self._RUNTIME_ENV
                if key in os.environ
            }
            # The JSON-RPC framing on stdin/stdout is UTF-8. Force Python
            # children on Windows off the legacy ANSI code page.
            env.setdefault("PYTHONIOENCODING", "utf-8")
            env.setdefault("PYTHONUTF8", "1")
            # P1-10: plugin code must not create __pycache__ inside a
            # content-digest-verified package directory.
            env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
            env.update(server.env)
        else:
            env = {**os.environ, **server.env}
        if server.sandbox:
            try:
                self._sandbox_dir = tempfile.mkdtemp(prefix="poly-plugin-")
            except OSError as exc:
                raise McpError(f"{server.name}: sandbox temp failed: {exc}") from exc
            for key in ("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR"):
                env[key] = self._sandbox_dir
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        runner = getattr(server, "sandbox_runner", None)
        policy = getattr(server, "sandbox_policy", None)
        try:
            if runner is not None and policy is not None:
                self._sandbox_proc = runner.spawn(
                    [*args, *server.args], env=env,
                    cwd=server.cwd or None, policy=policy,
                    timeout_seconds=server.timeout_seconds,
                )
                self.process = self._sandbox_proc.process
            else:
                self.process = subprocess.Popen(
                    [*args, *server.args],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env,
                    encoding="utf-8", errors="replace",
                    cwd=server.cwd or None, **popen_kwargs,
                )
        except OSError as exc:
            self._cleanup_sandbox()
            raise McpError(f"{server.name}: {exc}") from exc
        self.server = server
        self.next_id = 1
        self.lines: queue.Queue[str | None] = queue.Queue()
        self._oversize = False
        if (
            server.sandbox
            and os.name != "nt"
            and self._sandbox_proc is None
        ):
            self._apply_posix_limits()

        def reader() -> None:
            assert self.process.stdout is not None
            try:
                while True:
                    line = self.process.stdout.readline(MAX_LINE_BYTES + 1)
                    if not line:
                        break
                    if len(line) > MAX_LINE_BYTES:
                        self._oversize = True
                        try:
                            self.process.kill()
                        except OSError:
                            pass
                        break
                    self.lines.put(line)
            finally:
                self.lines.put(None)

        threading.Thread(target=reader, daemon=True).start()

    def _apply_posix_limits(self) -> None:
        """Best-effort per-process limits (no OS user/FS namespace sandbox)."""
        try:
            import resource

            cpu = max(2, int(self.server.timeout_seconds) + 1)
            limits = [
                (getattr(resource, "RLIMIT_CPU", None), (cpu, cpu + 1)),
                (getattr(resource, "RLIMIT_CORE", None), (0, 0)),
                (
                    getattr(resource, "RLIMIT_FSIZE", None),
                    (64 * 1024 * 1024, 64 * 1024 * 1024),
                ),
            ]
            prlimit = getattr(resource, "prlimit", None)
            if prlimit is None:
                return
            for kind, values in limits:
                if kind is None:
                    continue
                try:
                    prlimit(self.process.pid, kind, values)
                except (OSError, ValueError):
                    continue
        except Exception:  # noqa: BLE001 - platform-specific best effort
            return

    def _cleanup_sandbox(self) -> None:
        if self._sandbox_dir:
            shutil.rmtree(self._sandbox_dir, ignore_errors=True)
            self._sandbox_dir = None

    def _send(self, payload: dict[str, Any]) -> None:
        if self.process.stdin is None or self.process.poll() is not None:
            raise McpError(f"{self.server.name}: server exited")
        encoded = json.dumps(payload) + "\n"
        if len(encoded.encode("utf-8")) > MAX_LINE_BYTES:
            raise McpError(f"{self.server.name}: request too large")
        self.process.stdin.write(encoded)
        self.process.stdin.flush()

    def _read(self) -> dict[str, Any]:
        deadline = time.monotonic() + self.server.timeout_seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpError(f"{self.server.name}: response timeout")
            try:
                line = self.lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise McpError(f"{self.server.name}: response timeout") from exc
            if line is None:
                if self._oversize:
                    raise McpError(f"{self.server.name}: response line too large")
                raise McpError(f"{self.server.name}: server closed stdout")
            if len(line) > MAX_LINE_BYTES:
                raise McpError(f"{self.server.name}: response line too large")
            try:
                value = json.loads(line)
            except ValueError:
                continue  # log lines are allowed on stdout
            if isinstance(value, dict):
                return value

    def initialize(self) -> None:
        self._send({
            "jsonrpc": "2.0", "id": self.next_id, "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        })
        result = self._read()
        _rpc_error(result)
        self.next_id += 1
        try:
            self._send({
                "jsonrpc": "2.0", "method": "notifications/initialized",
                "params": {},
            })
        except McpError:
            pass

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self._send({
            "jsonrpc": "2.0", "id": request_id, "method": method,
            "params": params,
        })
        while True:
            value = self._read()
            if value.get("id") == request_id:
                _rpc_error(value)
                return value
            if "id" not in value:
                continue  # server notification

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params = {"cursor": cursor} if cursor else {}
            result = self.request("tools/list", params).get("result") or {}
            page = result.get("tools") if isinstance(result, dict) else None
            if isinstance(page, list):
                tools.extend(item for item in page if isinstance(item, dict))
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.request(
            "tools/call", {"name": name, "arguments": arguments}
        ).get("result") or {}
        return result if isinstance(result, dict) else {"content": result}

    def close(self) -> None:
        try:
            if self.process.stdin:
                self.process.stdin.close()
        except OSError:
            pass
        pid = self.process.pid
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                killpg = getattr(os, "killpg", None)
                getpgid = getattr(os, "getpgid", None)
                sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
                if killpg is not None and getpgid is not None:
                    killpg(getpgid(pid), sigkill)
                else:
                    self.process.terminate()
        except OSError:
            try:
                self.process.terminate()
            except OSError:
                pass
        sandbox_proc = self._sandbox_proc
        self._sandbox_proc = None
        if sandbox_proc is not None:
            try:
                sandbox_proc.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
        self._cleanup_sandbox()


def _session(server: McpServer) -> _HttpSession | _StdioSession:
    if server.transport == "stdio":
        return _StdioSession(server)
    if server.transport == "http":
        return _HttpSession(server)
    raise McpError(f"{server.name}: unsupported transport {server.transport}")


def discover(server: McpServer) -> list[McpTool]:
    session = _session(server)
    try:
        session.initialize()
        tools = session.list_tools()
    finally:
        close = getattr(session, "close", None)
        if close:
            close()
    out: list[McpTool] = []
    for item in tools:
        name = str(item.get("name") or "")
        if not name:
            continue
        schema = item.get("inputSchema")
        out.append(McpTool(
            server=server.name, name=name,
            description=str(item.get("description") or ""),
            input_schema=schema if isinstance(schema, dict) else {},
        ))
    return out


def call(server: McpServer, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    session = _session(server)
    try:
        session.initialize()
        result: dict[str, Any] = session.call_tool(tool_name, arguments)
    finally:
        close = getattr(session, "close", None)
        if close:
            close()
    return result


def wire_name(tool_key: str, server: str, tool: str) -> str:
    """OpenAI function names: [a-zA-Z0-9_-], max 64, deterministic + unique."""
    base = re.sub(r"[^a-zA-Z0-9_-]", "_", f"mcp_{server}_{tool}")[:48]
    digest = hashlib.sha256(tool_key.encode("utf-8")).hexdigest()[:8]
    return f"{base}_{digest}"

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

import hashlib
import ipaddress
import json
import os
import queue
import re
import shlex
import signal
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
    # SSRF protection: private/loopback/link-local targets require an explicit
    # admin opt-in on this server entry.
    allow_private_network: bool = False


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


def _is_blocked_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_http_url(server: McpServer, url: str) -> None:
    """Validate scheme, credentials and resolved address before any request."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise McpError(f"{server.name}: http(s) url required")
    if parts.username or parts.password:
        raise McpError(f"{server.name}: credentials in url are not allowed")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise McpError(f"{server.name}: invalid url port") from exc
    if server.allow_private_network:
        return
    try:
        infos = socket.getaddrinfo(
            parts.hostname, port, type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise McpError(f"{server.name}: url resolve failed: {exc}") from exc
    if not infos:
        raise McpError(f"{server.name}: url resolve failed")
    for info in infos:
        address = info[4][0]
        if _is_blocked_ip(str(address)):
            raise McpError(
                f"{server.name}: private/reserved network target is blocked "
                f"({parts.hostname}); set allowPrivateNetwork=true to opt in"
            )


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


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, server: McpServer) -> None:
        super().__init__()
        self.server = server

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: Any, headers: Any, newurl: str,
    ) -> Any:
        _validate_http_url(self.server, newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _HttpSession:
    def __init__(self, server: McpServer) -> None:
        _validate_http_url(server, server.url)
        self.server = server
        self.session_id: str | None = None
        self.next_id = 1
        self._opener = urllib.request.build_opener(
            _SafeRedirectHandler(server),
        )

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        _validate_http_url(self.server, self.server.url)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.server.headers,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(
            self.server.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self._opener.open(
                request, timeout=self.server.timeout_seconds,
            ) as response:
                body = response.read().decode("utf-8", errors="replace")
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self.session_id = session
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise McpError(f"{self.server.name}: HTTP {exc.code} {detail}") from exc
        except OSError as exc:
            raise McpError(f"{self.server.name}: {exc}") from exc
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
        if server.isolate_env:
            env = {
                key: os.environ[key] for key in self._RUNTIME_ENV
                if key in os.environ
            }
            # The JSON-RPC framing on stdin/stdout is UTF-8. Force Python
            # children on Windows off the legacy ANSI code page.
            env.setdefault("PYTHONIOENCODING", "utf-8")
            env.setdefault("PYTHONUTF8", "1")
            env.update(server.env)
        else:
            env = {**os.environ, **server.env}
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        try:
            self.process = subprocess.Popen(
                [*args, *server.args],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env,
                encoding="utf-8", errors="replace",
                cwd=server.cwd or None, **popen_kwargs,
            )
        except OSError as exc:
            raise McpError(f"{server.name}: {exc}") from exc
        self.server = server
        self.next_id = 1
        self.lines: queue.Queue[str | None] = queue.Queue()

        def reader() -> None:
            assert self.process.stdout is not None
            try:
                for line in self.process.stdout:
                    self.lines.put(line)
            finally:
                self.lines.put(None)

        threading.Thread(target=reader, daemon=True).start()

    def _send(self, payload: dict[str, Any]) -> None:
        if self.process.stdin is None or self.process.poll() is not None:
            raise McpError(f"{self.server.name}: server exited")
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()

    def _read(self) -> dict[str, Any]:
        try:
            line = self.lines.get(timeout=self.server.timeout_seconds)
        except queue.Empty as exc:
            raise McpError(f"{self.server.name}: response timeout") from exc
        if line is None:
            raise McpError(f"{self.server.name}: server closed stdout")
        if len(line) > MAX_LINE_BYTES:
            raise McpError(f"{self.server.name}: response line too large")
        try:
            value = json.loads(line)
        except ValueError:
            return self._read()  # log lines are allowed on stdout
        if not isinstance(value, dict):
            return self._read()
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

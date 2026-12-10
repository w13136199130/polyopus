"""Minimal stdio MCP server used by plugin runtime tests and demos.

Not a general-purpose server: it implements just enough JSON-RPC for
`initialize`, `tools/list` and `tools/call` so the D3 plugin path can be
exercised without a network or third-party dependency.
"""

from __future__ import annotations

import json
import sys
from typing import Any

TOOLS = [{
    "name": "echo",
    "description": "回显输入文本",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
}]


def _result(request_id: Any, result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": request_id, "result": result,
    }, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        method = str(message.get("method") or "")
        request_id = message.get("id")
        if method == "initialize":
            _result(request_id, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "polyopus-example-mcp", "version": "1.0.0"},
            })
        elif method == "tools/list":
            _result(request_id, {"tools": TOOLS})
        elif method == "tools/call":
            params = message.get("params") or {}
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            if name != "echo":
                _result(request_id, {
                    "isError": True,
                    "content": [{"type": "text", "text": f"unknown tool: {name}"}],
                })
                continue
            text = str(arguments.get("text") or "")
            _result(request_id, {
                "content": [{"type": "text", "text": text}],
            })
        elif request_id is not None:
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32601, "message": "method not found"},
            }) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

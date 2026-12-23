"""Isolated child runner for async builtin tools (LV1-05).

Invoked as ``python -m polyopus.workers.async_tool_child <request> <response>``.
The parent supervisor runs this module in a new process group and kills the
whole group on timeout/cancel, so a blocked async tool never leaves a lingering
worker thread/process behind.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Importing the domain service registers non-filesystem builtin handlers
# (web.fetch, agent.list, ...) that are safe to run without a DB connection.
from polyopus.domains.tools import service as _tool_domain  # noqa: F401
from polyopus.kernel.tools import ToolError, dispatch


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 2
    request_path = Path(argv[1])
    response_path = Path(argv[2])
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        result = dispatch(
            str(request["internal"]),
            Path(str(request["workspace"])),
            str(request["arguments_json"]),
        )
        payload: dict[str, object] = {
            "ok": True,
            "output": result.output,
        }
    except ToolError as exc:
        payload = {"ok": False, "code": exc.code, "message": str(exc)}
    except BaseException as exc:  # noqa: BLE001 - relay to supervisor
        payload = {
            "ok": False,
            "code": "TOOL_FAILED",
            "message": f"{type(exc).__name__}: {exc}"[:500],
        }
    response_path.write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

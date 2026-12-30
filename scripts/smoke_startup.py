"""LV3-03 real startup smoke test (packaged/CLI entry point, both OSes).

Starts a real ``python -m polyopus serve`` process on an ephemeral loopback
port with an isolated temp database/workspace, then verifies:
  - /healthz and /readyz respond;
  - the built frontend index is served;
  - admin login and authenticated /api/v1/auth/me work;
  - a chat turn created through the HTTP API completes via the embedded worker.

The server is always terminated and temp state removed. Exit 0 only if every
check passes.

Usage:
    uv run python scripts/smoke_startup.py
    uv run python scripts/smoke_startup.py --json
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "startup-smoke-pw"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(base: str, process: subprocess.Popen[bytes],
                     timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"server exited early with code {process.returncode}"
            )
        try:
            with urllib.request.urlopen(
                f"{base}/healthz", timeout=2,
            ) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode("utf-8"))
                    if isinstance(data, dict) and data.get("version"):
                        return data
        except Exception as exc:  # noqa: BLE001 - polling startup
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.2)
    raise RuntimeError(f"server not healthy within {timeout}s: {last_error}")


def _opener() -> urllib.request.OpenerDirector:
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(jar),
    )


def _request(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, str]:
    data = (
        json.dumps(body).encode("utf-8") if body is not None else None
    )
    request = urllib.request.Request(url, data=data, method=method)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _json(status: int, raw: str) -> dict[str, Any]:
    if status < 200 or status >= 300:
        raise RuntimeError(f"unexpected HTTP {status}: {raw[:300]}")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise RuntimeError(f"expected JSON object, got {type(parsed).__name__}")
    return parsed


def run_smoke(*, timeout: float = 60.0) -> dict[str, Any]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    checks: list[str] = []
    with tempfile.TemporaryDirectory(
        prefix="polyopus-startup-smoke-", ignore_cleanup_errors=True,
    ) as tmp:
        temp = Path(tmp)
        db_path = temp / "smoke.db"
        workspace = temp / "workspace"
        data_dir = temp / "data"
        workspace.mkdir()
        data_dir.mkdir()
        env = dict(os.environ)
        pythonpath = [str(ROOT / "src"), str(ROOT)]
        if env.get("PYTHONPATH"):
            pythonpath.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(pythonpath)
        env.update({
            "POLY_ENV": "dev",
            "POLY_CONFIG_FILE": str(temp / "config.json"),
            "POLY_DB_PATH": str(db_path),
            "POLY_DATA_DIR": str(data_dir),
            "POLY_WORKSPACE_DIR": str(workspace),
            "POLY_SECRET_KEY": "startup-smoke-secret-key",
            "POLY_ADMIN_PASSWORD": PASSWORD,
            "POLY_ALLOW_FAKE_MODEL": "1",
            "POLY_MODEL_BASE_URL": "",
            "POLY_MODEL_API_KEY": "",
            "POLY_MODEL_NAME": "",
            "POLY_API_RATE_LIMIT_PER_MINUTE": "0",
            "POLY_EMBEDDED_WORKER": "true",
            "POLY_SKILL_MARKET_MODE": "local",
            "POLY_E2E_RESET": "0",
        })
        log_path = temp / "server.log"
        log_file = log_path.open("wb")
        process = subprocess.Popen(
            [sys.executable, "-m", "polyopus", "serve",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT,
        )
        try:
            try:
                health = _wait_for_health(base, process, timeout)
            except Exception as exc:
                log_file.flush()
                tail = log_path.read_text(
                    encoding="utf-8", errors="replace",
                )[-2000:]
                raise RuntimeError(
                    f"startup failed; server log tail:\n{tail}"
                ) from exc
            if not health.get("version"):
                raise RuntimeError("healthz missing version")
            checks.append("healthz")

            opener = _opener()
            status, raw = _request(opener, "GET", f"{base}/readyz")
            ready = _json(status, raw)
            if "status" not in ready:
                raise RuntimeError("readyz missing status")
            checks.append("readyz")

            status, raw = _request(opener, "GET", f"{base}/")
            if status != 200 or "<html" not in raw.lower():
                raise RuntimeError(
                    f"frontend index not served: HTTP {status} {raw[:120]}"
                )
            checks.append("frontend-index")

            status, raw = _request(opener, "POST", f"{base}/api/v1/auth/login", {
                "username": "admin", "password": PASSWORD,
            })
            login = _json(status, raw)
            if not isinstance(login.get("user"), dict):
                raise RuntimeError("login response missing user")
            checks.append("login")

            status, raw = _request(opener, "GET", f"{base}/api/v1/auth/me")
            me = _json(status, raw)
            if me.get("user", {}).get("username") != "admin":
                raise RuntimeError("auth/me did not return admin")
            checks.append("auth-me")

            status, raw = _request(
                opener, "POST", f"{base}/api/v1/threads",
                {"title": "startup smoke"},
            )
            thread = _json(status, raw)
            thread_id = str(thread.get("threadId") or "")
            if not thread_id:
                raise RuntimeError("thread creation returned no threadId")
            status, raw = _request(
                opener, "POST", f"{base}/api/v1/threads/{thread_id}/turns",
                {"content": "startup smoke turn"},
            )
            _json(status, raw)
            checks.append("turn-queued")

            deadline = time.monotonic() + timeout
            completed = False
            while time.monotonic() < deadline:
                status, raw = _request(
                    opener, "GET",
                    f"{base}/api/v1/threads/{thread_id}/messages",
                )
                messages = _json(status, raw).get("items") or []
                if any(
                    isinstance(item, dict)
                    and item.get("role") == "assistant"
                    and item.get("status") == "completed"
                    for item in messages
                ):
                    completed = True
                    break
                if process.poll() is not None:
                    raise RuntimeError(
                        f"server exited during turn: {process.returncode}"
                    )
                time.sleep(0.2)
            if not completed:
                raise RuntimeError("embedded worker did not complete the turn")
            checks.append("embedded-worker-turn")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            log_file.close()
    return {"version": 1, "ok": True, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LV3-03 startup smoke test")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args(argv)
    try:
        report = run_smoke(timeout=args.timeout)
    except Exception as exc:  # noqa: BLE001 - smoke reports any failure
        report = {"version": 1, "ok": False,
                  "error": f"{type(exc).__name__}: {exc}"}
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"STARTUP SMOKE: FAIL — {report['error']}")
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for check in report["checks"]:
            print(f"ok    {check}")
        print("STARTUP SMOKE: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

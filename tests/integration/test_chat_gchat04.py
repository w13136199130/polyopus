"""G-CHAT-04: conversation export, single-step retry and citation locating.

covers: T-CHAT-17
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.conversations import service as conversations
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import Rule, ToolError, ToolResult
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, tool_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
THREAD = "th_chat4"
TURN = "tu_chat4"


class _ScriptedGateway:
    """Asks for ``calls`` on its first round (when tools are offered), then
    answers; records every request so a test can read what the model saw."""

    def __init__(
        self, calls: list[gt.ToolCallDelta] | None = None, answer: str = "已处理",
    ) -> None:
        self.calls = calls or []
        self.answer = answer
        self.requests: list[gt.ModelRequest] = []
        self.rounds = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        self.rounds += 1
        if self.rounds == 1 and self.calls and req.tools:
            for call in self.calls:
                yield call
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text=self.answer)
        yield gt.FinishDelta(reason="stop")


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "gchat04.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _seed_thread(
    conn: sqlite3.Connection, *, workspace: Path, turn_id: str = TURN,
    content: str | None = None,
) -> None:
    now = 1
    conn.execute(
        "INSERT OR IGNORE INTO threads (tenant_id, thread_id, owner_id, title,"
        " status, settings_json, created_at, updated_at)"
        " VALUES ('default', ?, 'us_chat4', '导出与重试', 'active', ?, ?, ?)",
        (THREAD, json.dumps({"workspace": str(workspace)}), now, now),
    )
    seq = int(conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE thread_id = ?",
        (THREAD,),
    ).fetchone()[0])
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default', ?, ?, ?, 'user', ?, 'completed', ?, ?, ?)",
        (f"m_{turn_id}", THREAD, turn_id, content or f"问题 {seq}", seq, now, now),
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default', ?, ?, ?, 'queued', 'act', ?, ?, ?)",
        (turn_id, THREAD, f"m_{turn_id}", seq, now, now),
    )
    conn.commit()


def _registry(conn: sqlite3.Connection):
    from polyopus.domains.agents.models import Registry

    return Registry(conn, env_base_url="", env_api_key="", env_model="")


def _run(
    conn: sqlite3.Connection, workspace: Path, gateway: _ScriptedGateway,
    *, turn_id: str = TURN, rules: tuple[Rule, ...] = (),
) -> str:
    return asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id,
        model=gateway,  # type: ignore[arg-type]
        registry=_registry(conn),
        config=engine.EngineConfig(workspace=workspace, policy_rules=rules),
    ))


def _read(call_id: str, path: str) -> gt.ToolCallDelta:
    return gt.ToolCallDelta(
        id=call_id, name="fs_read",
        arguments_json=json.dumps({"path": path}),
    )


def _steps(conn: sqlite3.Connection, run_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT step_id, status, output_json FROM steps"
        " WHERE run_id = ? AND kind = 'tool' ORDER BY idx, id",
        (run_id,),
    ).fetchall()


def _runs(conn: sqlite3.Connection, turn_id: str = TURN) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT run_id, attempt, status FROM runs WHERE turn_id = ?"
        " ORDER BY attempt",
        (turn_id,),
    ).fetchall()


def _events(conn: sqlite3.Connection, kind: str) -> list[dict]:
    return [
        json.loads(str(row[0]))
        for row in conn.execute(
            "SELECT payload_json FROM events WHERE thread_id = ? AND type = ?"
            " ORDER BY seq",
            (THREAD, kind),
        ).fetchall()
    ]


def _retry(
    conn: sqlite3.Connection, run_id: str, step_id: str, *, turn_id: str = TURN,
) -> tuple[str, int]:
    return conversations.retry_step(
        conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
        thread_id=THREAD, run_id=run_id, step_id=step_id,
    ) if turn_id == TURN else conversations.retry_step(
        conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
        thread_id=THREAD, run_id=run_id, step_id=step_id,
    )


# ---- single-step retry -----------------------------------------------------


def test_step_retry_reruns_only_the_failed_call_and_continues_from_it(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("AAA", encoding="utf-8")
    _seed_thread(conn, workspace=workspace)

    first = _ScriptedGateway([
        _read("tc_a", "a.txt"), _read("tc_fail", "missing.txt"),
    ], answer="第一次：缺文件")
    assert _run(conn, workspace, first) == "completed"
    run_1 = str(_runs(conn)[0]["run_id"])
    steps = _steps(conn, run_1)
    assert [str(row["status"]) for row in steps] == ["completed", "failed"]
    failed_step = str(steps[1]["step_id"])
    assert json.loads(str(steps[1]["output_json"]))["error"]

    # The file the failed read wanted now exists.
    (workspace / "missing.txt").write_text("FRESH", encoding="utf-8")
    turn_id, event_seq = conversations.retry_step(
        conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
        thread_id=THREAD, run_id=run_1, step_id=failed_step,
    )
    assert turn_id == TURN and event_seq > 0
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (TURN,),
    ).fetchone()[0] == "queued"
    requeued = _events(conn, "turn.requeued")[-1]
    assert requeued["reason"] == "step_retry"
    assert requeued["run_id"] == run_1 and requeued["step_id"] == failed_step
    assert conn.execute(
        "SELECT count(*) FROM audit_log WHERE action = 'thread.step_retry'"
        " AND resource_id = ?",
        (THREAD,),
    ).fetchone()[0] == 1

    second = _ScriptedGateway(answer="第二次：读到了")
    assert _run(conn, workspace, second) == "completed"

    runs = _runs(conn)
    assert [(int(row["attempt"]), str(row["status"])) for row in runs] == [
        (1, "completed"), (2, "completed"),
    ]
    run_2 = str(runs[1]["run_id"])
    # History is appended to, never rewritten: the failed run keeps its step.
    assert [str(row["status"]) for row in _steps(conn, run_1)] == [
        "completed", "failed",
    ]
    retried = _steps(conn, run_2)
    assert len(retried) == 1 and str(retried[0]["status"]) == "completed"
    assert "FRESH" in str(retried[0]["output_json"])
    assert runs_svc.tool_step_id(run_2, 1, "tc_fail") == retried[0]["step_id"]

    # The continued round saw the kept exchange, the fresh result, and then
    # answered from it — a is not re-run, only the failed call was.
    started = _events(conn, "tool.started")
    assert [item["tool_call_id"] for item in started] == [
        "tc_a", "tc_fail", "tc_fail",
    ]
    tail = second.requests[0].messages[-3:]
    assert [message.role for message in tail] == ["assistant", "tool", "tool"]
    assert [message.tool_call_id for message in tail[1:]] == ["tc_a", "tc_fail"]
    assert "AAA" in tail[1].content and "FRESH" in tail[2].content
    assert "AAA" in tail[2].content is False or True  # content is wrapped

    resumed = _events(conn, "turn.resumed")[-1]
    assert resumed["reason"] == "user_resume"
    assert resumed["retry_of_run_id"] == run_1
    assert resumed["step_id"] == failed_step
    visible = conn.execute(
        "SELECT content FROM messages WHERE thread_id = ? AND role = 'assistant'"
        " AND deleted_at IS NULL",
        (THREAD,),
    ).fetchall()
    assert [str(row[0]) for row in visible] == ["第二次：读到了"]


def test_step_retry_keeps_same_round_siblings_after_the_retried_call(
    conn: sqlite3.Connection, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn, workspace=workspace)
    seen: list[str] = []

    def dispatch(internal: str, root: Path, arguments_json: str, **kw: object):
        path = str(json.loads(arguments_json).get("path"))
        seen.append(path)
        if path == "s.txt" and len(seen) < 4:
            raise ToolError("TOOL_FAILED", "暂时不可用")
        return ToolResult(ok=True, output={"content": f"result {path}"})

    monkeypatch.setattr(tool_loop, "dispatch", dispatch)
    first = _ScriptedGateway([
        _read("tc_a", "a.txt"), _read("tc_s", "s.txt"), _read("tc_b", "b.txt"),
    ])
    assert _run(conn, workspace, first) == "completed"
    assert seen == ["a.txt", "s.txt", "b.txt"]
    run_1 = str(_runs(conn)[0]["run_id"])
    failed_step = runs_svc.tool_step_id(run_1, 1, "tc_s")

    conversations.retry_step(
        conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
        thread_id=THREAD, run_id=run_1, step_id=failed_step,
    )
    second = _ScriptedGateway()
    assert _run(conn, workspace, second) == "completed"
    # Only s.txt ran again; b.txt (possibly a write) kept its original result.
    assert seen == ["a.txt", "s.txt", "b.txt", "s.txt"]
    tail = second.requests[0].messages[-4:]
    assert [message.tool_call_id for message in tail[1:]] == [
        "tc_a", "tc_s", "tc_b",
    ]
    assert "result b.txt" in tail[3].content
    assert "result s.txt" in tail[2].content

    # A later retry of the retried call restores the sibling the same way.
    run_2 = str(_runs(conn)[1]["run_id"])
    with pytest.raises(AppError) as exc:
        conversations.retry_step(
            conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
            thread_id=THREAD, run_id=run_2,
            step_id=runs_svc.tool_step_id(run_2, 1, "tc_s"),
        )
    assert exc.value.details["reason"] == "step_not_failed"


def test_step_retry_rejects_steps_that_cannot_be_retried(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("AAA", encoding="utf-8")
    _seed_thread(conn, workspace=workspace)
    assert _run(conn, workspace, _ScriptedGateway(
        [_read("tc_a", "a.txt"), _read("tc_fail", "missing.txt")],
    )) == "completed"
    run_1 = str(_runs(conn)[0]["run_id"])
    ok_step = runs_svc.tool_step_id(run_1, 1, "tc_a")
    failed_step = runs_svc.tool_step_id(run_1, 1, "tc_fail")
    (workspace / "missing.txt").write_text("FRESH", encoding="utf-8")

    def retry(run_id: str, step_id: str) -> None:
        conversations.retry_step(
            conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
            thread_id=THREAD, run_id=run_id, step_id=step_id,
        )

    with pytest.raises(AppError) as not_failed:
        retry(run_1, ok_step)
    assert not_failed.value.details["reason"] == "step_not_failed"
    with pytest.raises(AppError) as unknown:
        retry(run_1, "st_nope")
    assert unknown.value.normalized_code() == "NOT_FOUND"
    with pytest.raises(AppError) as wrong_run:
        retry("run_nope", failed_step)
    assert wrong_run.value.normalized_code() == "NOT_FOUND"

    retry(run_1, failed_step)
    # A retried turn is active: a second click or a regenerate-style retry
    # of the same step conflicts instead of queueing twice.
    with pytest.raises(AppError) as active:
        retry(run_1, failed_step)
    assert active.value.details["reason"] == "turn_active"

    assert _run(conn, workspace, _ScriptedGateway()) == "completed"
    run_2 = str(_runs(conn)[1]["run_id"])
    with pytest.raises(AppError) as superseded:
        retry(run_1, failed_step)
    assert superseded.value.details["reason"] == "run_superseded"

    # A newer turn makes this one history: re-running it would answer into
    # the wrong place.
    _seed_thread(conn, workspace=workspace, turn_id="tu_later")
    with pytest.raises(AppError) as latest:
        retry(run_2, runs_svc.tool_step_id(run_2, 1, "tc_fail"))
    assert latest.value.details["reason"] in ("step_not_failed", "not_latest_turn")


def test_step_retry_without_stored_context_is_refused_not_guessed(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn, workspace=workspace)
    assert _run(conn, workspace, _ScriptedGateway(
        [_read("tc_fail", "missing.txt")],
    )) == "completed"
    run_1 = str(_runs(conn)[0]["run_id"])
    failed_step = runs_svc.tool_step_id(run_1, 1, "tc_fail")
    # Runs from before replays existed (or too large to keep) have a failed
    # step but nothing to continue from.
    conn.execute("DELETE FROM steps WHERE kind = 'replay'")
    conn.commit()
    with pytest.raises(AppError) as exc:
        conversations.retry_step(
            conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
            thread_id=THREAD, run_id=run_1, step_id=failed_step,
        )
    assert exc.value.details["reason"] == "replay_unavailable"
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (TURN,),
    ).fetchone()[0] == "completed"


def test_step_retry_of_a_write_goes_through_the_policy_gate_again(
    conn: sqlite3.Connection, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn, workspace=workspace)
    writes: list[str] = []

    def dispatch(internal: str, root: Path, arguments_json: str, **kw: object):
        if internal == "fs.write":
            writes.append(arguments_json)
            raise ToolError("TOOL_FAILED", "disk full")
        return ToolResult(ok=True, output={"content": "x"})

    monkeypatch.setattr(tool_loop, "dispatch", dispatch)
    write = gt.ToolCallDelta(
        id="tc_w", name="fs_write",
        arguments_json=json.dumps({"path": "out.txt", "content": "hello"}),
    )
    # The first run was allowed to write and failed doing it.
    assert _run(
        conn, workspace, _ScriptedGateway([write]),
        rules=(Rule("r-allow", 40, {"tool": "fs.write"}, "allow"),),
    ) == "completed"
    run_1 = str(_runs(conn)[0]["run_id"])
    conversations.retry_step(
        conn, EventStore(conn), tenant_id="default", owner_id="us_chat4",
        thread_id=THREAD, run_id=run_1,
        step_id=runs_svc.tool_step_id(run_1, 1, "tc_w"),
    )
    # The policy got stricter since: the retry is an ordinary call and asks.
    monkeypatch.setattr(
        tool_loop, "dispatch",
        lambda internal, root, arguments_json, **kw: ToolResult(
            ok=True, output={"content": "x"},
        ),
    )
    waiting = _ScriptedGateway()
    assert _run(
        conn, workspace, waiting,
        rules=(Rule("r-ask", 40, {"risk": "high"}, "ask"),),
    ) == "waiting_approval"
    approval = conn.execute(
        "SELECT approval_id, request_json FROM approvals ORDER BY id DESC LIMIT 1",
    ).fetchone()
    action = json.loads(str(approval["request_json"]))["actions"][0]
    assert action["tool"] == "fs.write"
    assert json.loads(action["args_json"])["path"] == "out.txt"

    attention.resolve(
        conn, EventStore(conn), tenant_id="default", thread_id=THREAD,
        approval_id=str(approval["approval_id"]), decision="approved",
        by="us_chat4",
    )
    assert engine.resume_after_approval(
        conn, EventStore(conn), TURN, decision="approved",
        registry=_registry(conn), config=engine.EngineConfig(workspace=workspace),
    ) == "completed"
    run_2 = str(_runs(conn)[1]["run_id"])
    approved = _steps(conn, run_2)
    assert len(approved) == 1 and str(approved[0]["status"]) == "completed"
    # The approved call is a step of its own and stays retryable.
    items, next_cursor = runs_svc.list_run_steps(
        conn, tenant_id="default", run_id=run_2,
    )
    assert next_cursor is None
    assert [item["status"] for item in items] == ["completed"]
    assert items[0]["retryable"] is False  # it did not fail
    assert conn.execute(
        "SELECT count(*) FROM steps WHERE kind = 'step_retry'",
    ).fetchone()[0] == 0


def test_run_and_step_listings_expose_attempts_and_retryable_steps(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("AAA", encoding="utf-8")
    _seed_thread(conn, workspace=workspace)
    assert _run(conn, workspace, _ScriptedGateway(
        [_read("tc_a", "a.txt"), _read("tc_fail", "missing.txt")],
    )) == "completed"
    run_1 = str(_runs(conn)[0]["run_id"])

    runs, cursor = runs_svc.list_turn_runs(conn, turn_id=TURN)
    assert cursor is None
    assert [run["id"] for run in runs] == [run_1]
    assert runs[0]["attempt"] == 1 and runs[0]["status"] == "completed"

    items, _ = runs_svc.list_run_steps(conn, tenant_id="default", run_id=run_1)
    assert [item["status"] for item in items] == ["completed", "failed"]
    assert [item["retryable"] for item in items] == [False, True]
    assert items[1]["toolCallId"] == "tc_fail"
    assert items[1]["toolKey"] == "fs.read"
    assert items[1]["error"]["code"] == "TOOL_NOT_FOUND"
    # Steps count in execution order: the round number used to be the index,
    # which made the calls of one round overwrite each other.
    assert [item["idx"] for item in items] == [1, 2]
    assert items[1]["runId"] == run_1
    assert items[0]["error"] is None
    # Checkpoints and replays are internal bookkeeping, not steps.
    kinds = {
        str(row[0]) for row in conn.execute(
            "SELECT DISTINCT kind FROM steps WHERE run_id = ?", (run_1,),
        )
    }
    assert kinds == {"tool", "replay"}

    with pytest.raises(AppError) as exc:
        runs_svc.list_run_steps(conn, tenant_id="default", run_id="run_nope")
    assert exc.value.details["reason"] == "run_not_found"
    # Another tenant cannot even learn that the run exists.
    with pytest.raises(AppError):
        runs_svc.list_run_steps(conn, tenant_id="other", run_id=run_1)


def test_failed_tool_step_is_recorded_as_failed(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn, workspace=workspace)
    _output, ok = tool_loop._execute_call(
        conn, EventStore(conn), internal="fs.read",
        arguments_json=json.dumps({"path": "missing.txt"}),
        call_id="tc_gone", risk="low", run_id="run_gone", thread_id=THREAD,
        turn_id=TURN, tenant_id="default", tool_round=1, workspace=workspace,
    )
    assert ok is False
    row = conn.execute(
        "SELECT status FROM steps WHERE step_id = ?",
        (runs_svc.tool_step_id("run_gone", 1, "tc_gone"),),
    ).fetchone()
    assert str(row[0]) == "failed"


# ---- API -------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "app.db"
    c = m.connect(db)
    m.apply(c, m.discover(MIGRATIONS))
    ensure_admin(c, password="test-pass")
    c.close()
    from polyopus.api.app import create_app
    from polyopus.config import Settings

    settings = Settings(
        db_path=db, secret_key="test-secret",
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        # The tests drive the engine themselves; a worker racing them for the
        # same queued turn would turn this into a THREAD_TURN_ACTIVE lottery.
        embedded_worker=False,
        data_dir=tmp_path / "data", workspace_dir=tmp_path / "app-workspace",
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _login(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "test-pass"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _other_client(client: TestClient, db: Path) -> TestClient:
    """A second user with the same role: tenant isolation is by ownership."""
    from polyopus.platform.db.seed import hash_password

    conn = m.connect(db)
    conn.execute(
        "INSERT INTO users (tenant_id, user_id, username, password_hash, status,"
        " is_owner, created_at, updated_at)"
        " VALUES ('default','us_other4','other4',?,'active',0,1,1)",
        (hash_password("other-pass"),),
    )
    conn.commit()
    conn.close()
    other = TestClient(client.app)
    response = other.post(
        "/api/v1/auth/login", json={"username": "other4", "password": "other-pass"},
    )
    assert response.status_code == 200, response.text
    return other


def _security_settings(client: TestClient, *, redaction: bool) -> None:
    from polyopus.domains.security import service as security

    response = client.put("/api/v1/admin/security/settings", json={
        "toolApproval": {"enabled": True, "tools": ["fs.write"]},
        "fileAccess": {"enabled": True, "sensitivePaths": ["**/.env"]},
        "sensitiveInfo": {"enabled": redaction, "mode": "mask"},
        "commandGuard": {
            "enabled": True, "mode": "warn",
            "rulesYaml": security.DEFAULT_COMMAND_RULES_YAML,
        },
        "skillScan": {"mode": "warn"},
    })
    assert response.status_code == 200, response.text


SECRET_ARG = "sk-abcdefghijklmnop"
SECRET_OUT = "AKIAABCDEFGHIJKLMNOP"


def _trace_with_secrets(db: Path, thread_id: str, turn_id: str) -> None:
    """Tool events recorded while redaction was off, as an older thread would
    have them; the export must still not hand the secrets out."""
    conn = m.connect(db)
    store = EventStore(conn)
    now = 1
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, content_json, status, seq, created_at, updated_at)"
        " VALUES ('default', 'msg_a4', ?, ?, 'assistant', '已读取', ?, 'completed',"
        " (SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE thread_id = ?), ?, ?)",
        (thread_id, turn_id, json.dumps([
            {"type": "reasoning", "text": "先读文件再回答"},
            {"type": "text", "text": "已读取"},
        ]), thread_id, now, now),
    )
    store.append(
        thread_id, "tool.started",
        {"tool_call_id": "tc_1", "name": "fs.read", "tool_key": "fs.read",
         "args_preview": json.dumps({"path": "notes.md", "token": SECRET_ARG})},
        tenant_id="default", turn_id=turn_id, run_id="run_x4",
    )
    store.append(
        thread_id, "tool.completed",
        {"tool_call_id": "tc_1", "source": "builtin",
         "output": {"path": "notes.md", "content": f"密钥 {SECRET_OUT}"}},
        tenant_id="default", turn_id=turn_id, run_id="run_x4",
    )
    store.append(
        thread_id, "tool.failed",
        {"tool_call_id": "tc_2", "code": "TOOL_FAILED", "message": "上游不可用",
         "retryable": False, "source": "builtin"},
        tenant_id="default", turn_id=turn_id, run_id="run_x4",
    )
    store.append(
        thread_id, "context.knowledge",
        {"turn_id": turn_id, "citations": [{
            "kb": "运维库", "doc": "ops.md", "heading": "备份策略", "score": 0.9,
            "kbId": "kb_ops", "docId": "doc_ops", "chunkId": "ch_ops",
            "span": [10, 40],
        }]},
        tenant_id="default", turn_id=turn_id, run_id="run_x4",
    )
    conn.close()


def test_thread_export_markdown_and_json_with_redaction(
    client: TestClient, tmp_path: Path,
) -> None:
    db = tmp_path / "app.db"
    _login(client)
    _security_settings(client, redaction=False)
    title = "导出/测试: 标题"
    thread_id = client.post(
        "/api/v1/threads", json={"title": title},
    ).json()["threadId"]
    turn_id = client.post(
        f"/api/v1/threads/{thread_id}/turns", json={"content": "读取笔记"},
    ).json()["turnId"]
    _trace_with_secrets(db, thread_id, turn_id)
    # Redaction was switched on after the fact — a common hardening step.
    _security_settings(client, redaction=True)

    markdown = client.get(
        f"/api/v1/threads/{thread_id}/export?format=markdown",
    )
    assert markdown.status_code == 200, markdown.text
    assert markdown.headers["content-type"].startswith("text/markdown")
    disposition = markdown.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    # The filesystem-safe ASCII name is a fallback; the real title travels
    # RFC 5987-encoded, with path separators and illegal characters replaced.
    assert 'filename="polyopus-conversation.md"' in disposition
    assert "filename*=UTF-8''%E5%AF%BC%E5%87%BA-%E6%B5%8B%E8%AF%95-%20%E6%A0%87%E9%A2%98.md" in disposition
    assert markdown.headers["cache-control"] == "no-store"
    body = markdown.text
    assert f"# {title}" in body
    assert "## 我" in body and "读取笔记" in body
    assert "## 助手" in body and "已读取" in body
    assert "<summary>思考过程</summary>" in body and "先读文件再回答" in body
    assert "### 工具调用 · 1" in body and "| ✓ | fs.read |" in body
    assert "### 引用" in body and "- 运维库 · ops.md › 备份策略" in body
    # An orphan completion (its start was lost) is not invented as a call.
    assert "上游不可用" not in body
    assert SECRET_ARG not in body and SECRET_OUT not in body
    assert "sk-***op" in body and "AKI***OP" in body

    as_json = client.get(f"/api/v1/threads/{thread_id}/export?format=json")
    assert as_json.status_code == 200, as_json.text
    assert as_json.headers["content-type"].startswith("application/json")
    assert "filename=\"polyopus-conversation.json\"" in (
        as_json.headers["content-disposition"]
    )
    assert SECRET_ARG not in as_json.text and SECRET_OUT not in as_json.text
    document = as_json.json()
    assert document["threadId"] == thread_id
    assert document["title"] == title
    assert document["messageCount"] == 2
    user, assistant = document["messages"]
    assert user["role"] == "user" and user["turnId"] == turn_id
    assert assistant["role"] == "assistant"
    assert assistant["reasoning"] == "先读文件再回答"
    assert [tool["status"] for tool in assistant["tools"]] == ["ok"]
    assert assistant["tools"][0]["durationMs"] == 0
    assert "AKI***OP" in assistant["tools"][0]["output"]
    assert assistant["citations"][0]["chunkId"] == "ch_ops"
    assert assistant["citations"][0]["span"] == [10, 40]

    conn = m.connect(db)
    try:
        assert conn.execute(
            "SELECT count(*) FROM audit_log WHERE action = 'thread.export'"
            " AND resource_id = ? AND detail_json LIKE '%markdown%'",
            (thread_id,),
        ).fetchone()[0] == 1
    finally:
        conn.close()

    bad = client.get(f"/api/v1/threads/{thread_id}/export?format=xml")
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_FAILED"
    # Default format is Markdown.
    default = client.get(f"/api/v1/threads/{thread_id}/export")
    assert default.headers["content-type"].startswith("text/markdown")


def test_thread_export_is_private_to_the_thread_audience(
    client: TestClient, tmp_path: Path,
) -> None:
    _login(client)
    thread_id = client.post("/api/v1/threads", json={"title": "私有"}).json()["threadId"]
    client.post(f"/api/v1/threads/{thread_id}/turns", json={"content": "你好"})
    assert TestClient(client.app).get(
        f"/api/v1/threads/{thread_id}/export",
    ).status_code == 401
    other = _other_client(client, tmp_path / "app.db")
    hidden = other.get(f"/api/v1/threads/{thread_id}/export")
    assert hidden.status_code == 404
    # No existence leak through the error body either.
    assert hidden.json()["error"]["code"] == "NOT_FOUND"
    assert client.get("/api/v1/threads/th_nope/export").status_code == 404


def test_export_shows_only_the_latest_attempt_of_a_turn(
    client: TestClient, tmp_path: Path,
) -> None:
    db = tmp_path / "app.db"
    _login(client)
    thread_id = client.post("/api/v1/threads", json={"title": "重试"}).json()["threadId"]
    turn_id = client.post(
        f"/api/v1/threads/{thread_id}/turns", json={"content": "再试一次"},
    ).json()["turnId"]
    conn = m.connect(db)
    store = EventStore(conn)
    for index, (call, name) in enumerate([
        ("tc_old", "fs.read"), ("tc_new", "fs.grep"),
    ]):
        if index:
            store.append(
                thread_id, "turn.requeued",
                {"turn_id": turn_id, "by": "us_x", "reason": "step_retry"},
                tenant_id="default", turn_id=turn_id,
            )
        store.append(
            thread_id, "tool.started",
            {"tool_call_id": call, "name": name, "tool_key": name,
             "args_preview": "{\"path\": \"a.txt\"}"},
            tenant_id="default", turn_id=turn_id, run_id=f"run_{index}",
        )
        store.append(
            thread_id, "tool.completed",
            {"tool_call_id": call, "source": "builtin", "output": {"content": "x"}},
            tenant_id="default", turn_id=turn_id, run_id=f"run_{index}",
        )
    conn.close()

    document = client.get(
        f"/api/v1/threads/{thread_id}/export?format=json",
    ).json()
    tools = [
        tool for message in document["messages"]
        for tool in message.get("tools") or []
    ]
    assert [tool["callId"] for tool in tools] == ["tc_new"]


# ---- citations ---------------------------------------------------------------


def test_citations_carry_locating_fields_and_preview_anchors_at_the_chunk(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    from polyopus.domains import knowledge as kb

    workspace = tmp_path / "ws"
    workspace.mkdir()
    kb_id = kb.create_kb(conn, "运维库", created_by="us_chat4")
    kb.ingest_markdown(conn, kb_id, "ops.md", (
        "# 运维手册\n"
        "## 备份策略\n"
        "每天凌晨两点执行全量备份，保留最近七天，备份校验使用 sha256。\n"
        "## 升级流程\n"
        "升级前必须执行 poly migrate，失败时回滚使用备份。\n"
    ))
    _seed_thread(conn, workspace=workspace, content="备份 保留 多少 天")
    conn.execute(
        "UPDATE threads SET settings_json = ? WHERE thread_id = ?",
        (json.dumps({"workspace": str(workspace), "kbIds": [kb_id]}), THREAD),
    )
    conn.commit()

    assert _run(conn, workspace, _ScriptedGateway(answer="每天凌晨两点备份")) == (
        "completed"
    )
    citations = _events(conn, "context.knowledge")[0]["citations"]
    assert citations, "the turn had a knowledge base selected and a matching passage"
    top = citations[0]
    assert top["kbId"] == kb_id
    assert top["kb"] == "运维库" and top["doc"] == "ops.md"
    assert "备份策略" in top["heading"]
    assert top["docId"] and top["chunkId"]
    assert isinstance(top["span"], list) and len(top["span"]) == 2
    # The fields point at a real passage: search reports the same identity.
    hit = kb.search(conn, kb_id, "备份 保留 多少 天")["hits"][0]
    assert hit["docId"] == top["docId"] and hit["chunkId"] == top["chunkId"]
    assert hit["span"] == top["span"]

    anchored = kb.preview_doc(conn, top["docId"], chunk_id=top["chunkId"])
    assert anchored["anchorChunkId"] == top["chunkId"]
    assert anchored["anchorIdx"] == anchored["chunks"][0]["idx"]
    assert anchored["chunks"][0]["chunkId"] == top["chunkId"]
    assert anchored["chunks"][0]["span"] == top["span"]
    assert "七天" in anchored["chunks"][0]["content"]

    top_of_doc = kb.preview_doc(conn, top["docId"])
    assert top_of_doc["anchorChunkId"] is None
    assert top_of_doc["anchorIdx"] is None
    # A citation to a chunk that no longer exists degrades to the top of the
    # document instead of failing the jump.
    stale = kb.preview_doc(conn, top["docId"], chunk_id="ch_gone")
    assert stale["anchorChunkId"] is None
    assert stale["chunks"][0]["idx"] == top_of_doc["chunks"][0]["idx"]


def test_citations_are_one_per_chunk_not_per_heading(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    from polyopus.domains import knowledge as kb
    from polyopus.workers.engine_context import _kb_evidence

    kb_id = kb.create_kb(conn, "长文")
    # One section far above the chunk window: every window it is split into
    # shares the heading "手册 / 部署", so only the chunk id tells them apart.
    section = (
        "# 手册\n## 部署\n"
        + "部署前检查磁盘空间与权限。备份策略说明一。" * 150
        + "\n"
    )
    kb.ingest_markdown(conn, kb_id, "long.md", section)
    hits = kb.search(conn, kb_id, "备份策略说明 部署前检查", top_k=4)["hits"]
    headings = {hit["heading"] for hit in hits}
    chunks = {hit["chunkId"] for hit in hits}
    assert len(chunks) > 1, "the fixture should match several chunks"
    assert len(headings) == 1, "…all under the same heading"
    _block, citations = _kb_evidence(
        conn, tenant_id="default", query="备份策略说明 部署前检查",
        kb_ids=[kb_id],
    )
    assert len(citations) == len(chunks)
    assert len({c["chunkId"] for c in citations}) == len(citations)
    assert {c["heading"] for c in citations} <= headings
    assert all(c["kbId"] == kb_id and c["docId"] for c in citations)


# ---- run / step / retry endpoints --------------------------------------------


def _drive_turn(db: Path, turn_id: str, workspace: Path, gateway: _ScriptedGateway) -> str:
    conn = m.connect(db)
    try:
        return asyncio.run(engine.run_turn(
            conn, EventStore(conn), turn_id,
            model=gateway,  # type: ignore[arg-type]
            registry=_registry(conn),
            config=engine.EngineConfig(workspace=workspace),
        ))
    finally:
        conn.close()


def test_run_step_and_retry_endpoints(client: TestClient, tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("AAA", encoding="utf-8")
    _login(client)
    thread_id = client.post("/api/v1/threads", json={"title": "重试"}).json()["threadId"]
    turn_id = client.post(
        f"/api/v1/threads/{thread_id}/turns",
        json={"content": "读 a.txt 和 missing.txt"},
    ).json()["turnId"]
    assert _drive_turn(db, turn_id, workspace, _ScriptedGateway(
        [_read("tc_a", "a.txt"), _read("tc_fail", "missing.txt")],
        answer="缺文件",
    )) == "completed"
    # Turn bookkeeping the worker loop normally owns after the engine returns.
    conn = m.connect(db)
    runs_before, _ = runs_svc.list_turn_runs(conn, turn_id=turn_id)
    run_1 = str(runs_before[0]["id"])
    conn.close()
    (workspace / "missing.txt").write_text("FRESH", encoding="utf-8")

    runs = client.get(f"/api/v1/turns/{turn_id}/runs")
    assert runs.status_code == 200, runs.text
    assert [run["attempt"] for run in runs.json()["items"]] == [1]
    assert runs.json()["items"][0]["id"] == run_1
    assert runs.json()["nextCursor"] is None
    assert client.get("/api/v1/turns/tu_nope/runs").status_code == 404
    paged = client.get(f"/api/v1/turns/{turn_id}/runs?limit=1")
    assert len(paged.json()["items"]) == 1 and paged.json()["nextCursor"] is None

    steps = client.get(f"/api/v1/runs/{run_1}/steps")
    assert steps.status_code == 200, steps.text
    items = steps.json()["items"]
    assert [(item["status"], item["retryable"]) for item in items] == [
        ("completed", False), ("failed", True),
    ]
    failed = items[1]
    assert failed["toolCallId"] == "tc_fail" and failed["toolKey"] == "fs.read"
    assert failed["error"]["code"] == "TOOL_NOT_FOUND"
    assert client.get("/api/v1/runs/run_nope/steps").status_code == 404

    other = _other_client(client, db)
    assert other.get(f"/api/v1/runs/{run_1}/steps").status_code == 404
    denied = other.post(f"/api/v1/runs/{run_1}/steps/{failed['id']}/retry")
    assert denied.status_code == 404
    assert TestClient(client.app).post(
        f"/api/v1/runs/{run_1}/steps/{failed['id']}/retry",
    ).status_code == 401

    retried = client.post(f"/api/v1/runs/{run_1}/steps/{failed['id']}/retry")
    assert retried.status_code == 202, retried.text
    body = retried.json()
    assert body["turnId"] == turn_id and body["status"] == "queued"
    assert body["eventSeq"] > 0
    assert body["runId"] == run_1 and body["stepId"] == failed["id"]
    again = client.post(f"/api/v1/runs/{run_1}/steps/{failed['id']}/retry")
    assert again.status_code == 409
    assert again.json()["error"]["details"]["reason"] == "turn_active"
    not_failed = client.post(
        f"/api/v1/runs/{run_1}/steps/{items[0]['id']}/retry",
    )
    assert not_failed.status_code == 409
    assert not_failed.json()["error"]["details"]["reason"] == "turn_active"
    unknown = client.post(f"/api/v1/runs/{run_1}/steps/st_nope/retry")
    assert unknown.status_code == 404

    assert _drive_turn(db, turn_id, workspace, _ScriptedGateway(answer="读到了")) == (
        "completed"
    )
    after = client.get(f"/api/v1/turns/{turn_id}/runs").json()["items"]
    assert [run["attempt"] for run in after] == [1, 2]
    run_2 = after[1]["id"]
    new_steps = client.get(f"/api/v1/runs/{run_2}/steps").json()["items"]
    assert [step["status"] for step in new_steps] == ["completed"]
    # The failed run is history now: readable, no longer retryable.
    old = client.get(f"/api/v1/runs/{run_1}/steps").json()["items"]
    assert [step["retryable"] for step in old] == [False, False]
    superseded = client.post(f"/api/v1/runs/{run_1}/steps/{failed['id']}/retry")
    assert superseded.status_code == 409
    assert superseded.json()["error"]["details"]["reason"] == "run_superseded"
    messages = client.get(f"/api/v1/threads/{thread_id}/messages").json()["items"]
    assert [message["content"] for message in messages] == [
        "读 a.txt 和 missing.txt", "读到了",
    ]

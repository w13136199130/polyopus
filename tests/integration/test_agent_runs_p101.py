"""P1-01: unified AgentRun / Plan / PlanTask read-only projection."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "p101-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "p101.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="p101-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert _login(client, "admin", PASSWORD).status_code == 200
        created = client.post("/api/v1/users", json={
            "username": "bob", "password": "bob-password",
            "roles": ["member"],
        })
        assert created.status_code == 201, created.text
        yield db, client


def _login(client: TestClient, username: str, password: str):
    client.post("/api/v1/auth/logout")
    return client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def _thread(client: TestClient, title: str = "P1-01") -> str:
    response = client.post("/api/v1/threads", json={"title": title})
    assert response.status_code == 201, response.text
    return str(response.json()["threadId"])


def _admin_id(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()
    assert row is not None
    return str(row[0])


def _next_turn_seq(conn: sqlite3.Connection, thread_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM turns WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _seed_main(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    tenant_id: str = "default",
    run_status: str = "completed",
    turn_status: str = "completed",
    started_at: int | None = None,
) -> tuple[str, str]:
    now = started_at or int(time.time())
    turn_id = "turn_p101_" + secrets.token_hex(4)
    run_id = "run_p101_" + secrets.token_hex(4)
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode,"
        " model, seq, started_at, finished_at, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'act', 'model-p101', ?, ?, ?, ?, ?)",
        (
            tenant_id, turn_id, thread_id, turn_status,
            _next_turn_seq(conn, thread_id), now, now, now, now,
        ),
    )
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " started_at, finished_at) VALUES (?, ?, ?, 1, ?, ?, ?)",
        (tenant_id, run_id, turn_id, run_status, now, now),
    )
    conn.commit()
    return turn_id, run_id


def _seed_usage(
    conn: sqlite3.Connection,
    *,
    turn_id: str,
    run_id: str,
    model: str = "model-p101",
    input_tokens: int = 10,
    output_tokens: int = 5,
    cost_micros: int = 100,
    delegation_id: str | None = None,
    tenant_id: str = "default",
) -> None:
    conn.execute(
        "INSERT INTO usage_ledger (tenant_id, entry_id, turn_id, model,"
        " source, input_tokens, output_tokens, cache_read, cache_write,"
        " reasoning, cost_micros, created_at, run_id, delegation_id)"
        " VALUES (?, ?, ?, ?, 'chat', ?, ?, 0, 0, 0, ?, ?, ?, ?)",
        (
            tenant_id, "us_" + secrets.token_hex(6), turn_id, model,
            input_tokens, output_tokens, cost_micros, int(time.time()),
            run_id, delegation_id,
        ),
    )
    conn.commit()


def _seed_artifact(
    conn: sqlite3.Connection, *, thread_id: str, turn_id: str, run_id: str,
) -> None:
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
        " run_id, kind, ref, mime, size, created_at)"
        " VALUES (?, 'default', ?, ?, ?, 'file', 'ws:/out.txt',"
        " 'text/plain', 12, ?)",
        (
            "ar_p101_" + secrets.token_hex(4), thread_id, turn_id, run_id,
            int(time.time()),
        ),
    )
    conn.commit()


def _seed_subagent(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    parent_run_id: str,
    parent_turn_id: str,
    parent_call_id: str,
    tenant_id: str = "default",
) -> str:
    delegation_id = "sg_p101_" + secrets.token_hex(4)
    now = int(time.time())
    conn.execute(
        "INSERT INTO subagent_runs (delegation_id, tenant_id, thread_id,"
        " parent_turn_id, parent_run_id, parent_call_id, parent_args_json,"
        " agent_id, agent_name, child_model, task, parent_user, messages_json,"
        " pending_json, usage_json, tools_json, rounds, approval_id, status,"
        " created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, '{}', 'agent-child', '子代理',"
        " 'model-child', '调查', 'u', ?, NULL, ?, '[\"fs.read\"]', 2, NULL,"
        " 'completed', ?, ?)",
        (
            delegation_id, tenant_id, thread_id, parent_turn_id,
            parent_run_id, parent_call_id,
            json.dumps(
                [{"role": "assistant", "content": "子代理结论"}],
                ensure_ascii=False,
            ),
            json.dumps({"input_tokens": 1, "output_tokens": 1}),
            now, now,
        ),
    )
    conn.commit()
    return delegation_id


def _create_team(client: TestClient, name: str) -> tuple[str, str, str]:
    agents: list[str] = []
    for suffix in ("lead", "member"):
        response = client.post("/api/v1/agents", json={
            "name": f"{name}-{suffix}",
        })
        assert response.status_code == 201, response.text
        agents.append(str(response.json()["agentId"]))
    created = client.post("/api/v1/teams", json={
        "name": name, "leadId": agents[0], "memberIds": [agents[1]],
    })
    assert created.status_code == 201, created.text
    return str(created.json()["teamId"]), agents[0], agents[1]


def _start_team_run(
    client: TestClient, *, team_id: str, member_id: str,
) -> dict[str, object]:
    response = client.post(f"/api/v1/teams/{team_id}/runs", json={
        "task": "发布检查",
        "mode": "supervisor",
        "plan": [{
            "id": "t1", "memberAgentId": member_id,
            "task": "检查发布说明", "dependsOn": [], "priority": 2,
        }],
        "budget": {"maxTasks": 4},
    })
    assert response.status_code == 201, response.text
    return response.json()


def _run_by_id(body: dict[str, object], run_id: str) -> dict[str, object]:
    items = body["items"]
    assert isinstance(items, list)
    found = [item for item in items if item["runId"] == run_id]
    assert len(found) == 1, items
    return found[0]


def test_unified_projection_maps_main_subagent_team_and_member(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    conn = m.connect(db)
    try:
        owner = _admin_id(conn)
        thread_id = _thread(client, "主线程")
        turn_id, run_id = _seed_main(conn, thread_id=thread_id)
        _seed_usage(conn, turn_id=turn_id, run_id=run_id)
        _seed_artifact(
            conn, thread_id=thread_id, turn_id=turn_id, run_id=run_id,
        )
        subagent_run = _seed_subagent(
            conn, thread_id=thread_id, parent_run_id=run_id,
            parent_turn_id=turn_id, parent_call_id="tc_p101_parent",
        )
        _seed_usage(
            conn, turn_id=turn_id, run_id=run_id, input_tokens=3,
            output_tokens=4, delegation_id=subagent_run,
        )

        main_body = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
        ).json()
        assert main_body["nextCursor"] is None
        main = _run_by_id(main_body, run_id)
        assert main["kind"] == "main"
        assert main["source"] == "chat"
        assert main["state"] == "completed"
        assert main["turnId"] == turn_id
        assert main["usage"]["inputTokens"] == 10
        assert main["usage"]["outputTokens"] == 5
        assert main["usage"]["costMicros"] == 100
        assert main["usage"]["models"] == ["model-p101"]
        assert len(main["artifacts"]) == 1
        assert main["artifacts"][0]["ref"] == "ws:/out.txt"

        subagent = _run_by_id(main_body, subagent_run)
        assert subagent["kind"] == "subagent"
        assert subagent["source"] == "subagent"
        assert subagent["parentRunId"] == run_id
        assert subagent["taskId"] == "tc_p101_parent"
        assert subagent["state"] == "completed"
        assert subagent["result"]["summary"] == "子代理结论"
        assert subagent["usage"]["inputTokens"] == 3
        assert subagent["usage"]["outputTokens"] == 4
        assert subagent["error"] is None

        # A failed parent run carries the structured tool error.
        failed_turn, failed_run = _seed_main(
            conn, thread_id=thread_id, run_status="failed",
            turn_status="failed",
        )
        conn.execute(
            "INSERT INTO steps (tenant_id, step_id, run_id, idx, kind, status,"
            " input_json, output_json, started_at, finished_at)"
            " VALUES ('default', ?, ?, 1, 'tool', 'failed', '{}', ?, ?, ?)",
            (
                "st_" + failed_run + "_tool1", failed_run,
                json.dumps({"error": "BOOM", "message": "工具炸了"}),
                int(time.time()), int(time.time()),
            ),
        )
        conn.commit()
        failed = _run_by_id(
            client.get(
                f"/api/v1/threads/{thread_id}/agent-runs",
            ).json(),
            failed_run,
        )
        assert failed["state"] == "failed"
        assert failed["error"] == {"code": "BOOM", "message": "工具炸了"}

        # Read-only lookup by run id.
        detail = client.get(f"/api/v1/agent-runs/{run_id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["runId"] == run_id

        team_id, _lead, member = _create_team(client, "P101 团队")
        started = _start_team_run(
            client, team_id=team_id, member_id=member,
        )
        team_run = str(started["runId"])
        room = str(started["roomThreadId"])
        delegation = started["delegations"][0]
        delegation_id = str(delegation["delegationId"])
        child_thread = _thread(client, "成员线程")
        child_turn = "turn_p101_member_" + secrets.token_hex(3)
        now = int(time.time())
        row = conn.execute(
            "SELECT payload_json FROM delegations WHERE delegation_id = ?",
            (delegation_id,),
        ).fetchone()
        assert row is not None
        payload = json.loads(str(row[0]))
        payload["child_thread_id"] = child_thread
        payload["child_turn_id"] = child_turn
        payload["result"] = {
            "status": "completed",
            "summary": "成员完成了检查",
            "artifacts": [{
                "artifactId": "ar_team_p101", "kind": "report",
                "ref": "reports/t1", "mime": "application/json",
                "size": 20,
            }],
            "usage": {"input_tokens": 11, "output_tokens": 13},
        }
        conn.execute(
            "UPDATE delegations SET state = 'ended', ended_at = ?,"
            " child_thread_id = ?, payload_json = ? WHERE delegation_id = ?",
            (
                now, child_thread, json.dumps(payload, ensure_ascii=False),
                delegation_id,
            ),
        )
        _seed_usage(
            conn, turn_id=child_turn, run_id="run_p101_member",
            input_tokens=11, output_tokens=13, cost_micros=42,
        )
        conn.execute(
            "UPDATE team_runs SET state = 'completed', ended_at = ?,"
            " usage_json = ? WHERE run_id = ?",
            (now, json.dumps({"inputTokens": 2, "outputTokens": 3}), team_run),
        )
        conn.commit()

        team_detail = client.get(f"/api/v1/team-runs/{team_run}")
        assert team_detail.status_code == 200, team_detail.text
        team = team_detail.json()
        assert team["kind"] == "team"
        assert team["planId"] == team_run
        assert team["state"] == "completed"
        assert team["plan"]["planId"] == team_run
        assert team["plan"]["revision"] == 1
        assert team["plan"]["status"] == "completed"
        task = team["plan"]["tasks"][0]
        assert task["taskId"] == "t1"
        assert task["runId"] == delegation_id
        assert task["status"] == "completed"
        assert task["assignee"] == member
        assert task["deps"] == []
        assert task["result"]["summary"] == "成员完成了检查"
        assert task["artifacts"][0]["artifactId"] == "ar_team_p101"
        assert task["usage"]["inputTokens"] == 11
        assert task["usage"]["outputTokens"] == 13
        assert team["usage"]["inputTokens"] == 13
        assert team["usage"]["outputTokens"] == 16
        assert len(team["children"]) == 1
        member_run = team["children"][0]
        assert member_run["kind"] == "team_member"
        assert member_run["runId"] == delegation_id
        assert member_run["parentRunId"] == team_run
        assert member_run["planId"] == team_run
        assert member_run["taskId"] == "t1"
        assert member_run["threadId"] == child_thread
        assert member_run["state"] == "completed"
        assert member_run["result"]["summary"] == "成员完成了检查"
        assert member_run["usage"]["costMicros"] == 42

        # Team runs are queryable by team, by room thread and by run id.
        team_runs = client.get(f"/api/v1/teams/{team_id}/runs")
        assert team_runs.status_code == 200, team_runs.text
        assert _run_by_id(team_runs.json(), team_run)["plan"]["tasks"][0][
            "taskId"
        ] == "t1"
        room_runs = client.get(
            f"/api/v1/threads/{room}/agent-runs",
        ).json()
        kinds = {item["kind"] for item in room_runs["items"]}
        assert {"team", "team_member"} <= kinds
        assert _run_by_id(room_runs, team_run)["state"] == "completed"
        child_runs = client.get(
            f"/api/v1/threads/{child_thread}/agent-runs",
        ).json()
        assert _run_by_id(child_runs, delegation_id)["kind"] == "team_member"
        by_run = client.get(f"/api/v1/agent-runs/{delegation_id}")
        assert by_run.status_code == 200, by_run.text
        assert by_run.json()["runId"] == delegation_id
        assert owner  # admin owns the seeded thread/team
    finally:
        conn.close()


def test_unified_projection_filters_cursor_and_tenant_isolation(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    conn = m.connect(db)
    try:
        thread_id = _thread(client, "分页线程")
        expected: list[str] = []
        for index in range(3):
            turn_id, run_id = _seed_main(
                conn, thread_id=thread_id, started_at=1_700_000_000 + index,
            )
            expected.append(run_id)
        first_turn, first_run = _seed_main(
            conn, thread_id=thread_id, started_at=1_700_000_100,
        )
        sub_id = _seed_subagent(
            conn, thread_id=thread_id, parent_run_id=first_run,
            parent_turn_id=first_turn, parent_call_id="tc_page",
        )
        _seed_subagent(
            conn, thread_id=thread_id, tenant_id="other",
            parent_run_id=first_run, parent_turn_id=first_turn,
            parent_call_id="tc_other_tenant",
        )
        _seed_usage(
            conn, tenant_id="other", turn_id=first_turn, run_id=first_run,
        )

        # Walk the full list one item at a time; no duplicates, stable order.
        seen: list[str] = []
        cursor = None
        while True:
            params = {"limit": 1}
            if cursor:
                params["cursor"] = cursor
            page = client.get(
                f"/api/v1/threads/{thread_id}/agent-runs", params=params,
            )
            assert page.status_code == 200, page.text
            body = page.json()
            seen.extend(item["runId"] for item in body["items"])
            cursor = body["nextCursor"]
            if cursor is None:
                break
        assert len(seen) == len(set(seen))
        assert set(seen) == set(expected) | {first_run, sub_id}
        assert seen[0] in {first_run, sub_id}

        mains = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"kind": "main", "limit": 200},
        ).json()
        assert {item["runId"] for item in mains["items"]} == set(expected) | {
            first_run,
        }
        assert all(item["usage"]["costMicros"] == 0 for item in mains["items"])

        by_turn = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"turnId": first_turn},
        ).json()
        assert {item["runId"] for item in by_turn["items"]} == {
            first_run, sub_id,
        }
        by_run = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"runId": first_run},
        ).json()
        assert [item["runId"] for item in by_run["items"]] == [first_run]

        # Bad cursor is bounded; the transport caps limit at 200.
        too_deep = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"cursor": "10001"},
        )
        assert too_deep.status_code == 400
        too_large = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"limit": 201},
        )
        assert too_large.status_code == 422
        other = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"kind": "subagent"},
        ).json()
        assert [item["runId"] for item in other["items"]] == [sub_id]
    finally:
        conn.close()


def test_activity_filter_excludes_plain_chat_turns(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    conn = m.connect(db)
    try:
        thread_id = _thread(client, "活动面板筛选")
        _chat_turn, chat_run = _seed_main(
            conn, thread_id=thread_id, started_at=1_700_000_010,
        )
        plan_turn, plan_run = _seed_main(
            conn, thread_id=thread_id, started_at=1_700_000_020,
        )
        conn.execute(
            "UPDATE turns SET plan_id = 'pl_activity_test',"
            " plan_task_id = 't1' WHERE turn_id = ?",
            (plan_turn,),
        )
        conn.commit()

        everything = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"limit": 200},
        ).json()
        assert {item["runId"] for item in everything["items"]} == {
            chat_run, plan_run,
        }
        activity = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={"limit": 200, "excludeChat": "true"},
        ).json()
        assert [item["runId"] for item in activity["items"]] == [plan_run]
        # Explicit kind filtering still composes with the activity filter.
        main_only = client.get(
            f"/api/v1/threads/{thread_id}/agent-runs",
            params={
                "limit": 200, "kind": "main", "excludeChat": "true",
            },
        ).json()
        assert [item["runId"] for item in main_only["items"]] == [plan_run]
    finally:
        conn.close()


def test_unified_projection_requires_thread_or_team_access(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    conn = m.connect(db)
    try:
        thread_id = _thread(client, "私有线程")
        turn_id, run_id = _seed_main(conn, thread_id=thread_id)
        sub_id = _seed_subagent(
            conn, thread_id=thread_id, parent_run_id=run_id,
            parent_turn_id=turn_id, parent_call_id="tc_private",
        )
        team_id, _lead, member = _create_team(client, "P101 私有团队")
        started = _start_team_run(client, team_id=team_id, member_id=member)
        team_run = str(started["runId"])
        room = str(started["roomThreadId"])

        # Unknown ids are hidden, and a member cannot read admin resources.
        assert _login(client, "bob", "bob-password").status_code == 200
        for path in (
            f"/api/v1/threads/{thread_id}/agent-runs",
            f"/api/v1/agent-runs/{run_id}",
            f"/api/v1/agent-runs/{sub_id}",
            f"/api/v1/teams/{team_id}/runs",
            f"/api/v1/team-runs/{team_run}",
            f"/api/v1/agent-runs/{team_run}",
            f"/api/v1/threads/{room}/agent-runs",
        ):
            response = client.get(path)
            assert response.status_code == 404, (path, response.text)
        assert client.get("/api/v1/agent-runs/run_missing").status_code == 404
        assert client.get("/api/v1/team-runs/rn_missing").status_code == 404
        assert _login(client, "admin", PASSWORD).status_code == 200
    finally:
        conn.close()

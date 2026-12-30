"""LV2-04: steer queue, attachments CAS, unread reset and debug listings."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.conversations import attachments, service, steer
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin, hash_password
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class Recorder:
    def __init__(self, *, enqueue_on_first: str | None = None, db: Path | None = None,
                 turn_id: str | None = None) -> None:
        self.requests: list[gt.ModelRequest] = []
        self.enqueue_on_first = enqueue_on_first
        self.db = db
        self.turn_id = turn_id

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if (
            len(self.requests) == 1
            and self.enqueue_on_first
            and self.db is not None
            and self.turn_id
        ):
            conn = m.connect(self.db)
            try:
                steer.enqueue(
                    conn, EventStore(conn), tenant_id="default",
                    turn_id=self.turn_id, kind="text",
                    content=self.enqueue_on_first,
                    client_pending_id="cp-1",
                )
            finally:
                conn.close()
        yield gt.TextDelta(text="好的")
        yield gt.UsageDelta(input_tokens=1, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient, Path]]:
    db = tmp_path / "interaction.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.execute(
        "INSERT INTO users (tenant_id, user_id, username, password_hash, status,"
        " is_owner, created_at, updated_at)"
        " VALUES ('default','us_other','other',?,'active',0,1,1)",
        (hash_password("other-p"),),
    )
    conn.commit()
    conn.close()
    data_dir = tmp_path / "data"
    settings = Settings(
        db_path=db, secret_key="s", data_dir=data_dir,
        workspace_dir=tmp_path / "ws",
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "p"})
        yield db, client, data_dir


def _thread(client: TestClient) -> str:
    return client.post("/api/v1/threads", json={"title": "t"}).json()["threadId"]


def _turn(client: TestClient, thread_id: str, content: str = "问题") -> str:
    response = client.post(
        f"/api/v1/threads/{thread_id}/turns", json={"content": content},
    )
    assert response.status_code == 202, response.text
    return response.json()["turnId"]


def _db_rows(db: Path, sql: str, *params: object) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _set_turn_status(db: Path, turn_id: str, status: str) -> None:
    conn = m.connect(db)
    conn.execute("UPDATE turns SET status = ? WHERE turn_id = ?", (status, turn_id))
    conn.commit()
    conn.close()


def test_steer_lifecycle_events_limits_and_acl(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, _ = env
    thread_id = _thread(client)
    turn_id = _turn(client, thread_id)

    rejected = client.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "text", "content": "插话"},
    )
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "STEER_REJECTED"

    _set_turn_status(db, turn_id, "waiting_approval")
    waiting = client.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "text", "content": "插话"},
    )
    assert waiting.status_code == 409
    assert waiting.json()["error"]["details"]["reason"] == "awaiting_approval"

    _set_turn_status(db, turn_id, "running")
    created = client.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "text", "content": "换一个方案", "clientPendingId": "cp-1"},
    )
    assert created.status_code == 200, created.text
    ack = created.json()
    assert ack["id"].startswith("st_")
    assert ack["status"] == "queued"
    assert ack["clientPendingId"] == "cp-1"

    events = _db_rows(
        db, "SELECT type, payload_json FROM events WHERE thread_id = ?"
        " AND type = 'steer.queued' ORDER BY seq DESC LIMIT 1", thread_id,
    )
    assert events and json.loads(events[0]["payload_json"])["steer_id"] == ack["id"]
    assert json.loads(events[0]["payload_json"])["clientPendingId"] == "cp-1"

    listed = client.get(f"/api/v1/turns/{turn_id}/steer?status=queued")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [ack["id"]]

    # Validation: blank text / unsupported kind.
    blank = client.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "text", "content": "   "},
    )
    assert blank.status_code == 400
    bad_kind = client.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "video", "content": "x"},
    )
    assert bad_kind.status_code == 400

    # Depth limit (10 queued per turn).
    for index in range(9):
        response = client.post(
            f"/api/v1/turns/{turn_id}/steer",
            json={"kind": "text", "content": f"排队 {index}"},
        )
        assert response.status_code == 200, response.text
    full = client.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "text", "content": "第十一条"},
    )
    assert full.status_code == 409
    assert full.json()["error"]["details"]["reason"] == "queue_full"

    removed = client.delete(f"/api/v1/turns/{turn_id}/steer/{ack['id']}")
    assert removed.status_code == 200
    assert removed.json()["status"] == "removed"
    removed_event = _db_rows(
        db, "SELECT payload_json FROM events WHERE thread_id = ?"
        " AND type = 'steer.removed' ORDER BY seq DESC LIMIT 1", thread_id,
    )
    assert removed_event
    assert json.loads(removed_event[0]["payload_json"])["steer_id"] == ack["id"]
    again = client.delete(f"/api/v1/turns/{turn_id}/steer/{ack['id']}")
    assert again.status_code == 404
    assert again.json()["error"]["code"] == "STEER_NOT_FOUND"

    # Cross-user isolation: other user sees neither turn nor steers.
    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": "other-p"})
    hidden_list = other.get(f"/api/v1/turns/{turn_id}/steer")
    assert hidden_list.status_code == 404
    hidden_post = other.post(
        f"/api/v1/turns/{turn_id}/steer",
        json={"kind": "text", "content": "越权"},
    )
    assert hidden_post.status_code == 404
    hidden_delete = other.delete(f"/api/v1/turns/{turn_id}/steer/{ack['id']}")
    assert hidden_delete.status_code == 404


def test_engine_drains_steer_at_safe_boundary_and_marks_unread(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, _client, _ = env
    conn = m.connect(db)
    try:
        thread = service.create_thread(
            conn, tenant_id="default", owner_id="admin", title="插话测试",
        )
        store = EventStore(conn)
        turn_id, _ = service.post_turn(
            conn, store, tenant_id="default", owner_id="admin",
            thread_id=thread.thread_id, content="先开始",
        )
        gateway = Recorder(
            enqueue_on_first="中途补充一个要求", db=db, turn_id=turn_id,
        )
        result = asyncio.run(engine.run_turn(
            conn, store, turn_id, owner="test", model=gateway,  # type: ignore[arg-type]
        ))
        assert result == "completed"
        assert len(gateway.requests) == 2
        second_contents = [m.content for m in gateway.requests[1].messages]
        assert "中途补充一个要求" in second_contents
        row = conn.execute(
            "SELECT status, drained_at FROM steer_queue WHERE turn_id = ?",
            (turn_id,),
        ).fetchone()
        assert row is not None and row["status"] == "drained"
        assert row["drained_at"] is not None
        types = [
            r[0] for r in conn.execute(
                "SELECT type FROM events WHERE thread_id = ? ORDER BY seq",
                (thread.thread_id,),
            ).fetchall()
        ]
        assert "steer.queue" not in types  # exact event name check below
        assert "steer.drained" in types
        steer_messages = conn.execute(
            "SELECT content, content_json FROM messages"
            " WHERE thread_id = ? AND role = 'user' ORDER BY seq",
            (thread.thread_id,),
        ).fetchall()
        assert any(item["content"] == "中途补充一个要求" for item in steer_messages)
        blocks = json.loads(str(steer_messages[-1]["content_json"]))
        assert any(block["type"] == "steer" for block in blocks)
        unread = conn.execute(
            "SELECT unread_count FROM threads WHERE thread_id = ?",
            (thread.thread_id,),
        ).fetchone()[0]
        assert unread == 1
    finally:
        conn.close()


def test_attachment_upload_cas_dedupe_acl_and_message_binding(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, data_dir = env
    thread_id = _thread(client)

    payload = b"hello attachment"
    encoded = base64.b64encode(payload).decode()
    uploaded = client.post(
        "/api/v1/attachments",
        json={
            "name": "notes.txt", "mime": "text/plain",
            "size": len(payload), "contentBase64": encoded,
            "threadId": thread_id,
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    first = uploaded.json()
    assert first["id"].startswith("af_")
    assert first["sha256"] == hashlib.sha256(payload).hexdigest()
    assert first["url"] == f"/api/v1/attachments/{first['id']}"
    assert first["artifactId"].startswith("ar_")
    cas_file = data_dir / "attachments" / "sha256" / first["sha256"][:2] / first["sha256"][2:4] / first["sha256"]
    assert cas_file.read_bytes() == payload

    # Dedupe: same bytes -> same CAS blob, distinct attachment rows.
    second = client.post(
        "/api/v1/attachments",
        files={"file": ("copy.txt", payload, "text/plain")},
    )
    assert second.status_code == 200, second.text
    assert second.json()["sha256"] == first["sha256"]
    assert second.json()["id"] != first["id"]
    stored = _db_rows(
        db, "SELECT storage_key FROM attachments WHERE attachment_id IN (?, ?)",
        first["id"], second.json()["id"],
    )
    assert len({row["storage_key"] for row in stored}) == 1
    artifacts = _db_rows(
        db, "SELECT * FROM artifacts WHERE ref = ?",
        f"attachment://{first['id']}",
    )
    assert len(artifacts) == 1
    assert artifacts[0]["sha256"] == first["sha256"]
    assert artifacts[0]["size"] == len(payload)
    assert artifacts[0]["thread_id"] == thread_id

    # Download + metadata endpoint.
    downloaded = client.get(f"/api/v1/attachments/{first['id']}")
    assert downloaded.status_code == 200
    assert downloaded.content == payload
    assert downloaded.headers["content-disposition"].startswith("attachment")
    meta = client.get(f"/api/v1/attachments/{first['id']}?meta=true")
    assert meta.status_code == 200
    assert meta.json()["name"] == "notes.txt"
    assert meta.json()["artifactId"] == first["artifactId"]

    # Type and size negative tests.
    bad_type = client.post(
        "/api/v1/attachments",
        files={"file": ("evil.exe", b"MZ", "application/x-msdownload")},
    )
    assert bad_type.status_code == 415
    assert bad_type.json()["error"]["code"] == "ATTACHMENT_UNSUPPORTED_TYPE"
    bad_b64 = client.post(
        "/api/v1/attachments",
        json={"name": "x.txt", "mime": "text/plain", "contentBase64": "%%%"},
    )
    assert bad_b64.status_code == 400

    # Message binding: blocks reference the attachment; artifact binds turn.
    turn_response = client.post(
        f"/api/v1/threads/{thread_id}/turns",
        json={"content": "看看附件", "attachmentIds": [first["id"]]},
    )
    assert turn_response.status_code == 202, turn_response.text
    turn_id = turn_response.json()["turnId"]
    row = _db_rows(
        db, "SELECT thread_id, message_id FROM attachments WHERE attachment_id = ?",
        first["id"],
    )[0]
    assert row["thread_id"] == thread_id
    assert row["message_id"] == turn_response.json()["messageId"]
    messages = client.get(f"/api/v1/threads/{thread_id}/messages").json()["items"]
    blocks = messages[0]["blocks"]
    assert any(
        block["type"] == "file"
        and block["attachmentId"] == first["id"]
        and block["name"] == "notes.txt"
        and block["mime"] == "text/plain"
        and block["size"] == len(payload)
        for block in blocks
    )
    artifact = _db_rows(
        db, "SELECT thread_id, turn_id FROM artifacts WHERE ref = ?",
        f"attachment://{first['id']}",
    )[0]
    assert artifact["thread_id"] == thread_id and artifact["turn_id"] == turn_id

    # Attachments-only message is allowed; more than 5 is rejected.
    bare = client.post(
        f"/api/v1/threads/{thread_id}/turns",
        json={"content": "", "attachmentIds": [second.json()["id"]]},
    )
    assert bare.status_code == 202, bare.text
    too_many = client.post(
        f"/api/v1/threads/{thread_id}/turns",
        json={"content": "x", "attachmentIds": ["a", "b", "c", "d", "e", "f"]},
    )
    assert too_many.status_code == 400
    unknown = client.post(
        f"/api/v1/threads/{thread_id}/turns",
        json={"content": "x", "attachmentIds": ["af_missing"]},
    )
    assert unknown.status_code == 404

    # Cross-user ACL: hidden thread's attachment is not downloadable.
    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": "other-p"})
    assert other.get(f"/api/v1/attachments/{first['id']}").status_code == 404
    assert other.get(f"/api/v1/attachments/{second.json()['id']}").status_code == 404


def test_attachment_too_large(tmp_path: Path) -> None:
    db = tmp_path / "small.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", max_upload_mb=1,
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "p"})
        too_big = b"x" * (1024 * 1024 + 1)
        response = client.post(
            "/api/v1/attachments",
            files={"file": ("big.txt", too_big, "text/plain")},
        )
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "ATTACHMENT_TOO_LARGE"


def test_large_attachment_streams_to_cas(tmp_path: Path) -> None:
    db = tmp_path / "large-upload.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", max_upload_mb=20,
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False,
    )
    payload = b"large-upload-" * (11 * 1024 * 1024 // len(b"large-upload-")) + b"tail"
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "p"})
        response = client.post(
            "/api/v1/attachments",
            files={"file": ("large.txt", payload, "text/plain")},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["size"] == len(payload)
        download = client.get(body["url"])
        assert download.status_code == 200
        assert download.content == payload


def test_thread_read_reset_is_idempotent_and_scoped(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, _ = env
    thread_id = _thread(client)
    conn = m.connect(db)
    conn.execute(
        "UPDATE threads SET unread_count = 3 WHERE thread_id = ?", (thread_id,),
    )
    conn.commit()
    conn.close()
    listed = client.get("/api/v1/threads").json()["items"]
    assert listed[0]["unreadCount"] == 3
    first = client.post(f"/api/v1/threads/{thread_id}/read")
    assert first.status_code == 200, first.text
    assert first.json()["unreadCount"] == 0
    second = client.post(f"/api/v1/threads/{thread_id}/read")
    assert second.status_code == 200
    assert second.json()["unreadCount"] == 0
    assert _db_rows(
        db, "SELECT unread_count FROM threads WHERE thread_id = ?", thread_id,
    )[0][0] == 0

    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": "other-p"})
    assert other.post(f"/api/v1/threads/{thread_id}/read").status_code == 404


def test_trigger_and_channel_message_debug_lists_with_filters_and_acl(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, _ = env
    source = client.post(
        "/api/v1/sources",
        json={
            "name": "dbg", "allowActors": ["alice"],
            "explicitPatterns": ["/polyopus"], "generateSecret": False,
        },
    )
    assert source.status_code == 201, source.text
    source_id = source.json()["sourceId"]
    received = client.post(
        f"/api/v1/webhooks/{source_id}",
        json={
            "external_id": "dbg-1", "thread_key": "tk-1",
            "actor": {"id": "alice"}, "text": "/polyopus 你好",
        },
    )
    assert received.status_code == 202, received.text
    trigger_id = received.json()["triggerId"]

    filtered_source = client.post(
        "/api/v1/sources",
        json={
            "name": "dbg-filter", "allowActors": ["alice"],
            "explicitPatterns": ["/polyopus"], "generateSecret": False,
        },
    ).json()["sourceId"]
    filtered_trigger = client.post(
        f"/api/v1/webhooks/{filtered_source}",
        json={
            "external_id": "dbg-2", "thread_key": "tk-2",
            "actor": {"id": "alice"}, "text": "普通消息",
        },
    ).json()["triggerId"]

    listed = client.get("/api/v1/triggers")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert any(item["id"] == trigger_id and item["sourceId"] == source_id for item in items)
    assert all("payload" not in item or isinstance(item["payload"], dict) for item in items)
    by_source = client.get(f"/api/v1/triggers?sourceId={source_id}").json()["items"]
    assert [item["id"] for item in by_source] == [trigger_id]
    filtered = client.get("/api/v1/triggers?status=filtered").json()["items"]
    assert any(item["id"] == filtered_trigger for item in filtered)
    received_only = client.get("/api/v1/triggers?status=received").json()["items"]
    assert any(item["id"] == trigger_id for item in received_only)
    assert all(item["status"] == "received" for item in received_only)
    page = client.get("/api/v1/triggers?limit=1").json()
    assert len(page["items"]) == 1 and page["nextCursor"]
    next_page = client.get(
        f"/api/v1/triggers?limit=1&cursor={page['nextCursor']}",
    ).json()
    assert next_page["items"][0]["id"] != page["items"][0]["id"]

    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": "other-p"})
    assert other.get("/api/v1/triggers").json()["items"] == []

    # Channel messages: seed one channel owned by admin + two messages.
    now = int(time.time())
    admin_id = client.get("/api/v1/auth/me").json()["user"]["userId"]
    conn = m.connect(db)
    conn.execute(
        "INSERT INTO channels (channel_id, tenant_id, kind, display_name,"
        " config_json, status, created_by, visibility, created_at, updated_at)"
        " VALUES ('ch_dbg','default','feishu','调试渠道','{}','active',"
        " ?,'owner',?,?)",
        (admin_id, now, now),
    )
    for index, (direction, status) in enumerate(
        [("inbound", "received"), ("outbound", "failed")], start=1,
    ):
        conn.execute(
            "INSERT INTO channel_messages (message_id, tenant_id, channel_id,"
            " direction, external_id, thread_id, actor_id, actor_kind,"
            " payload_json, status, error_code, created_at)"
            " VALUES (?, 'default','ch_dbg',?, ?, 'th_dbg', 'act_1', 'user',"
            " ?, ?, ?, ?)",
            (
                f"cm_dbg_{index}", direction, f"ext_{index}",
                json.dumps({"text": f"消息 {index}"}),
                status, "ERR" if status == "failed" else None, now + index,
            ),
        )
    conn.commit()
    conn.close()

    messages = client.get("/api/v1/channel-messages?channelId=ch_dbg")
    assert messages.status_code == 200, messages.text
    rows = messages.json()["items"]
    assert [item["id"] for item in rows] == ["cm_dbg_2", "cm_dbg_1"]
    assert rows[0]["status"] == "failed" and rows[0]["errorCode"] == "ERR"
    assert rows[1]["direction"] == "inbound" and rows[1]["threadId"] == "th_dbg"
    failed = client.get(
        "/api/v1/channel-messages?channelId=ch_dbg&status=failed",
    ).json()["items"]
    assert [item["id"] for item in failed] == ["cm_dbg_2"]
    other_messages = other.get("/api/v1/channel-messages").json()["items"]
    assert other_messages == []
    hidden_channel = other.get("/api/v1/channel-messages?channelId=ch_dbg")
    assert hidden_channel.status_code == 404


def test_attachment_helpers_validate_types() -> None:
    assert attachments.clean_filename("../../etc/passwd") == "passwd"
    with pytest.raises(Exception) as exc:
        attachments.validate_type("script.exe", "application/x-msdownload")
    assert getattr(exc.value, "code", "") == "ATTACHMENT_UNSUPPORTED_TYPE"

"""v1.1 Feishu channel: CRUD, challenge, inbound ticket, probe and send."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.channels import adapters, cards
from polyopus.domains.channels import service as channels
from polyopus.domains.tickets import service as tickets
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "channel-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "channels.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="channel-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client


def _create(
    client: TestClient, *,
    approvers: list[str] | None = None,
    encrypt_key: str | None = None,
) -> dict:
    response = client.post("/api/v1/channels", json={
        "kind": "feishu",
        "displayName": "研发群飞书",
        "appId": "cli_test",
        "appSecret": "secret",
        "verificationToken": "verify-me",
        "approvers": approvers or [],
        "encryptKey": encrypt_key,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _encrypt_event(body: dict, encrypt_key: str) -> dict:
    raw = json.dumps(body, ensure_ascii=False).encode()
    pad = 16 - len(raw) % 16
    padded = raw + bytes([pad]) * pad
    iv = b"\x0e" * 16
    cipher = Cipher(
        algorithms.AES(hashlib.sha256(encrypt_key.encode()).digest()),
        modes.CBC(iv),
    )
    encryptor = cipher.encryptor()
    blob = iv + encryptor.update(padded) + encryptor.finalize()
    return {"encrypt": base64.b64encode(blob).decode()}


def _message_body(token: str = "verify-me", *, message_id: str = "om_1",
                  text: str = "/polyopus 保存结果到 out.txt",
                  chat_type: str = "p2p", mentions: list | None = None,
                  sender: str = "ou_alice") -> dict:
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "token": token},
        "event": {
            "sender": {"sender_id": {"open_id": sender}},
            "message": {
                "message_id": message_id,
                "chat_id": "oc_chat",
                "chat_type": chat_type,
                "message_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "mentions": mentions or [],
            },
        },
    }


def test_channel_adapter_registry_is_honest_and_extensible(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    assert adapters.supported_kinds() == ("feishu",)
    adapter = adapters.get_adapter("feishu")
    caps = adapter.capabilities()
    assert caps["kind"] == "feishu"
    assert caps["displayName"] == "飞书"
    assert caps["sourceKind"] == "channel_feishu"
    assert caps["implemented"] is True
    assert caps["supportsEventVerification"] is True
    assert caps["supportsReplies"] is True
    assert caps["supportsCards"] is True
    assert caps["supportsCardUpdate"] is True
    assert caps["webhookPathTemplate"] == "/api/v1/channels/feishu/{channelId}/events"
    assert caps["eventReplayWindowSeconds"] == channels.EVENT_MAX_AGE_SECONDS

    with pytest.raises(AppError) as unsupported_adapter:
        adapters.get_adapter("dingtalk")
    assert unsupported_adapter.value.code == "VALIDATION_FAILED"
    assert unsupported_adapter.value.details["reason"] == "unsupported channel"
    assert unsupported_adapter.value.details["supported"] == ["feishu"]

    listed = client.get("/api/v1/channels")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["supported"] == ["feishu"]
    assert [item["kind"] for item in body["adapters"]] == ["feishu"]
    assert body["adapters"][0]["supportsCards"] is True

    unsupported = client.post("/api/v1/channels", json={
        "kind": "dingtalk", "displayName": "钉钉", "appId": "a", "appSecret": "b",
    })
    assert unsupported.status_code == 400, unsupported.text
    assert unsupported.json()["error"]["details"]["reason"] == "unsupported channel"
    assert unsupported.json()["error"]["details"]["supported"] == ["feishu"]

    missing_kind = client.post(
        "/api/v1/channels/dingtalk/ch_missing/events", json={},
    )
    assert missing_kind.status_code == 404


def test_channel_create_hides_credentials_and_backs_a_source(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = _create(client)
    assert created["displayName"] == "研发群飞书"
    assert created["status"] == "active"
    assert "appSecret" not in created and "verificationToken" not in created
    assert created["approvers"] == []
    assert created["credentialsSet"] == {
        "appSecret": True, "verificationToken": True, "encryptKey": False,
    }
    assert created["webhookPath"].endswith("/events")

    patched = client.patch(
        f"/api/v1/channels/{created['channelId']}",
        json={"approvers": ["ou_bob", "ou_bob", " ou_carol "]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["approvers"] == ["ou_bob", "ou_carol"]

    listed = client.get("/api/v1/channels").json()
    assert [item["channelId"] for item in listed["items"]] == [created["channelId"]]
    sources = client.get("/api/v1/sources").json()["items"]
    hidden = [src for src in sources if src["kind"] == "channel_feishu"]
    assert hidden and hidden[0]["name"] == "飞书 · 研发群飞书"


def test_url_verification_and_token_check(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = _create(client)
    path = f"/api/v1/channels/feishu/{created['channelId']}/events"

    ok = client.post(path, json={
        "type": "url_verification", "challenge": "abc", "token": "verify-me",
    })
    assert ok.status_code == 200 and ok.json()["challenge"] == "abc"

    bad = client.post(path, json={
        "type": "url_verification", "challenge": "abc", "token": "wrong",
    })
    assert bad.status_code == 401


def test_stale_card_actions_are_rejected(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = _create(client)
    path = f"/api/v1/channels/feishu/{created['channelId']}/events"

    stale = _card_body("at_missing")
    stale["header"]["create_time"] = str(
        (int(time.time()) - channels.EVENT_MAX_AGE_SECONDS - 60) * 1000
    )
    assert client.post(path, json=stale).status_code == 401

    recent = _card_body("at_missing")
    recent["header"]["create_time"] = str(int(time.time()) * 1000)
    allowed = client.post(path, json=recent)
    assert allowed.status_code == 200
    assert allowed.json()["toast"]["type"] == "error"

    # inbound messages stay idempotent by message_id: a late retry after a
    # restart is still accepted instead of being dropped
    late = _message_body(message_id="om_late")
    late["header"]["create_time"] = str((int(time.time()) - 3600) * 1000)
    accepted = client.post(path, json=late)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["ticketId"]


def test_encrypted_events_are_decrypted(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = _create(client, encrypt_key="enc-secret")
    path = f"/api/v1/channels/feishu/{created['channelId']}/events"

    challenge = client.post(path, json=_encrypt_event({
        "type": "url_verification", "challenge": "enc-abc",
        "token": "verify-me",
    }, "enc-secret"))
    assert challenge.status_code == 200, challenge.text
    assert challenge.json()["challenge"] == "enc-abc"

    inbound = client.post(
        path, json=_encrypt_event(_message_body(message_id="om_enc"), "enc-secret"),
    )
    assert inbound.status_code == 200, inbound.text
    assert inbound.json()["ticketId"]

    wrong_key = client.post(
        path, json=_encrypt_event(_message_body(message_id="om_bad"), "wrong-key"),
    )
    assert wrong_key.status_code == 401


def test_encrypted_event_without_key_is_rejected(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = _create(client)
    response = client.post(
        f"/api/v1/channels/feishu/{created['channelId']}/events",
        json=_encrypt_event(_message_body(), "some-key"),
    )
    assert response.status_code == 401


def test_inbound_message_opens_ticket_and_dedupes(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    path = f"/api/v1/channels/feishu/{created['channelId']}/events"

    first = client.post(path, json=_message_body())
    assert first.status_code == 200, first.text
    ticket_id = first.json()["ticketId"]
    assert ticket_id
    detail = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert detail["bucket"] == "queued"

    duplicate = client.post(path, json=_message_body())
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT direction, status, ticket_id FROM channel_messages"
        " WHERE channel_id = ?", (created["channelId"],),
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["direction"] == "inbound"
    assert rows[0]["ticket_id"] == ticket_id
    tickets = conn.execute(
        "SELECT count(*) FROM tickets WHERE title LIKE '%保存结果%'"
    ).fetchone()[0]
    assert tickets == 1
    conn.close()


def test_inbound_message_records_source_actor_reference(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    response = client.post(
        f"/api/v1/channels/feishu/{created['channelId']}/events",
        json=_message_body(message_id="om_actor"),
    )
    assert response.status_code == 200, response.text
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        actor = conn.execute(
            "SELECT actor_id, source_kind, external_id, status"
            " FROM source_actors WHERE source_kind = 'feishu'"
            " AND external_id = 'ou_alice'",
        ).fetchone()
        assert actor is not None and actor["status"] == "active"
        message = conn.execute(
            "SELECT actor_id FROM channel_messages WHERE external_id = 'om_actor'",
        ).fetchone()
        trigger = conn.execute(
            "SELECT actor_id FROM triggers WHERE trigger_id = ?",
            (response.json()["triggerId"],),
        ).fetchone()
        assert message["actor_id"] == actor["actor_id"]
        assert trigger["actor_id"] == actor["actor_id"]
    finally:
        conn.close()


def test_group_message_without_mention_is_ignored(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = _create(client)
    path = f"/api/v1/channels/feishu/{created['channelId']}/events"
    ignored = client.post(path, json=_message_body(chat_type="group"))
    assert ignored.status_code == 200
    assert ignored.json()["ignored"] == "no_mention"


def test_mention_placeholder_is_removed_from_ticket_title(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    response = client.post(
        f"/api/v1/channels/feishu/{created['channelId']}/events",
        json=_message_body(
            message_id="om_title", text="@_user_1 /polyopus 整理发布记录",
            chat_type="group", mentions=[{"key": "@_user_1"}],
        ),
    )
    assert response.status_code == 200, response.text
    conn = sqlite3.connect(str(db))
    try:
        title = conn.execute(
            "SELECT title FROM tickets WHERE ticket_id = ?",
            (response.json()["ticketId"],),
        ).fetchone()[0]
    finally:
        conn.close()
    assert title == "整理发布记录"


def test_probe_and_send_text_use_feishu_api(
    env: tuple[Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)

    class FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    calls: list[str] = []

    def fake_post(url: str, **kwargs: object) -> FakeResponse:
        calls.append(url)
        if "tenant_access_token" in url:
            return FakeResponse({"code": 0, "tenant_access_token": "tok"})
        return FakeResponse({"code": 0, "data": {"message_id": "om_out"}})

    monkeypatch.setattr(channels.httpx, "post", fake_post)
    probe = client.post(
        f"/api/v1/channels/{created['channelId']}/probe"
    )
    assert probe.status_code == 200 and probe.json()["ok"] is True

    conn = m.connect(db)
    try:
        channels.send_text(
            conn, tenant_id="default", channel_id=created["channelId"],
            chat_id="oc_chat", text="任务完成",
        )
    finally:
        conn.close()
    assert any("tenant_access_token" in url for url in calls)
    conn = sqlite3.connect(str(db))
    outbound = conn.execute(
        "SELECT direction, status FROM channel_messages WHERE direction='outbound'"
    ).fetchall()
    assert outbound == [("outbound", "sent")]
    conn.close()


def test_delete_disables_channel_and_pauses_source(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = _create(client)
    deleted = client.delete(f"/api/v1/channels/{created['channelId']}")
    assert deleted.status_code == 200
    assert client.get("/api/v1/channels").json()["items"] == []
    sources = client.get("/api/v1/sources").json()["items"]
    hidden = [src for src in sources if src["kind"] == "channel_feishu"][0]
    assert hidden["status"] == "paused"
    event = client.post(
        f"/api/v1/channels/feishu/{created['channelId']}/events",
        json=_message_body(),
    )
    assert event.status_code >= 400


class FakeFeishu:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.patched: list[dict] = []
        self.patch_ok = True
        self.post_ok = True

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sent = self.sent
        patched = self.patched

        class Response:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def json(self) -> dict:
                return self._payload

        def fake_post(url: str, **kwargs: object) -> Response:
            if "tenant_access_token" in url:
                return Response({"code": 0, "tenant_access_token": "tok"})
            if not self.post_ok:
                return Response({"code": 99991400, "msg": "rate limited"})
            body = kwargs.get("json") or {}
            content = body.get("content") if isinstance(body, dict) else "{}"
            if body.get("msg_type") == "interactive":
                sent.append(str(content))
            else:
                try:
                    sent.append(json.loads(str(content)).get("text", ""))
                except ValueError:
                    sent.append("")
            return Response({"code": 0, "data": {"message_id": f"om_out_{len(sent)}"}})

        def fake_patch(url: str, **kwargs: object) -> Response:
            patched.append({"url": url, "json": kwargs.get("json")})
            if not self.patch_ok:
                return Response({"code": 99991663, "msg": "update failed"})
            return Response({"code": 0, "data": {}})

        monkeypatch.setattr(channels.httpx, "post", fake_post)
        monkeypatch.setattr(channels.httpx, "patch", fake_patch)


def _open_ticket(client: TestClient, channel_id: str, text: str,
                 message_id: str) -> str:
    response = client.post(
        f"/api/v1/channels/feishu/{channel_id}/events",
        json=_message_body(message_id=message_id, text=text),
    )
    assert response.status_code == 200, response.text
    ticket_id = response.json()["ticketId"]
    assert ticket_id
    return str(ticket_id)


def _card_body(
    attention_id: str, decision: str = "approved",
    operator: str = "ou_alice", token: str = "verify-me",
) -> dict:
    return {
        "schema": "2.0",
        "header": {
            "event_type": "card.action.trigger", "token": token,
            "event_id": "evt_card",
        },
        "event": {
            "operator": {"open_id": operator},
            "action": {
                "tag": "button",
                "value": {"decision": decision, "attentionId": attention_id},
            },
        },
    }


def _action_card_body(
    value: dict, operator: str = "ou_alice", token: str = "verify-me",
) -> dict:
    return {
        "schema": "2.0",
        "header": {
            "event_type": "card.action.trigger", "token": token,
            "event_id": "evt_card_action",
        },
        "event": {
            "operator": {"open_id": operator},
            "action": {"tag": "button", "value": value},
        },
    }


def test_terminal_ticket_reply_is_queued_and_delivered(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_done",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        state = tickets.run_assignment(
            conn, store, ticket_id, content="总结一下这次发布",
            engine_config=engine.EngineConfig(workspace=ws),
        )
        assert state in ("ready", "completed", "done", "blocked")
        queued = conn.execute(
            "SELECT count(*) FROM channel_messages WHERE direction='outbound'"
            " AND status='queued' AND ticket_id = ?", (ticket_id,),
        ).fetchone()[0]
        assert queued == 1
        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn)
        assert fake.sent and "任务完成" in fake.sent[0]
        assert "总结一下这次发布" in fake.sent[0]
        assert f"/tasks?ticketId={ticket_id}" in fake.sent[0]
    finally:
        conn.close()


def _queued_text(
    conn: sqlite3.Connection, created: dict, ticket_id: str, text: str,
) -> str:
    thread_id = tickets.thread_of_ticket(conn, ticket_id)
    return channels.enqueue_text(
        conn, tenant_id="default", channel_id=created["channelId"],
        chat_id="oc_chat", text=text, ticket_id=ticket_id, thread_id=thread_id,
    )


def test_outbound_retry_then_success(
    env: tuple[Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_retry_send",
    )
    conn = m.connect(db)
    fake = FakeFeishu()
    fake.install(monkeypatch)
    monkeypatch.setattr(channels, "RETRY_BASE_SECONDS", 0)
    try:
        queue_id = _queued_text(conn, created, ticket_id, "回归提醒")
        fake.post_ok = False
        assert channels.deliver_queued(conn) == 0
        row = conn.execute(
            "SELECT status, attempts, next_retry_at, error_code"
            " FROM channel_messages WHERE message_id = ?", (queue_id,),
        ).fetchone()
        assert row["status"] == "queued"
        assert row["attempts"] == 1
        assert row["next_retry_at"] is not None
        assert "rate limited" in str(row["error_code"])
        assert not fake.sent

        fake.post_ok = True
        assert channels.deliver_queued(conn) == 1
        row = conn.execute(
            "SELECT status, attempts, external_id FROM channel_messages"
            " WHERE message_id = ?", (queue_id,),
        ).fetchone()
        assert row["status"] == "sent" and row["attempts"] == 2
        assert row["external_id"].startswith("om_out_")
        assert "回归提醒" in fake.sent[-1]
        types = [r[0] for r in conn.execute("SELECT type FROM events").fetchall()]
        assert "channel.sent" in types
    finally:
        conn.close()


def test_outbound_dead_letters_after_max_attempts(
    env: tuple[Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_dead_send",
    )
    conn = m.connect(db)
    fake = FakeFeishu()
    fake.install(monkeypatch)
    monkeypatch.setattr(channels, "RETRY_BASE_SECONDS", 0)
    try:
        queue_id = _queued_text(conn, created, ticket_id, "必失败")
        fake.post_ok = False
        for _ in range(channels.MAX_DELIVERY_ATTEMPTS):
            channels.deliver_queued(conn)
        row = conn.execute(
            "SELECT status, attempts, next_retry_at FROM channel_messages"
            " WHERE message_id = ?", (queue_id,),
        ).fetchone()
        assert row["status"] == "failed"
        assert row["attempts"] == channels.MAX_DELIVERY_ATTEMPTS
        assert row["next_retry_at"] is None
        types = [r[0] for r in conn.execute("SELECT type FROM events").fetchall()]
        assert "channel.failed" in types

        # a dead letter is never retried again
        assert channels.deliver_queued(conn) == 0
        again = conn.execute(
            "SELECT attempts FROM channel_messages WHERE message_id = ?",
            (queue_id,),
        ).fetchone()
        assert again["attempts"] == channels.MAX_DELIVERY_ATTEMPTS
    finally:
        conn.close()


def test_approve_command_resumes_ticket_and_replies(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_write",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        command = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_message_body(message_id="om_approve", text="/approve"),
        )
        assert command.status_code == 200, command.text
        assert command.json()["decision"] == "approved"
        row = conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
        assert row[0] == "ended"
        assert any(ws.rglob("out.txt"))

        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn, limit=10)
        assert any("已批准" in text for text in fake.sent)
        assert any("任务完成" in text for text in fake.sent)
    finally:
        conn.close()


def test_waiting_ticket_queues_approval_hint(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_hint",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        rows = conn.execute(
            "SELECT payload_json FROM channel_messages"
            " WHERE direction = 'outbound' AND status = 'queued' AND ticket_id = ?",
            (ticket_id,),
        ).fetchall()
        payloads = [json.loads(str(row[0])) for row in rows]
        card_items = [
            item["card"] for item in payloads if isinstance(item.get("card"), dict)
        ]
        assert card_items, payloads
        dump = json.dumps(card_items, ensure_ascii=False)
        assert "需要你确认" in dump and "写入文件" in dump
        assert "本次允许" in dump and "本会话允许" in dump
        # raw tool keys and JSON args must not leak into the card
        assert "fs.write" not in dump and "args_preview" not in dump

        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn)
        assert any("需要你确认" in text for text in fake.sent)
    finally:
        conn.close()


def test_reject_command_denies_and_replies(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_write2",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        command = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_message_body(message_id="om_reject", text="/reject"),
        )
        assert command.status_code == 200, command.text
        assert command.json()["decision"] == "denied"
        assert not any(ws.rglob("out.txt"))

        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn, limit=10)
        assert any("已拒绝" in text for text in fake.sent)
    finally:
        conn.close()


def test_command_without_pending_attention_replies(
    env: tuple[Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    response = client.post(
        f"/api/v1/channels/feishu/{created['channelId']}/events",
        json=_message_body(message_id="om_none", text="/approve"),
    )
    assert response.status_code == 200
    assert response.json()["ignored"] == "no_ticket"
    conn = m.connect(db)
    try:
        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn)
        assert fake.sent == ["当前没有待处理审批。"]
    finally:
        conn.close()


def test_command_requires_creator_or_listed_approver(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    path = f"/api/v1/channels/feishu/{created['channelId']}/events"
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_owner",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"

        denied = client.post(path, json=_message_body(
            message_id="om_mallory", text="/approve", sender="ou_mallory",
        ))
        assert denied.status_code == 200, denied.text
        assert denied.json()["denied"] == "not_approver"
        assert not any(ws.rglob("out.txt"))
        state = conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()[0]
        assert state == "open"
        audit_row = conn.execute(
            "SELECT result FROM audit_log WHERE action = 'channel.approval_denied'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None and audit_row[0] == "denied"

        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn)
        assert any("没有审批权限" in text for text in fake.sent)

        allowed = client.post(path, json=_message_body(
            message_id="om_creator", text="/approve", sender="ou_alice",
        ))
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["decision"] == "approved"
        assert any(ws.rglob("out.txt"))
    finally:
        conn.close()


def test_listed_approver_can_approve_another_users_ticket(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client, approvers=["ou_bob"])
    assert created["approvers"] == ["ou_bob"]
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_owner2",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        allowed = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_message_body(
                message_id="om_bob", text="/approve", sender="ou_bob",
            ),
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["decision"] == "approved"
        assert any(ws.rglob("out.txt"))
        state = conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()[0]
        assert state == "ended"
    finally:
        conn.close()


def test_card_action_approves_and_resumes(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_card",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "success"
        # Feishu only refreshes the card for {"type": "raw", "data": card}
        assert payload["card"]["type"] == "raw"
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "已批准，正在执行" in updated
        assert "写入文件" in updated
        assert "actions" not in updated
        assert any(ws.rglob("out.txt"))
        state = conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0]
        assert state == "ended"

        fake = FakeFeishu()
        fake.install(monkeypatch)
        channels.deliver_queued(conn, limit=10)
        assert any("任务完成" in text for text in fake.sent)
    finally:
        conn.close()


def test_card_action_session_approval_remembers_the_tool(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_session",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id, decision="approved_session"),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "success"
        assert "本会话" in payload["toast"]["content"]
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "本会话允许" in updated
        assert any(ws.rglob("out.txt"))
        assert conn.execute(
            "SELECT status FROM approvals WHERE approval_id ="
            " (SELECT source_id FROM attentions WHERE attention_id = ?)",
            (attention_id,),
        ).fetchone()[0] == "approved_session"
        thread_id = tickets.thread_of_ticket(conn, ticket_id)
        settings = json.loads(conn.execute(
            "SELECT settings_json FROM threads WHERE thread_id = ?", (thread_id,),
        ).fetchone()[0] or "{}")
        assert "fs.write" in settings.get("approvedTools", [])
    finally:
        conn.close()


def test_card_action_denies_and_updates_card_in_place(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_card_deny2",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id, decision="denied"),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "success"
        assert payload["card"]["type"] == "raw"
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "已拒绝" in updated and "这次操作不会执行" in updated
        assert "approve" not in updated.lower()
        assert not any(ws.rglob("out.txt"))
        attention_status = conn.execute(
            "SELECT status FROM attentions WHERE attention_id = ?", (attention_id,),
        ).fetchone()[0]
        assert attention_status == "answered"
    finally:
        conn.close()


def test_result_card_keeps_answer_line_breaks() -> None:
    card = cards.result_card(
        state="ready",
        summary="已经保存好了 ✅\n\n- 文件：`out.txt`\n- 内容：你好",
        ticket_title="保存结果到 out.txt",
    )
    content = card["elements"][0]["text"]["content"]
    assert "• 文件：`out.txt`\n• 内容：你好" in content


def test_result_card_links_to_the_task() -> None:
    card = cards.result_card(
        state="blocked", summary="预算不足", ticket_title="发布 1.2",
        ticket_url="https://poly.example/tasks?ticketId=tk_1",
    )
    actions = [el for el in card["elements"] if el.get("tag") == "action"]
    assert actions
    button = actions[0]["actions"][0]
    assert button["url"] == "https://poly.example/tasks?ticketId=tk_1"
    assert button["text"]["content"] == "打开任务"


def test_blocked_result_card_offers_guarded_stop() -> None:
    card = cards.result_card(
        state="blocked", summary="预算不足", ticket_title="发布 1.2",
        ticket_id="tk_blocked",
        ticket_url="https://poly.example/tasks?ticketId=tk_blocked",
    )
    rows = [el for el in card["elements"] if el.get("tag") == "action"]
    assert rows
    retry, stop, open_task = rows[0]["actions"]
    assert retry["value"] == {"action": "retry", "ticketId": "tk_blocked"}
    assert retry["type"] == "primary"
    assert retry["confirm"]["title"]["content"]
    assert stop["value"] == {"action": "stop", "ticketId": "tk_blocked"}
    assert stop["type"] == "danger"
    # Feishu asks before the callback fires; title and text are both required
    assert stop["confirm"]["title"]["content"]
    assert stop["confirm"]["text"]["content"]
    assert open_task["url"].endswith("/tasks?ticketId=tk_blocked")


def test_ready_result_card_has_no_stop_button() -> None:
    card = cards.result_card(state="ready", summary="完成", ticket_id="tk_done")
    assert not [el for el in card["elements"] if el.get("tag") == "action"]


def test_expired_card_stays_concise() -> None:
    long_answer = "刚才的写入被拒绝了，先跟你确认文件名。" * 30
    card = cards.result_card(
        state="expired",
        summary=long_answer,
        ticket_title="输出一个马上周五的txt文件",
        ticket_url="https://poly.example/tasks?ticketId=tk_1",
    )
    dump = json.dumps(card, ensure_ascii=False)
    assert "审批超时，已按拒绝处理" in dump
    # the follow-up model answer and the redundant note stay out of terminal cards
    assert "刚才的写入被拒绝了" not in dump
    assert "在 PolyOpus 任务页" not in dump


def test_approval_ttl_comes_from_settings(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    monkeypatch.setenv("POLY_APPROVAL_TTL_SECONDS", "120")
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_ttl",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        row = conn.execute(
            "SELECT created_at, expires_at FROM approvals WHERE turn_id ="
            " (SELECT turn_id FROM attentions WHERE ticket_id = ?"
            "  AND status = 'pending') ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        assert row is not None
        assert int(row["expires_at"]) - int(row["created_at"]) == 120
    finally:
        conn.close()


def _expire_pending_approval(
    conn: sqlite3.Connection, ticket_id: str,
) -> str:
    """Make the pending approval overdue without running the sweeper."""
    row = conn.execute(
        "SELECT attention_id, source_id FROM attentions"
        " WHERE ticket_id = ? AND status = 'pending'", (ticket_id,),
    ).fetchone()
    assert row is not None
    conn.execute(
        "UPDATE approvals SET expires_at = 1 WHERE approval_id = ?",
        (row["source_id"],),
    )
    conn.execute(
        "UPDATE attentions SET expires_at = 1 WHERE attention_id = ?",
        (row["attention_id"],),
    )
    conn.commit()
    return str(row["attention_id"])


def test_card_action_stops_ticket(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_stop",
    )
    conn = m.connect(db)
    try:
        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_action_card_body({"action": "stop", "ticketId": ticket_id}),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "success"
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "任务已取消" in updated
        assert '"action": "stop"' not in updated
        assert conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0] == "ended"
        audit_row = conn.execute(
            "SELECT result FROM audit_log WHERE action = 'ticket.stop'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None and audit_row[0] == "ok"

        # a second click must not overwrite whatever owns the message now
        again = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_action_card_body({"action": "stop", "ticketId": ticket_id}),
        )
        assert again.json()["toast"]["type"] == "info"
        assert "card" not in again.json()
    finally:
        conn.close()


def test_card_action_stop_rejects_non_creator(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_stop_deny",
    )
    conn = m.connect(db)
    try:
        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_action_card_body(
                {"action": "stop", "ticketId": ticket_id}, operator="ou_mallory",
            ),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "error"
        assert "权限" in payload["toast"]["content"]
        assert conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0] == "open"
        audit_row = conn.execute(
            "SELECT result FROM audit_log WHERE action = 'channel.stop_denied'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None and audit_row[0] == "denied"
    finally:
        conn.close()


def test_stop_dismisses_pending_approval_and_late_click_is_inert(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_stop_approval",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        stopped = client.post(f"/api/v1/tickets/{ticket_id}/stop")
        assert stopped.status_code == 200, stopped.text
        assert conn.execute(
            "SELECT status FROM attentions WHERE attention_id = ?", (attention_id,),
        ).fetchone()[0] == "dismissed"
        assert conn.execute(
            "SELECT status FROM approvals WHERE approval_id ="
            " (SELECT source_id FROM attentions WHERE attention_id = ?)",
            (attention_id,),
        ).fetchone()[0] == "expired"

        # A late card click must not resume a stopped ticket or run the tool.
        late = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert late.status_code == 200, late.text
        assert late.json()["toast"]["type"] == "info"
        assert "停止" in late.json()["toast"]["content"]
        updated = json.dumps(late.json()["card"]["data"], ensure_ascii=False)
        assert "任务已取消" in updated
        assert not any(ws.rglob("out.txt"))
        assert conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0] == "ended"
    finally:
        conn.close()


def _insert_blocked_attention(conn: sqlite3.Connection, ticket_id: str) -> str:
    """Synthetic blocked attention (report tails need a full budget run)."""
    attention_id = "at_blocked_" + ticket_id[-8:]
    conn.execute(
        "INSERT INTO attentions (tenant_id, attention_id, ticket_id, turn_id,"
        " kind, source_type, source_id, payload_json, status, expires_at,"
        " created_at) VALUES ('default', ?, ?, NULL, 'blocked', 'ticket', ?, ?,"
        " 'pending', 4102444800, 1)",
        (
            attention_id, ticket_id, ticket_id,
            json.dumps(
                {"reason": "budget_exceeded", "next_action": "调整预算后重派",
                 "summary": "预算超限，任务阻塞"},
                ensure_ascii=False,
            ),
        ),
    )
    conn.commit()
    return attention_id


def test_card_action_retries_blocked_ticket(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_retry",
    )
    conn = m.connect(db)
    try:
        attention_id = _insert_blocked_attention(conn, ticket_id)
        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_action_card_body({"action": "retry", "ticketId": ticket_id}),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "success"
        assert "重新排队" in payload["toast"]["content"]
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "任务已重新排队" in updated
        assert '"action": "retry"' not in updated
        assert conn.execute(
            "SELECT status FROM attentions WHERE attention_id = ?", (attention_id,),
        ).fetchone()[0] == "dismissed"
        state, bucket = conn.execute(
            "SELECT state, bucket FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()
        assert state == "open" and bucket == "queued"
        audit_row = conn.execute(
            "SELECT result FROM audit_log WHERE action = 'ticket.reassign'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None and audit_row[0] == "ok"
    finally:
        conn.close()


def test_card_action_retry_rejects_non_creator(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 总结一下这次发布", "om_retry_deny",
    )
    conn = m.connect(db)
    try:
        attention_id = _insert_blocked_attention(conn, ticket_id)
        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_action_card_body(
                {"action": "retry", "ticketId": ticket_id}, operator="ou_mallory",
            ),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "error"
        assert "权限" in payload["toast"]["content"]
        assert conn.execute(
            "SELECT status FROM attentions WHERE attention_id = ?", (attention_id,),
        ).fetchone()[0] == "pending"
        assert conn.execute(
            "SELECT bucket FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0] == "queued"
        audit_row = conn.execute(
            "SELECT result FROM audit_log WHERE action = 'channel.retry_denied'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None and audit_row[0] == "denied"
    finally:
        conn.close()


def test_card_action_repeat_click_does_not_overwrite_result(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_repeat",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        first = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert first.status_code == 200, first.text
        assert first.json()["card"]["data"]["header"]["title"]["content"] == "已批准，正在执行"

        # The background resume already ended the ticket; a late click must not
        # downgrade the result card that now owns the message.
        second = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert second.status_code == 200, second.text
        assert second.json()["toast"]["type"] == "info"
        assert "已处理" in second.json()["toast"]["content"]
        assert "card" not in second.json()
        assert any(ws.rglob("out.txt"))
    finally:
        conn.close()


def test_card_action_after_other_decision_marks_card_handled(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_handled",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        row = conn.execute(
            "SELECT attention_id, source_id FROM attentions"
            " WHERE ticket_id = ? AND status = 'pending'", (ticket_id,),
        ).fetchone()
        attention_id = str(row["attention_id"])
        # Simulate another approver answering while the ticket is still resuming.
        conn.execute(
            "UPDATE approvals SET status = 'approved', decisions_json = ?"
            " WHERE approval_id = ?", ('{"by": "ou_bob", "decision": "approved"}',
                                       str(row["source_id"])),
        )
        conn.execute(
            "UPDATE attentions SET status = 'answered' WHERE attention_id = ?",
            (attention_id,),
        )
        conn.commit()

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["toast"]["type"] == "info"
        assert "已处理" in payload["toast"]["content"]
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "已批准，正在执行" in updated
        assert "actions" not in updated
    finally:
        conn.close()


def test_card_action_expired_approval_denies_and_marks_card(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_expired",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = _expire_pending_approval(conn, ticket_id)

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        # approve on an overdue approval must degrade to denied, never execute
        assert payload["toast"]["type"] == "warning"
        assert "过期" in payload["toast"]["content"]
        updated = json.dumps(payload["card"]["data"], ensure_ascii=False)
        assert "审批已过期" in updated and "这次操作没有执行" in updated
        assert not any(ws.rglob("out.txt"))
        assert conn.execute(
            "SELECT status FROM approvals WHERE approval_id ="
            " (SELECT source_id FROM attentions WHERE attention_id = ?)",
            (attention_id,),
        ).fetchone()[0] == "expired"
        assert conn.execute(
            "SELECT status FROM attentions WHERE attention_id = ?", (attention_id,),
        ).fetchone()[0] == "expired"
        assert conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0] == "ended"
        # the terminal card is an expired card, not a misleading "user rejected"
        queued = conn.execute(
            "SELECT payload_json FROM channel_messages WHERE direction = 'outbound'"
            " AND ticket_id = ? ORDER BY id DESC LIMIT 1", (ticket_id,),
        ).fetchone()
        result = json.dumps(
            json.loads(str(queued[0])).get("card") or {}, ensure_ascii=False,
        )
        assert "审批已过期" in result and "审批超时" in result
    finally:
        conn.close()


def test_approve_command_after_expiry_is_denied(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_expired_cmd",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    fake = FakeFeishu()
    fake.install(monkeypatch)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        _expire_pending_approval(conn, ticket_id)

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_message_body(message_id="om_expired_approve", text="/approve"),
        )
        assert response.status_code == 200, response.text
        assert response.json()["decision"] == "denied"
        assert not any(ws.rglob("out.txt"))
        assert conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()[0] == "ended"
        channels.deliver_queued(conn)
        assert any("审批已过期" in text for text in fake.sent)
    finally:
        conn.close()


def _delivered_approval_message(conn: sqlite3.Connection, ticket_id: str) -> str:
    row = conn.execute(
        "SELECT external_id FROM channel_messages"
        " WHERE direction = 'outbound' AND ticket_id = ?"
        " AND json_extract(payload_json, '$.kind') = 'approval'"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_ticket_result_edits_the_clicked_card(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_one_card",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    fake = FakeFeishu()
    fake.install(monkeypatch)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        channels.deliver_queued(conn)
        card_message_id = _delivered_approval_message(conn, ticket_id)
        assert card_message_id
        sent_before = len(fake.sent)
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert response.status_code == 200, response.text
        channels.deliver_queued(conn)

        assert len(fake.sent) == sent_before  # no second bubble for one task
        assert fake.patched, "expected the approval card to be edited"
        edit = fake.patched[-1]
        assert edit["url"].endswith(f"/open-apis/im/v1/messages/{card_message_id}")
        content = json.loads(str(edit["json"]["content"]))
        dump = json.dumps(content, ensure_ascii=False)
        assert "任务完成" in dump
        assert "已批准，正在执行" not in dump
    finally:
        conn.close()


def test_ticket_result_falls_back_when_card_edit_fails(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_card_edit_fail",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    fake = FakeFeishu()
    fake.install(monkeypatch)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        channels.deliver_queued(conn)
        assert _delivered_approval_message(conn, ticket_id)
        sent_before = len(fake.sent)
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        fake.patch_ok = False
        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id),
        )
        assert response.status_code == 200, response.text
        channels.deliver_queued(conn)

        assert fake.patched
        assert len(fake.sent) == sent_before + 1  # fallback sends a new card
        assert "任务完成" in fake.sent[-1]
    finally:
        conn.close()


def test_card_action_rejects_non_approver(
    env: tuple[Path, TestClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, client = env
    created = _create(client)
    ticket_id = _open_ticket(
        client, created["channelId"], "/polyopus 保存结果到 out.txt", "om_card_deny",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(channels, "_workspace", lambda: ws)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert tickets.run_assignment(
            conn, store, ticket_id, content="/polyopus 保存结果到 out.txt",
            engine_config=engine.EngineConfig(workspace=ws),
        ) == "waiting"
        attention_id = conn.execute(
            "SELECT attention_id FROM attentions WHERE ticket_id = ?"
            " AND status = 'pending'", (ticket_id,),
        ).fetchone()[0]

        response = client.post(
            f"/api/v1/channels/feishu/{created['channelId']}/events",
            json=_card_body(attention_id, operator="ou_mallory"),
        )
        assert response.status_code == 200, response.text
        assert response.json()["toast"]["type"] == "error"
        status = conn.execute(
            "SELECT status FROM attentions WHERE attention_id = ?", (attention_id,),
        ).fetchone()[0]
        assert status == "pending"
        assert not any(ws.rglob("out.txt"))
    finally:
        conn.close()


def test_channel_routes_inbound_to_bound_expert(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = _create(client)
    agent = client.post("/api/v1/agents", json={
        "name": "通道专家", "systemPrompt": "你负责通道消息。",
    }).json()
    agent_id = agent["agentId"]
    published = client.post(f"/api/v1/agents/{agent_id}/publish")
    assert published.status_code == 200, published.text

    bound = client.put(f"/api/v1/agents/{agent_id}/channels", json={
        "channelIds": [created["channelId"]],
    })
    assert bound.status_code == 200, bound.text
    assert bound.json()["items"][0]["enabled"] is True
    assert bound.json()["items"][0]["boundAgentName"] == "通道专家"

    path = f"/api/v1/channels/feishu/{created['channelId']}/events"
    response = client.post(path, json=_message_body(message_id="om_bound"))
    assert response.status_code == 200, response.text
    ticket_id = response.json()["ticketId"]

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    thread_id = tickets.thread_of_ticket(conn, ticket_id)
    row = conn.execute(
        "SELECT agent_id, agent_version_id FROM threads WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    assert row is not None
    assert row["agent_id"] == agent_id
    assert row["agent_version_id"]

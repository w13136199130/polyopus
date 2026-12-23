"""O-20: real image resize/display derivative, vision selection and guards."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.conversations import context as context_svc
from polyopus.kernel.models.gateway import ChatMessage, ModelRequest
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _png(
    width: int, height: int, color: tuple[int, int, int] = (10, 120, 200),
    *, mode: str = "RGB",
) -> bytes:
    image = Image.new(mode, (width, height), color if mode == "RGB" else 1)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _jpeg(width: int, height: int) -> bytes:
    image = Image.new("RGB", (width, height), (200, 80, 40))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=80)
    return buffer.getvalue()


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, Path]]:
    db = tmp_path / "o20.db"
    data_dir = tmp_path / "data"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", data_dir=data_dir,
        workspace_dir=tmp_path / "ws", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        }).status_code == 200
        yield client, db, data_dir


def _thread(client: TestClient) -> str:
    response = client.post("/api/v1/threads", json={"title": "图片"})
    assert response.status_code == 201, response.text
    return str(response.json()["threadId"])


def _upload(
    client: TestClient, thread_id: str, name: str, data: bytes, mime: str,
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/attachments",
        files={"file": (name, data, mime)},
        data={"threadId": thread_id},
    )
    return {"status": response.status_code, "body": response.json()}


def test_4k_image_upload_generates_display_derivative_and_keeps_original(
    env: tuple[TestClient, Path, Path],
) -> None:
    client, db, data_dir = env
    thread_id = _thread(client)
    original = _png(3840, 2160)
    uploaded = _upload(client, thread_id, "photo.png", original, "image/png")
    assert uploaded["status"] == 200, uploaded["body"]
    body = uploaded["body"]
    assert body["width"] == 3840 and body["height"] == 2160
    assert body["resized"] is True
    assert body["displayUrl"] == body["url"] + "?display=1"
    assert body["displayMime"] == "image/png"
    assert body["displaySize"] < len(original)

    # Original bytes stay content-addressed and downloadable unchanged.
    sha = hashlib.sha256(original).hexdigest()
    assert body["sha256"] == sha
    original_path = (
        data_dir / "attachments" / "sha256" / sha[:2] / sha[2:4] / sha
    )
    assert original_path.read_bytes() == original
    original_download = client.get(body["url"])
    assert original_download.status_code == 200
    assert original_download.headers["content-type"].startswith("image/png")
    assert original_download.content == original

    # Display variant is <=2048px and used for message thumbnails.
    display = client.get(body["displayUrl"])
    assert display.status_code == 200
    assert display.headers["content-type"].startswith("image/png")
    assert display.content != original and len(display.content) < len(original)
    with Image.open(io.BytesIO(display.content)) as resized:
        assert resized.size == (2048, 1152)

    meta = client.get(f"/api/v1/attachments/{body['id']}?meta=true").json()
    assert (meta["width"], meta["height"], meta["resized"]) == (
        3840, 2160, True,
    )

    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT storage_key, display_storage_key, display_mime, display_size"
            " FROM attachments WHERE attachment_id = ?", (body["id"],),
        ).fetchone()
        assert row["display_storage_key"] != row["storage_key"]
        assert row["display_mime"] == "image/png"
        assert int(row["display_size"]) == len(display.content)
    finally:
        conn.close()

    # Binding to a message exposes the display URL + dimensions for the UI.
    turn = client.post(f"/api/v1/threads/{thread_id}/turns", json={
        "content": "看看这张图", "attachmentIds": [body["id"]],
    })
    assert turn.status_code == 202, turn.text
    messages = client.get(f"/api/v1/threads/{thread_id}/messages").json()["items"]
    blocks = [
        block for item in messages for block in item.get("blocks", [])
        if block.get("type") == "file"
    ]
    assert blocks and blocks[0]["attachmentId"] == body["id"]
    assert blocks[0]["resized"] is True
    assert blocks[0]["width"] == 3840 and blocks[0]["height"] == 2160
    assert blocks[0]["displayUrl"].endswith("?display=1")


def test_small_image_keeps_original_as_display(
    env: tuple[TestClient, Path, Path],
) -> None:
    client, _db, _data_dir = env
    thread_id = _thread(client)
    original = _png(640, 480)
    uploaded = _upload(client, thread_id, "small.png", original, "image/png")
    assert uploaded["status"] == 200, uploaded["body"]
    body = uploaded["body"]
    assert (body["width"], body["height"], body["resized"]) == (640, 480, False)
    assert body["displayUrl"] == body["url"]
    assert client.get(body["displayUrl"]).content == original


def test_image_upload_rejects_forged_mime_and_decompression_bomb(
    env: tuple[TestClient, Path, Path],
) -> None:
    client, _db, _data_dir = env
    thread_id = _thread(client)

    forged = _upload(
        client, thread_id, "fake.png", b"<html>not an image</html>", "image/png",
    )
    assert forged["status"] == 415
    assert forged["body"]["error"]["code"] == "ATTACHMENT_UNSUPPORTED_TYPE"
    assert forged["body"]["error"]["details"]["reason"] == "invalid_image"

    mismatch = _upload(client, thread_id, "wrong.png", _jpeg(120, 120), "image/png")
    assert mismatch["status"] == 415
    assert mismatch["body"]["error"]["code"] == "ATTACHMENT_UNSUPPORTED_TYPE"
    details = mismatch["body"]["error"]["details"]
    assert details["reason"] == "mime_mismatch" and details["detected"] == "JPEG"

    bomb = _png(8000, 8000, mode="1")
    huge = _upload(client, thread_id, "bomb.png", bomb, "image/png")
    assert huge["status"] == 413, huge["body"]
    assert huge["body"]["error"]["code"] == "ATTACHMENT_TOO_LARGE"
    assert huge["body"]["error"]["details"]["reason"] == "image_pixels"
    assert huge["body"]["error"]["details"]["limitPixels"] == 40_000_000


def test_vision_history_selects_display_images_within_model_limits(
    env: tuple[TestClient, Path, Path],
) -> None:
    client, db, data_dir = env
    thread_id = _thread(client)
    first = _upload(client, thread_id, "one.png", _png(3000, 1500), "image/png")
    second = _upload(client, thread_id, "two.png", _png(2600, 1300), "image/png")
    assert first["status"] == second["status"] == 200
    turn = client.post(f"/api/v1/threads/{thread_id}/turns", json={
        "content": "比较两张图",
        "attachmentIds": [first["body"]["id"], second["body"]["id"]],
    })
    assert turn.status_code == 202, turn.text

    conn = m.connect(db)
    try:
        history = context_svc.message_history(
            conn, tenant_id="default", thread_id=thread_id,
            data_dir=data_dir, vision_max_images=1,
        )
        assert history and history[-1].role == "user"
        message = history[-1]
        assert len(message.images) == 1
        image = message.images[0]
        assert image.mime == "image/png"
        assert image.data_url.startswith("data:image/png;base64,")
        decoded = base64.b64decode(image.data_url.split(",", 1)[1])
        with Image.open(io.BytesIO(decoded)) as resized:
            assert max(resized.size) <= 2048
        assert len(decoded) < len(_png(3000, 1500))
        assert "未发送" in message.content

        no_vision = context_svc.message_history(
            conn, tenant_id="default", thread_id=thread_id,
            data_dir=data_dir, vision_max_images=0,
        )
        assert no_vision[-1].images == ()

        tiny_limit = context_svc.message_history(
            conn, tenant_id="default", thread_id=thread_id,
            data_dir=data_dir, vision_max_images=4, vision_max_image_bytes=16,
        )
        assert tiny_limit[-1].images == ()
        assert "模型限制" in tiny_limit[-1].content
    finally:
        conn.close()

    # OpenAI-compatible wire shape sends text + image_url data URL.
    from polyopus.kernel.models.openai_compat import (
        OpenAICompatProvider,
        ProviderConfig,
    )

    provider = OpenAICompatProvider(ProviderConfig(base_url="http://example.test/v1"))
    payload = provider._payload(ModelRequest(
        model="vision-1",
        messages=(ChatMessage(
            role="user", content="看图", images=(message.images[0],),
        ),),
    ))
    wire_content = payload["messages"][0]["content"]
    assert isinstance(wire_content, list)
    assert wire_content[0] == {"type": "text", "text": "看图"}
    assert wire_content[1]["type"] == "image_url"
    assert wire_content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    # Ensure the wire payload serializes cleanly (no bytes leakage).
    assert "image_url" in json.dumps(payload, ensure_ascii=False)


def test_checkpoint_roundtrip_preserves_vision_images(
    env: tuple[TestClient, Path, Path],
) -> None:
    _client, _db, _data_dir = env
    from polyopus.kernel.models.gateway import VisionImage
    from polyopus.workers.turn_checkpoint import (
        _deserialize_messages,
        _serialize_messages,
    )

    message = ChatMessage(
        role="user", content="看图",
        images=(VisionImage(
            mime="image/png", data_url="data:image/png;base64,AAAA",
            name="photo.png", attachment_id="af_1",
        ),),
    )
    restored = _deserialize_messages(_serialize_messages([message]))
    assert restored[0].images == message.images

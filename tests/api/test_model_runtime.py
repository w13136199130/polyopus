"""Runtime adapters for configured embedding/search/voice/generation/decision."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.kernel.tools import dispatch
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class _Handler(BaseHTTPRequestHandler):
    state: dict[str, Any] = {"posts": []}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: object) -> None:
        self._send(200, json.dumps(payload).encode("utf-8"), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        if self.path.endswith("/models"):
            self._json({"data": [{"id": "embed-a"}, {"id": "embed-b"}]})
            return
        self._json({"ok": True})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        self.state["posts"].append(self.path)
        if self.path.endswith("/embeddings"):
            try:
                body = json.loads(raw.decode("utf-8"))
                inputs = body.get("input") or []
            except (ValueError, UnicodeDecodeError):
                inputs = []
            data = []
            for index, text in enumerate(inputs):
                vector = [1.0, 0.0] if "备份" in str(text) else [0.0, 1.0]
                data.append({"index": index, "embedding": vector})
            self._json({"data": data})
            return
        if self.path == "/search":
            self._json({
                "results": [{
                    "title": "Tavily Hit",
                    "url": "https://example.test/hit",
                    "content": "搜索摘要",
                    "score": 0.9,
                }],
            })
            return
        if self.path == "/res/v1/web/search":
            self._json({
                "web": {"results": [{
                    "title": "Brave Hit",
                    "url": "https://example.test/brave",
                    "description": "brave snippet",
                }]},
            })
            return
        if self.path.endswith("/audio/transcriptions"):
            self._json({"text": "识别结果"})
            return
        if self.path.endswith("/audio/speech"):
            self._send(200, b"ID3fake-audio", "audio/mpeg")
            return
        if self.path.endswith("/images/generations"):
            self._json({"data": [{"url": "https://example.test/image.png"}]})
            return
        if self.path.endswith("/videos/generations"):
            self._json({"data": [{"url": "https://example.test/video.mp4"}]})
            return
        if self.path.endswith("/chat/completions"):
            try:
                body = json.loads(raw.decode("utf-8"))
                user_message = next(
                    (
                        message.get("content", "")
                        for message in body.get("messages", [])
                        if message.get("role") == "user"
                    ),
                    "",
                )
                parsed = json.loads(user_message)
                items = parsed.get("items", []) if isinstance(parsed, dict) else []
            except (ValueError, UnicodeDecodeError):
                items = []
            scores = {
                str(item.get("id")): (0.9 if "keep" in str(item.get("id")) else 0.1)
                for item in items
                if isinstance(item, dict)
            }
            self._json({
                "choices": [{
                    "message": {
                        "content": json.dumps({"scores": scores}),
                    },
                }],
            })
            return
        self._json({"ok": True})


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, str]]:
    db = tmp_path / "runtime.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, workspace_dir=tmp_path / "ws",
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        }).status_code == 200
        handler = type("Handler", (_Handler,), {"state": {"posts": []}})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        try:
            yield client, db, base_url
        finally:
            server.shutdown()
            server.server_close()


def test_embedding_fetch_models_and_local_builtin_toggle(
    env: tuple[TestClient, Path, str],
) -> None:
    client, _db, base_url = env
    catalog = client.get("/api/v1/admin/model-services/embedding").json()
    onnx = next(row for row in catalog["items"] if row["providerKey"] == "onnx")
    assert onnx["enabled"] is False

    enabled = client.patch("/api/v1/admin/model-services/ms_embedding_onnx", json={
        "enabled": True,
    })
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["item"]["enabled"] is True
    disabled = client.patch("/api/v1/admin/model-services/ms_embedding_onnx", json={
        "enabled": False,
    })
    assert disabled.json()["item"]["enabled"] is False

    configured = client.patch(
        "/api/v1/admin/model-services/ms_embedding_siliconflow",
        json={"apiKey": "sk-embed", "baseUrl": base_url},
    )
    assert configured.status_code == 200, configured.text
    fetched = client.post("/api/v1/admin/model-services/fetch-models", json={
        "serviceId": "ms_embedding_siliconflow",
        "baseUrl": base_url,
        "apiKey": "sk-embed",
    })
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["ok"] is True
    assert fetched.json()["items"] == ["embed-a", "embed-b"]
    tested = client.post(
        "/api/v1/admin/model-services/ms_embedding_siliconflow/test",
        json={"model": "embed-a"},
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["ok"] is True
    assert tested.json()["model"] == "embed-a"
    assert tested.json()["dimension"] == 2
    saved = client.patch(
        "/api/v1/admin/model-services/ms_embedding_siliconflow",
        json={"config": {
            "models": ["embed-a", "embed-b"],
            "defaultModel": "embed-b",
            "modelSettings": {
                "embed-a": {"displayName": "Embed A", "enabled": True},
                "embed-b": {"displayName": "", "enabled": False},
            },
        }},
    )
    assert saved.status_code == 200, saved.text
    items = saved.json()["item"]["modelItems"]
    assert items[0]["displayName"] == "Embed A"
    assert items[1]["name"] == "embed-b"
    revealed = client.post(
        "/api/v1/admin/model-services/ms_embedding_siliconflow/reveal-key"
    )
    assert revealed.status_code == 200, revealed.text
    assert revealed.json()["apiKey"] == "sk-embed"
    cleared = client.patch(
        "/api/v1/admin/model-services/ms_embedding_siliconflow",
        json={"clearApiKey": True},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["item"]["hasKey"] is False
    assert client.post(
        "/api/v1/admin/model-services/ms_embedding_siliconflow/reveal-key"
    ).json()["apiKey"] == ""


def test_embedding_runtime_drives_knowledge_search(
    env: tuple[TestClient, Path, str],
) -> None:
    client, db, base_url = env
    configured = client.patch(
        "/api/v1/admin/model-services/ms_embedding_siliconflow",
        json={"apiKey": "sk-embed", "baseUrl": base_url},
    )
    assert configured.status_code == 200, configured.text
    saved = client.put("/api/v1/admin/model-services/embedding/settings", json={
        "enabled": True,
        "defaultServiceId": "ms_embedding_siliconflow",
    })
    assert saved.status_code == 200, saved.text
    kb_id = client.post("/api/v1/knowledge-bases", json={
        "name": "向量库",
    }).json()["kbId"]
    upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
        "filename": "ops.md",
        "content": "# 运维\n## 备份\n每天备份，保留七份。\n",
    })
    assert upload.status_code == 201, upload.text
    result = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份",
    }).json()
    assert result["status"] == "ok"
    assert result["mode"] == "embedding"
    assert result["embedding"]["provider"] == "SiliconFlow"
    assert result["hits"][0]["doc"] == "ops.md"

    listing = client.get("/api/v1/knowledge-bases").json()
    assert listing["retrieval"]["embeddingConfigured"] is True
    assert {"lexical", "dense", "hybrid"} <= set(listing["retrieval"]["modes"])

    lexical = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份", "mode": "lexical",
    }).json()
    assert lexical["status"] == "ok"
    assert lexical["mode"] == "lexical"

    dense = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份", "mode": "dense",
    }).json()
    assert dense["status"] == "ok"
    assert dense["mode"] == "embedding"

    hybrid = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份", "mode": "hybrid",
    }).json()
    assert hybrid["status"] == "ok"
    assert hybrid["mode"] == "hybrid"
    assert hybrid["components"]["lexical"] >= 1
    assert hybrid["components"]["embedding"] >= 1
    assert hybrid["hits"][0]["doc"] == "ops.md"

    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT embedding_json FROM knowledge_chunks WHERE kb_id = ?",
            (kb_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row[0] is not None


def test_search_runtime_and_web_search_tool(
    env: tuple[TestClient, Path, str],
) -> None:
    client, db, base_url = env
    degraded = client.post("/api/v1/search/web", json={"query": "降级"}).json()
    assert degraded["provider"] == "builtin"
    assert degraded["degraded"] is True
    assert degraded["results"] == []

    configured = client.patch(
        "/api/v1/admin/model-services/ms_search_tavily",
        json={"apiKey": "sk-search", "baseUrl": base_url.removesuffix("/v1")},
    )
    assert configured.status_code == 200, configured.text
    assert client.put("/api/v1/admin/model-services/search/settings", json={
        "defaultServiceId": "ms_search_tavily",
    }).status_code == 200

    response = client.post("/api/v1/search/web", json={
        "query": "测试搜索", "maxResults": 2,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "Tavily"
    assert body["results"][0]["title"] == "Tavily Hit"

    conn = m.connect(db)
    try:
        result = dispatch(
            "web.search", Path("."), json.dumps({"query": "工具搜索"}),
            conn=conn, tenant_id="default",
        )
    finally:
        conn.close()
    assert result.ok and result.output["provider"] == "Tavily"


def test_voice_runtime_uses_configured_stt_and_tts(
    env: tuple[TestClient, Path, str],
) -> None:
    client, _db, base_url = env
    stt = client.patch("/api/v1/admin/model-services/ms_voice_stt_openai", json={
        "apiKey": "sk-stt", "baseUrl": base_url, "config": {"models": ["whisper-1"]},
    })
    assert stt.status_code == 200, stt.text
    tts = client.patch("/api/v1/admin/model-services/ms_voice_tts_openai", json={
        "apiKey": "sk-tts", "baseUrl": base_url, "config": {"models": ["tts-1"]},
    })
    assert tts.status_code == 200, tts.text
    assert client.put("/api/v1/admin/model-services/voice_stt/settings", json={
        "defaultServiceId": "ms_voice_stt_openai",
    }).status_code == 200
    assert client.put("/api/v1/admin/model-services/voice_tts/settings", json={
        "defaultServiceId": "ms_voice_tts_openai",
    }).status_code == 200

    transcribed = client.post("/api/v1/voice/transcribe", json={
        "audioBase64": base64.b64encode(b"fake-audio").decode(),
        "filename": "a.webm",
    })
    assert transcribed.status_code == 200, transcribed.text
    assert transcribed.json()["text"] == "识别结果"
    assert transcribed.json()["model"] == "whisper-1"

    spoken = client.post("/api/v1/voice/speech", json={"text": "你好"})
    assert spoken.status_code == 200, spoken.text
    assert spoken.json()["audioBase64"] == base64.b64encode(b"ID3fake-audio").decode()
    assert spoken.json()["mime"] == "audio/mpeg"
    probed = client.post(
        "/api/v1/admin/model-services/ms_voice_stt_openai/test",
        json={"capability": "voice_stt"},
    )
    assert probed.status_code == 200, probed.text
    assert probed.json()["ok"] is True
    assert probed.json()["detail"] == "凭证可用"


def test_generation_runtime_routes_image_and_video(
    env: tuple[TestClient, Path, str],
) -> None:
    client, _db, base_url = env
    created = client.post("/api/v1/admin/model-services/generation", json={
        "name": "内部媒体服务",
        "kind": "openai_compat",
        "baseUrl": base_url,
        "apiKey": "sk-media",
        "config": {"models": ["img-model", "vid-model"]},
    })
    assert created.status_code == 201, created.text
    service_id = created.json()["item"]["serviceId"]
    saved = client.put("/api/v1/admin/model-services/generation/settings", json={
        "enabled": True,
        "defaultServiceId": service_id,
        "config": {
            "defaultImageServiceId": f"{service_id}::img-model",
            "defaultVideoServiceId": f"{service_id}::vid-model",
        },
    })
    assert saved.status_code == 200, saved.text

    image = client.post("/api/v1/generation/image", json={
        "prompt": "画一只猫",
    })
    assert image.status_code == 200, image.text
    assert image.json()["model"] == "img-model"
    assert image.json()["result"]["data"][0]["url"].endswith("image.png")

    video = client.post("/api/v1/generation/video", json={
        "prompt": "猫在跳舞",
    })
    assert video.status_code == 200, video.text
    assert video.json()["model"] == "vid-model"
    assert video.json()["result"]["data"][0]["url"].endswith("video.mp4")
    tested_image = client.post(
        f"/api/v1/admin/model-services/{service_id}/test",
        json={
            "capability": "image",
            "model": "img-model",
            "input": "测试生成一张图片",
        },
    )
    assert tested_image.status_code == 200, tested_image.text
    assert tested_image.json()["ok"] is True
    assert tested_image.json()["capability"] == "image"


def test_decision_runtime_scores_and_filters_candidates(
    env: tuple[TestClient, Path, str],
) -> None:
    client, db, base_url = env
    created = client.post("/api/v1/admin/model-services/decision", json={
        "name": "内部决策模型",
        "kind": "openai_compat",
        "baseUrl": base_url,
        "apiKey": "sk-route",
        "config": {"models": ["router-model"]},
    })
    assert created.status_code == 201, created.text
    service_id = created.json()["item"]["serviceId"]
    saved = client.put("/api/v1/admin/model-services/decision/settings", json={
        "enabled": True,
        "defaultServiceId": service_id,
        "config": {
            "filterSkills": True,
            "filterTools": True,
            "filterMembers": True,
            "threshold": 0.5,
            "toolThreshold": 1,
        },
    })
    assert saved.status_code == 200, saved.text

    scored = client.post("/api/v1/decision/score", json={
        "query": "查询文件",
        "items": [
            {"id": "keep-tool", "name": "fs.read"},
            {"id": "drop-tool", "name": "demo.sleep"},
        ],
    })
    assert scored.status_code == 200, scored.text
    body = scored.json()
    assert body["enabled"] is True
    assert body["scores"]["keep-tool"] == 0.9
    assert body["scores"]["drop-tool"] == 0.1

    from polyopus.domains.models import runtime

    conn = m.connect(db)
    try:
        kept = runtime.filter_decision_candidates(
            conn, "default", query="文件",
            tools=[{"id": "keep-tool"}, {"id": "drop-tool"}],
            skills=[{"id": "keep-skill"}, {"id": "drop-skill"}],
            members=[{"id": "keep-member"}, {"id": "drop-member"}],
        )
    finally:
        conn.close()
    assert kept is not None
    assert kept["tools"] == {"keep-tool"}
    assert kept["skills"] == {"keep-skill"}
    assert kept["members"] == {"keep-member"}

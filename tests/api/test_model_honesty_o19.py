"""O-19: honest model presets, unified decision client and degradation reasons."""

from __future__ import annotations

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
from polyopus.domains.models import runtime
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.telemetry import tracing

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class _Handler(BaseHTTPRequestHandler):
    state: dict[str, Any] = {"posts": []}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            body = {}
        self.state["posts"].append({"path": self.path, "body": body})
        if self.path.endswith("/api/decisions"):
            items = body.get("items") if isinstance(body, dict) else []
            scores = {
                str(item.get("id")): (0.92 if "keep" in str(item.get("id")) else 0.08)
                for item in (items or [])
                if isinstance(item, dict)
            }
            self._json({
                "scores": scores,
                "usage": {"prompt_tokens": 12, "completion_tokens": 2},
            })
            return
        self._json({"ok": True})


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, str]]:
    db = tmp_path / "models-o19.db"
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
        _Handler.state = {"posts": []}
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            yield client, db, base_url
        finally:
            server.shutdown()
            server.server_close()


def _catalog(client: TestClient, family: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/admin/model-services/{family}")
    assert response.status_code == 200, response.text
    return {row["providerKey"]: row for row in response.json()["items"]}


def test_unsupported_presets_flagged_and_rejected(
    env: tuple[TestClient, Path, str],
) -> None:
    client, _db, _base = env
    voice_stt = _catalog(client, "voice_stt")
    assert voice_stt["browser"]["supported"] is False
    assert "前端" in voice_stt["browser"]["unsupportedReason"]
    assert voice_stt["browser"]["enabled"] is False
    assert voice_stt["browser"]["status"] == "unsupported"
    assert voice_stt["browser"]["configured"] is True
    assert voice_stt["tencent_cloud"]["supported"] is False
    assert voice_stt["openai"]["supported"] is True

    voice_tts = _catalog(client, "voice_tts")
    assert voice_tts["browser"]["supported"] is False
    assert voice_tts["edge"]["supported"] is False
    assert voice_tts["tencent_cloud"]["supported"] is False
    assert voice_tts["openai"]["supported"] is True
    assert voice_tts["xiaomi_mimo"]["supported"] is True

    search = _catalog(client, "search")
    assert search["deepseek"]["supported"] is False
    assert search["moonshot"]["supported"] is False
    assert search["yuanbao"]["supported"] is False
    assert search["tavily"]["supported"] is True
    assert search["brave"]["supported"] is True
    assert search["google"]["supported"] is True

    generation = _catalog(client, "generation")
    assert generation["alibaba_model_studio"]["supported"] is False
    assert generation["minimax"]["supported"] is False
    assert generation["volcengine_ark"]["supported"] is True

    # Saving config or choosing an unsupported preset as default is rejected.
    patch = client.patch("/api/v1/admin/model-services/ms_search_deepseek", json={
        "apiKey": "sk-x", "baseUrl": "https://api.deepseek.com/v1",
    })
    assert patch.status_code == 400, patch.text
    assert patch.json()["error"]["details"]["reason"] == "service_unsupported"
    assert patch.json()["error"]["details"]["supported"] is False

    for family, service_id in (
        ("search", "ms_search_deepseek"),
        ("voice_stt", "ms_voice_stt_browser"),
        ("generation", "ms_generation_alibaba_model_studio"),
    ):
        saved = client.put(
            f"/api/v1/admin/model-services/{family}/settings",
            json={"defaultServiceId": service_id},
        )
        assert saved.status_code == 400, saved.text
        assert saved.json()["error"]["details"]["reason"] == "service_unsupported"

    probe = client.post(
        "/api/v1/admin/model-services/ms_voice_stt_browser/test",
        json={"capability": "voice_stt"},
    )
    assert probe.status_code == 200, probe.text
    assert probe.json()["ok"] is False
    assert probe.json()["supported"] is False
    assert "暂不支持" in probe.json()["detail"]


def test_unsupported_runtime_endpoints_raise_explicit_errors(
    env: tuple[TestClient, Path, str],
) -> None:
    _client, db, _base = env
    conn = m.connect(db)
    try:
        with pytest.raises(AppError) as search_exc:
            runtime.web_search(
                conn, "default", "query", service_id="ms_search_deepseek",
            )
        assert search_exc.value.normalized_code() == "CLOUD_PROVIDER_UNSUPPORTED"
        assert search_exc.value.details["supported"] is False
        assert "DeepSeek" in search_exc.value.details["reason"]

        # Legacy default pointing at an unsupported voice preset fails loudly
        # rather than pretending to use browser speech.
        now = 1
        conn.execute(
            "INSERT INTO model_family_settings (tenant_id, family, enabled,"
            " default_service_id, config_json, updated_at)"
            " VALUES ('default', 'voice_stt', 1, 'ms_voice_stt_browser', '{}', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO model_family_settings (tenant_id, family, enabled,"
            " default_service_id, config_json, updated_at)"
            " VALUES ('default', 'voice_tts', 1, 'ms_voice_tts_browser', '{}', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO model_family_settings (tenant_id, family, enabled,"
            " default_service_id, config_json, updated_at)"
            " VALUES ('default', 'generation', 1, 'ms_generation_alibaba_model_studio',"
            " '{}', ?)",
            (now,),
        )
        conn.commit()
        with pytest.raises(AppError) as stt_exc:
            runtime.transcribe_audio(conn, "default", b"audio")
        assert stt_exc.value.normalized_code() == "CLOUD_PROVIDER_UNSUPPORTED"
        assert stt_exc.value.details["supported"] is False

        with pytest.raises(AppError) as tts_exc:
            runtime.synthesize_speech(conn, "default", "你好")
        assert tts_exc.value.normalized_code() == "CLOUD_PROVIDER_UNSUPPORTED"

        with pytest.raises(AppError) as gen_exc:
            runtime.generate_media(conn, "default", "image", "画猫")
        assert gen_exc.value.normalized_code() == "CLOUD_PROVIDER_UNSUPPORTED"
        assert gen_exc.value.details["supported"] is False
    finally:
        conn.close()


def test_decision_direct_decisions_url_is_used_by_runtime_and_probe(
    env: tuple[TestClient, Path, str],
) -> None:
    client, db, base = env
    created = client.post("/api/v1/admin/model-services/decision", json={
        "name": "Direct Decision",
        "kind": "http",
        "baseUrl": f"{base}/api/decisions",
        "apiKey": "sk-direct",
        "config": {"models": ["dec-1"]},
    })
    assert created.status_code == 201, created.text
    service_id = created.json()["item"]["serviceId"]
    saved = client.put("/api/v1/admin/model-services/decision/settings", json={
        "enabled": True,
        "defaultServiceId": service_id,
    })
    assert saved.status_code == 200, saved.text

    scored = client.post("/api/v1/decision/score", json={
        "query": "keep this",
        "items": [
            {"id": "keep-tool", "name": "fs.read"},
            {"id": "drop-tool", "name": "demo.sleep"},
        ],
    })
    assert scored.status_code == 200, scored.text
    body = scored.json()
    assert body["enabled"] is True
    assert body["degraded"] is False
    assert body["degradedReason"] is None
    assert body["mode"] == "decisions"
    assert body["model"] == "dec-1"
    assert body["scores"] == {"keep-tool": 0.92, "drop-tool": 0.08}

    handler = _Handler
    posts = handler.state["posts"]
    assert posts and posts[-1]["path"] == "/api/decisions"
    assert posts[-1]["body"]["model"] == "dec-1"
    assert posts[-1]["body"]["query"] == "keep this"
    assert [item["id"] for item in posts[-1]["body"]["items"]] == [
        "keep-tool", "drop-tool",
    ]
    assert all(post["path"] != "/chat/completions" for post in posts)

    probe = client.post(
        f"/api/v1/admin/model-services/{service_id}/test",
        json={"capability": "decision"},
    )
    assert probe.status_code == 200, probe.text
    assert probe.json()["ok"] is True
    assert probe.json()["mode"] == "decisions"

    # Successful direct call records usage with provider-reported tokens.
    conn = m.connect(db)
    try:
        rows = conn.execute(
            "SELECT source, model, input_tokens, output_tokens"
            " FROM usage_ledger WHERE source = 'decision' ORDER BY id",
        ).fetchall()
        assert rows
        assert rows[-1]["input_tokens"] == 12
        assert rows[-1]["output_tokens"] == 2
    finally:
        conn.close()


def test_decision_degradation_exposes_reason_in_api_trace_and_probe(
    env: tuple[TestClient, Path, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, db, base = env
    created = client.post("/api/v1/admin/model-services/decision", json={
        "name": "Broken Decision",
        "kind": "http",
        "baseUrl": f"{base}/api/decisions",
        "apiKey": "sk-direct",
        "config": {"models": ["dec-1"]},
    })
    assert created.status_code == 201, created.text
    service_id = created.json()["item"]["serviceId"]
    assert client.put("/api/v1/admin/model-services/decision/settings", json={
        "enabled": True,
        "defaultServiceId": service_id,
    }).status_code == 200

    def fail_http(url: str, **kwargs: Any) -> tuple[bytes, str]:
        raise AppError(
            "MODEL_NOT_AVAILABLE",
            details={
                "reason": "connection refused",
                "family": "decision",
                "serviceId": service_id,
            },
        )

    monkeypatch.setattr(runtime, "_http", fail_http)
    exporter = tracing.memory_exporter()
    tracing.configure(exporter=exporter)
    try:
        conn = m.connect(db)
        try:
            diag: dict[str, Any] = {}
            scores = runtime.decision_scores(
                conn, "default",
                [{"id": "keep", "name": "fs.read"}],
                query="fs.read", diagnostics=diag,
            )
            assert scores is not None and "keep" in scores
            assert diag["degraded"] is True
            assert "MODEL_NOT_AVAILABLE" in str(diag["degradedReason"])
            assert "connection refused" in str(diag["degradedReason"])
        finally:
            conn.close()
        spans = [
            span for span in exporter.get_finished_spans()
            if span.name == "model.decision"
        ]
        assert spans
        attrs = spans[-1].attributes
        assert attrs["model.decision.degraded"] is True
        assert "connection refused" in str(
            attrs["model.decision.degraded_reason"],
        )

        scored = client.post("/api/v1/decision/score", json={
            "query": "fs.read",
            "items": [{"id": "keep", "name": "fs.read"}],
        })
        assert scored.status_code == 200, scored.text
        body = scored.json()
        assert body["enabled"] is True
        assert body["degraded"] is True
        assert "MODEL_NOT_AVAILABLE" in body["degradedReason"]
        assert "connection refused" in body["degradedReason"]
        assert "keep" in body["scores"]

        probe = client.post(
            f"/api/v1/admin/model-services/{service_id}/test",
            json={"capability": "decision"},
        )
        assert probe.status_code == 200, probe.text
        assert probe.json()["ok"] is False
        assert probe.json()["degraded"] is True
        assert "降级" in probe.json()["detail"]
        assert "connection refused" in probe.json()["detail"]
    finally:
        tracing.reset()

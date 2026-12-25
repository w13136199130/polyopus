"""G-CHAT-01/02: slash command registry and composer text assist.

covers: T-CHAT-18 T-CHAT-19
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents.models import Resolved
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "assist-pw"


class _StubGateway:
    def __init__(self, text: str) -> None:
        self.text = text
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if self.text:
            yield gt.TextDelta(text=self.text)
        yield gt.FinishDelta(reason="stop")


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "assist.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, workspace_dir=tmp_path / "ws",
        secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as test_client:
        login = test_client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield test_client


def _fake_registry(
    monkeypatch: pytest.MonkeyPatch, gateway: _StubGateway,
) -> None:
    class _Registry:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def resolve(self) -> Resolved:
            return Resolved(
                gateway=gateway, model="stub-model", caps=gt.ModelCaps(),
                provider_id="stub", fake=False,
            )

    monkeypatch.setattr(
        "polyopus.domains.conversations.text_assist.Registry", _Registry,
    )


def test_slash_commands_registry_is_localized_and_complete(
    client: TestClient,
) -> None:
    client.cookies.clear()
    unauth = client.get("/api/v1/slash/commands")
    assert unauth.status_code == 401

    logged = client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    })
    assert logged.status_code == 200, logged.text

    zh = client.get(
        "/api/v1/slash/commands", headers={"Accept-Language": "zh-CN"},
    )
    assert zh.status_code == 200, zh.text
    body = zh.json()
    assert body["locale"] == "zh-CN"
    items = {item["name"]: item for item in body["items"]}
    assert {"new", "plan", "ask", "act", "compact", "export", "help"} <= set(items)
    assert len(items) == len(body["items"])
    for name, item in items.items():
        assert item["usage"] == f"/{name}"
        assert item["title"] and item["description"]
        assert item["action"] in (
            "new_thread", "set_mode", "compact", "export", "help",
        )
        if item["action"] == "set_mode":
            assert item["mode"] in ("act", "ask", "plan")
    assert items["plan"]["mode"] == "plan"
    assert "计划" in items["plan"]["description"]

    en = client.get(
        "/api/v1/slash/commands", headers={"Accept-Language": "en-US"},
    )
    assert en.status_code == 200, en.text
    assert en.json()["locale"] == "en"
    en_items = {item["name"]: item for item in en.json()["items"]}
    assert en_items["help"]["title"] == "Help"
    assert en_items["export"]["description"] == (
        "Download the current conversation as Markdown"
    )

    # Explicit query beats the header; unknown locales fall back to en.
    override = client.get(
        "/api/v1/slash/commands",
        params={"locale": "en"},
        headers={"Accept-Language": "zh-CN"},
    )
    assert override.json()["locale"] == "en"
    fallback = client.get(
        "/api/v1/slash/commands",
        params={"locale": "fr-FR"},
        headers={"Accept-Language": "zh-CN"},
    )
    assert fallback.json()["locale"] == "en"


def test_text_assist_refuses_fake_model(client: TestClient) -> None:
    response = client.post(
        "/api/v1/text-assist", json={"text": "帮我把这段话润色一下"},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_NOT_CONFIGURED"


def test_text_assist_rewrites_with_configured_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _StubGateway("请帮我把这段话润色得更清晰")
    _fake_registry(monkeypatch, gateway)

    response = client.post("/api/v1/text-assist", json={
        "text": "  帮我把这段话润色一下  ",
        "action": "polish",
        "locale": "zh-CN",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {"text": "请帮我把这段话润色得更清晰", "action": "polish"}
    assert len(gateway.requests) == 1
    request = gateway.requests[0]
    assert request.model == "stub-model"
    assert request.messages[0].role == "system"
    assert "不要解释" in request.messages[0].content
    assert "润色" in request.messages[1].content
    assert "帮我把这段话润色一下" in request.messages[1].content
    assert request.messages[1].content.strip().endswith("帮我把这段话润色一下")


def test_text_assist_actions_and_validation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _StubGateway("更短的版本")
    _fake_registry(monkeypatch, gateway)

    shortened = client.post("/api/v1/text-assist", json={
        "text": "这是一段需要精简的输入", "action": "shorten",
    })
    assert shortened.status_code == 200, shortened.text
    assert shortened.json()["action"] == "shorten"
    assert "精简" in gateway.requests[-1].messages[1].content

    invalid_action = client.post("/api/v1/text-assist", json={
        "text": "你好", "action": "rewrite",
    })
    assert invalid_action.status_code == 422

    blank = client.post("/api/v1/text-assist", json={"text": "   "})
    assert blank.status_code == 400
    assert blank.json()["error"]["code"] == "VALIDATION_FAILED"

    too_long = client.post(
        "/api/v1/text-assist", json={"text": "x" * 20_001},
    )
    assert too_long.status_code == 422


def test_text_assist_empty_model_output_is_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_registry(monkeypatch, _StubGateway(""))

    response = client.post("/api/v1/text-assist", json={"text": "你好"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_NOT_AVAILABLE"


def test_text_assist_requires_auth(client: TestClient) -> None:
    client.cookies.clear()
    response = client.post("/api/v1/text-assist", json={"text": "你好"})
    assert response.status_code == 401

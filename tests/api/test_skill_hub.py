"""SkillHub market integration against a local stub origin."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
SLUG = "ops-toolkit"
NAME = "运维排障包"
EXPERT_SLUG = "ops-expert"
EXPERT_NAME = "运维专家"
STATE: dict[str, object] = {}


def _skill_zip() -> bytes:
    buffer = io.BytesIO()
    content = """---
name: 运维排障包
description: 线上排障与发布前检查
metadata:
  octop:
    emoji: 🛠️
    label:
      zh: 运维排障包
      en: Ops Toolkit
    summary:
      zh: 覆盖日志与发布检查
      en: Logs and release checks
---

## 何时使用

线上报错或发布前检查。
"""
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("SKILL.md", content)
        archive.writestr("references/checklist.md", "checklist")
    return buffer.getvalue()


def _metadata_zip() -> bytes:
    extras = "\n".join(f"    field{i}: value{i}" for i in range(24))
    content = f"""---
name: 元数据技能
description: 元数据很多
metadata:
  octop:
    emoji: 🧪
{extras}
---

## 何时使用

测试元数据上限。
"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("SKILL.md", content)
    return buffer.getvalue()


def _entry() -> dict[str, object]:
    return {
        "slug": SLUG,
        "displayName": NAME,
        "summary": "线上排障与发布前检查",
        "version": "1.2.0",
        "author": "SkillHub",
        "tags": ["运维", "排障"],
        "downloads": 1280,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        failure = str(STATE.get("failure") or "")
        if failure == "http500":
            self._send(500, b"boom", "text/plain")
            return
        if failure == "http504":
            self._send(504, b"slow", "text/plain")
            return
        if failure == "bad_json":
            self._send(200, b"{not-json", "application/json")
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/v1/search":
            query = parse_qs(parsed.query).get("q", [""])[0]
            rows = [_entry()] if not query or "运维" in query else []
            self._send(200, json.dumps({"results": rows}).encode(), "application/json")
            return
        if parsed.path.startswith("/api/v1/showcase/"):
            self._send(200, json.dumps({"skills": [_entry()]}).encode(), "application/json")
            return
        if parsed.path == "/api/market/experts":
            item = {
                "slug": EXPERT_SLUG,
                "label": {"zh": EXPERT_NAME, "en": "Ops Expert"},
                "description": {"zh": "负责线上排障", "en": "Ops expert"},
                "content": {"zh": "你是运维专家。", "en": "You are an ops expert."},
                "scene": "ops",
                "skill_slugs": [SLUG],
                "skill_count": 1,
            }
            self._send(
                200,
                json.dumps({
                    "success": True,
                    "data": {"items": [item]},
                }, ensure_ascii=False).encode(),
                "application/json",
            )
            return
        if parsed.path == "/api/v1/download":
            slug = parse_qs(parsed.query).get("slug", [""])[0]
            if slug != SLUG:
                self._send(404, b"missing", "text/plain")
                return
            payload = STATE.get("payload")
            self._send(
                200,
                payload if isinstance(payload, bytes) else _skill_zip(),
                "application/zip",
            )
            return
        self._send(404, b"missing", "text/plain")


@pytest.fixture()
def hub() -> Iterator[str]:
    STATE.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def make_client(tmp_path: Path, origin: str, timeout: float = 2.0) -> TestClient:
    db = tmp_path / "app.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="test-pass")
    conn.close()
    settings = Settings(
        db_path=db,
        workspace_dir=tmp_path / "workspace",
        secret_key="test-secret",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        skill_market_mode="hub",
        skill_market_origin=origin,
        skill_hub_timeout_seconds=timeout,
        skill_hub_download_timeout_seconds=timeout,
        expert_market_origin=origin,
        expert_market_timeout_seconds=timeout,
    )
    return TestClient(create_app(settings))


def login(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "test-pass"},
    )
    assert response.status_code == 200, response.text


def test_hub_search_rankings_install_and_uninstall(
    tmp_path: Path, hub: str,
) -> None:
    with make_client(tmp_path, hub) as client:
        login(client)
        listed = client.get("/api/v1/skill-market?category=recommended")
        assert listed.status_code == 200, listed.text
        assert listed.json()["statsSource"] == "hub"
        entry = listed.json()["items"][0]
        assert entry["entryId"] == f"hub:{SLUG}"
        assert entry["name"] == NAME
        assert entry["source"] == "hub"
        assert entry["skillCount"] == 1
        assert entry["statsSource"] == "hub"
        assert entry["downloads"] == 1280

        trending = client.get("/api/v1/skill-market?category=trending")
        assert trending.status_code == 200, trending.text
        assert trending.json()["statsSource"] == "hub"
        assert trending.json()["items"][0]["trending"] is True

        searched = client.get("/api/v1/skill-market?q=运维")
        assert searched.status_code == 200
        assert [item["entryId"] for item in searched.json()["items"]] == [
            f"hub:{SLUG}",
        ]

        custom_name = "运维排障（市场名）"
        installed = client.post(
            f"/api/v1/skill-market/{quote(f'hub:{SLUG}', safe='')}/install",
            params={"name": custom_name},
        )
        assert installed.status_code == 201, installed.text
        pack = installed.json()
        assert pack["name"] == custom_name
        assert pack["source"] == "market"
        assert pack["skillCount"] == 1

        catalog = {
            item["skillId"]: item
            for item in client.get("/api/v1/skills").json()["items"]
        }
        skill = next(item for item in catalog.values() if item["packId"] == pack["packId"])
        assert skill["source"] == "market"
        assert skill["enabled"] is True
        detail = client.get(f"/api/v1/skills/{skill['skillId']}").json()
        assert detail["content"].startswith("## 何时使用")
        assert "name: 运维排障包" not in detail["content"]
        assert skill["name"] == custom_name
        assert detail["display"]["zh"]["name"] == NAME
        assert detail["emoji"] == "🛠️"

        removed = client.delete(
            f"/api/v1/skill-packs/{pack['packId']}/skills/{skill['skillId']}",
        )
        assert removed.status_code == 200
        packs = client.get("/api/v1/skill-packs").json()["items"]
        assert all(item["packId"] != pack["packId"] for item in packs)


@pytest.mark.parametrize(
    ("failure", "code", "status"),
    [
        ("http500", "SKILL_HUB_UPSTREAM_FAILED", 502),
        ("http504", "SKILL_HUB_TIMEOUT", 504),
        ("bad_json", "SKILL_HUB_UPSTREAM_FAILED", 502),
    ],
)
def test_hub_catalog_errors_do_not_fall_back(
    tmp_path: Path, hub: str, failure: str, code: str, status: int,
) -> None:
    STATE["failure"] = failure
    with make_client(tmp_path, hub) as client:
        login(client)
        response = client.get("/api/v1/skill-market?category=recommended")
        assert response.status_code == status
        assert response.json()["error"]["code"] == code


def test_hub_package_with_many_metadata_fields_installs(
    tmp_path: Path, hub: str,
) -> None:
    STATE["payload"] = _metadata_zip()
    with make_client(tmp_path, hub) as client:
        login(client)
        response = client.post(
            f"/api/v1/skill-market/{quote(f'hub:{SLUG}', safe='')}/install",
            params={"name": "元数据技能"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["name"] == "元数据技能"


def test_hub_invalid_package_rolls_back(tmp_path: Path, hub: str) -> None:
    STATE["payload"] = b"not a zip"
    with make_client(tmp_path, hub) as client:
        login(client)
        response = client.post(
            f"/api/v1/skill-market/{quote(f'hub:{SLUG}', safe='')}/install",
        )
        assert response.status_code == 502
        assert response.json()["error"]["code"] == "SKILL_HUB_PACKAGE_INVALID"
        assert client.get("/api/v1/skill-packs").json()["items"] == []


def test_hub_unreachable_is_not_replaced_by_local_catalog(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    server.server_close()
    with make_client(tmp_path, f"http://127.0.0.1:{port}") as client:
        login(client)
        response = client.get("/api/v1/skill-market?category=recommended")
        assert response.status_code in {502, 504}
        assert response.json()["error"]["code"] in {
            "SKILL_HUB_UPSTREAM_FAILED", "SKILL_HUB_TIMEOUT",
        }


def test_expert_market_import_creates_pack(tmp_path: Path, hub: str) -> None:
    with make_client(tmp_path, hub) as client:
        login(client)
        listed = client.get("/api/v1/expert-market")
        assert listed.status_code == 200, listed.text
        entry = listed.json()["items"][0]
        assert entry["slug"] == EXPERT_SLUG
        assert entry["name"] == EXPERT_NAME
        assert entry["skillSlugs"] == [SLUG]

        imported = client.post(f"/api/v1/expert-market/{EXPERT_SLUG}/import")
        assert imported.status_code == 201, imported.text
        pack = imported.json()
        assert pack["name"] == EXPERT_NAME
        assert pack["skillCount"] == 1
        skills = client.get(
            f"/api/v1/skill-packs/{pack['packId']}/skills",
        ).json()["items"]
        assert skills[0]["name"] == NAME
        assert skills[0]["source"] == "expert"

        assert client.delete(
            f"/api/v1/skill-packs/{pack['packId']}",
        ).status_code == 200


def test_expert_market_error_is_surfaced(tmp_path: Path, hub: str) -> None:
    STATE["failure"] = "http500"
    with make_client(tmp_path, hub) as client:
        login(client)
        response = client.get("/api/v1/expert-market")
        assert response.status_code == 502
        assert response.json()["error"]["code"] == "EXPERT_MARKET_FAILED"


def test_expert_market_install_creates_and_uninstalls_agent(
    tmp_path: Path, hub: str,
) -> None:
    with make_client(tmp_path, hub) as client:
        login(client)
        installed = client.post(f"/api/v1/expert-market/{EXPERT_SLUG}/install")
        assert installed.status_code == 201, installed.text
        result = installed.json()
        assert result["name"] == EXPERT_NAME

        agents = client.get("/api/v1/agents").json()["items"]
        agent = next(item for item in agents if item["agentId"] == result["agentId"])
        assert agent["market"]["source"] == "expert-market"
        assert agent["market"]["packId"] == result["packId"]
        bound = client.get(
            f"/api/v1/agents/{result['agentId']}/skills",
        ).json()["items"]
        assert [item["name"] for item in bound] == [NAME]

        removed = client.delete(
            f"/api/v1/expert-market/installations/{result['agentId']}",
        )
        assert removed.status_code == 200, removed.text
        agents = client.get("/api/v1/agents").json()["items"]
        assert all(item["agentId"] != result["agentId"] for item in agents)
        packs = client.get("/api/v1/skill-packs").json()["items"]
        assert all(item["packId"] != result["packId"] for item in packs)


def test_hub_install_targets_an_expert(tmp_path: Path, hub: str) -> None:
    with make_client(tmp_path, hub) as client:
        login(client)
        agent = client.post("/api/v1/agents", json={"name": "目标专家"}).json()
        installed = client.post(
            f"/api/v1/skill-market/{quote(f'hub:{SLUG}', safe='')}/install",
            params={"name": "目标技能", "agent_id": agent["agentId"]},
        )
        assert installed.status_code == 201, installed.text
        bound = client.get(
            f"/api/v1/agents/{agent['agentId']}/skills",
        ).json()["items"]
        assert [item["name"] for item in bound] == ["目标技能"]
        snapshot = client.get(
            f"/api/v1/agents/{agent['agentId']}/versions/1",
        ).json()
        assert any(path.endswith("/SKILL.md") for path in snapshot["files"])

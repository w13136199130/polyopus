"""P0-06: webhook signature v2/legacy dual verification and replay window."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.intake import service as intake
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, dict]]:
    db = tmp_path / "cb.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "p"})
        source = client.post("/api/v1/sources", json={
            "name": "cb", "allow_actors": ["alice"],
            "explicit_patterns": ["/polyopus"],
        }).json()
        yield client, source


def _payload() -> dict:
    return {
        "external_id": "cb-1",
        "thread_key": "cb:main",
        "actor": {"id": "alice", "kind": "user"},
        "text": "/polyopus ping",
    }


def test_v2_signature_accepts_and_rejects_stale_or_wrong(
    env: tuple[TestClient, dict],
) -> None:
    client, source = env
    url = f"/api/v1/webhooks/{source['sourceId']}"
    secret = str(source["secret"])
    payload = _payload()
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    now = str(int(time.time()))
    sig = intake.sign_v2(secret, now, raw)
    ok = client.post(
        url, content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Signature-V2": sig, "X-Timestamp": now,
        },
    )
    assert ok.status_code == 202, ok.text

    stale = client.post(
        url, content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Signature-V2": intake.sign_v2(secret, str(int(time.time()) - 600), raw),
            "X-Timestamp": str(int(time.time()) - 600),
        },
    )
    assert stale.status_code == 401

    wrong = client.post(
        url, content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Signature-V2": "deadbeef", "X-Timestamp": now,
        },
    )
    assert wrong.status_code == 401


def test_legacy_canonical_signature_still_supported(
    env: tuple[TestClient, dict],
) -> None:
    client, source = env
    secret = str(source["secret"])
    payload = _payload()
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    sig = hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
    response = client.post(
        f"/api/v1/webhooks/{source['sourceId']}", json=payload,
        headers={"X-Signature": sig},
    )
    assert response.status_code == 202, response.text

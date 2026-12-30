"""P0-08: non-blocking upload post-processing, retry visibility and dedupe."""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.api.routers import attachments_api
from polyopus.config import Settings
from polyopus.domains.reports import service as report_service
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
REPORT_SAMPLE = "六横高速洪评报告\n本工程为跨河桥梁工程，阻水比 6.2%。\\n"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, Settings]]:
    db = tmp_path / "p008.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        assert login.status_code == 200, login.text
        yield client, db, settings


def _upload(
    client: TestClient, *, name: str = "洪评报告.md", text: str = REPORT_SAMPLE,
    thread_id: str | None = None,
):
    data = {}
    if thread_id:
        data["threadId"] = thread_id
    response = client.post(
        "/api/v1/attachments",
        files={"file": (name, text.encode("utf-8"), "text/markdown")},
        data=data,
    )
    return response


def _thread(client: TestClient) -> str:
    response = client.post("/api/v1/threads", json={"title": "上传测试"})
    assert response.status_code == 201, response.text
    return str(response.json()["threadId"])


def test_upload_postprocess_runs_off_the_event_loop(
    env: tuple[TestClient, Path, Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _db, _settings = env
    observer = TestClient(client.app)
    warm = observer.get("/healthz")
    assert warm.status_code == 200
    started = threading.Event()
    release = threading.Event()
    original = attachments_api._create_and_postprocess

    def blocked(*args: object, **kwargs: object):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(attachments_api, "_create_and_postprocess", blocked)
    result: list[int] = []

    def upload() -> None:
        result.append(_upload(client).status_code)

    worker = threading.Thread(target=upload)
    worker.start()
    assert started.wait(timeout=5)
    started_at = time.monotonic()
    health = observer.get("/healthz")
    elapsed = time.monotonic() - started_at
    assert health.status_code == 200
    assert elapsed < 0.25, f"event loop was blocked for {elapsed:.3f}s"
    release.set()
    worker.join(timeout=20)
    assert not worker.is_alive()
    assert result == [200]
    observer.close()


def test_mirror_and_report_errors_are_visible_and_retry_recovers(
    env: tuple[TestClient, Path, Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _db, _settings = env
    thread_id = _thread(client)
    fail_mirror = {"value": True}
    fail_report = {"value": True}

    def maybe_fail_mirror(*args: object, **kwargs: object) -> str:
        if fail_mirror["value"]:
            raise AppError("DISK_FULL", "workspace mirror disk full")
        return original_mirror(*args, **kwargs)  # type: ignore[arg-type]

    def maybe_fail_report(*args: object, **kwargs: object) -> dict[str, object]:
        if fail_report["value"]:
            raise AppError("REPORT_STORE_FAILED", "report store failed")
        return original_report(*args, **kwargs)  # type: ignore[arg-type]

    original_mirror = attachments_api._mirror_to_workspace
    original_report = report_service.upload_report
    monkeypatch.setattr(attachments_api, "_mirror_to_workspace", maybe_fail_mirror)
    monkeypatch.setattr(report_service, "upload_report", maybe_fail_report)

    failed = _upload(client, thread_id=thread_id)
    assert failed.status_code == 200, failed.text
    body = failed.json()
    assert "DISK_FULL" in str(body.get("workspaceError") or "")
    assert "REPORT_STORE_FAILED" in str(body.get("reportError") or "")
    assert not body.get("reportId")
    original = client.get(body["url"])
    assert original.status_code == 200
    assert original.content == REPORT_SAMPLE.encode("utf-8")

    fail_mirror["value"] = False
    fail_report["value"] = False
    retried = client.post(
        f"/api/v1/attachments/{body['id']}/retry",
        json={
            "threadId": thread_id,
            "autoExtract": False,
            "mode": "act",
        },
    )
    assert retried.status_code == 200, retried.text
    recovered = retried.json()
    assert not recovered.get("workspaceError")
    assert not recovered.get("reportError")
    assert recovered.get("workspacePath", "").startswith("uploads/")
    assert recovered.get("reportId", "").startswith("rp_")
    assert recovered.get("retried") is True
    assert client.get(body["url"]).content == REPORT_SAMPLE.encode("utf-8")


def test_duplicate_upload_reuses_attachment_report_and_workspace_file(
    env: tuple[TestClient, Path, Settings],
) -> None:
    client, db, settings = env
    thread_id = _thread(client)
    first = _upload(client, thread_id=thread_id).json()
    second = _upload(client, thread_id=thread_id).json()
    assert second["attachmentId"] == first["attachmentId"]
    assert second["deduplicated"] is True
    assert second["workspacePath"] == first["workspacePath"]
    assert second["reportId"] == first["reportId"]
    assert second["reportStatus"] == "detected"
    conn = m.connect(db)
    try:
        attachments = conn.execute(
            "SELECT COUNT(*) FROM attachments WHERE tenant_id = ? AND sha256 = ?",
            (TENANT, first["sha256"]),
        ).fetchone()
        assert attachments is not None and int(attachments[0]) == 1
        reports = conn.execute(
            "SELECT COUNT(*) FROM report_documents"
            " WHERE tenant_id = ? AND attachment_id = ?",
            (TENANT, first["attachmentId"]),
        ).fetchone()
        assert reports is not None and int(reports[0]) == 1
    finally:
        conn.close()
    mirrored = list(
        Path(settings.workspace_dir).rglob(f"*{first['sha256'][:16]}*")
    )
    assert len(mirrored) == 1


def test_json_upload_memory_bound_rejects_large_payload(
    env: tuple[TestClient, Path, Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _db, _settings = env
    monkeypatch.setattr(attachments_api, "_JSON_UPLOAD_MAX_BYTES", 1024)
    payload = base64.b64encode(b"x" * 4096).decode("ascii")
    response = client.post(
        "/api/v1/attachments",
        json={
            "name": "large.txt", "mime": "text/plain",
            "contentBase64": payload,
        },
    )
    assert response.status_code == 413, response.text
    error = response.json()["error"]
    assert error["code"] == "ATTACHMENT_TOO_LARGE"
    assert error["details"]["limit"] == 1024
    assert error["details"]["reason"] == "json_memory_bound"

"""O-23: connector catalog honesty and credential-only fallback."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from polyopus.domains.connectors import catalog, tool_catalog
from polyopus.domains.connectors import service as connectors
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path):
    c = m.connect(tmp_path / "o23.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def test_builtin_catalog_only_advertises_executable_capabilities(
    conn: sqlite3.Connection,
) -> None:
    items = {row["kind"]: row for row in catalog.list_catalog(conn)}
    assert {"github", "feishu", "imap", "webhook", "mcp"} <= set(items)
    for kind in ("github", "feishu", "imap"):
        assert items[kind]["executionSupported"] is True
        assert items[kind]["toolExecutionSupported"] is True
        assert items[kind]["executionReady"] is True
        assert items[kind]["credentialOnly"] is False
        assert items[kind]["probeMode"] == "remote_probe"
        assert items[kind]["capability"] == "connector_tools"
    assert items["webhook"]["probeMode"] == "local_validation"
    assert items["mcp"]["capability"] == "mcp_tools"


def test_unknown_credential_only_kind_is_flagged_and_never_called(
    conn: sqlite3.Connection,
) -> None:
    conn.execute(
        "INSERT INTO connector_catalog (catalog_id, kind, name, auth_kind,"
        " config_json) VALUES ('legacy', 'legacy', 'Legacy Credential',"
        " 'token', ?)",
        (json.dumps({"category": "custom"}),),
    )
    conn.commit()
    row = next(item for item in catalog.list_catalog(conn) if item["kind"] == "legacy")
    assert row["credentialOnly"] is True
    assert row["executionSupported"] is False
    assert row["executionReady"] is False
    assert row["toolExecutionSupported"] is False

    created = connectors.create_instance(
        conn, tenant_id="default", owner_id="u", kind="legacy",
        display_name="旧凭证", config={"token": "secret"},
        secret_key="s",
    )
    assert created["credentialOnly"] is True
    assert created["executionSupported"] is False
    assert created["executionReady"] is False
    instance_id = str(created["instanceId"])

    probed = connectors.probe(
        conn, tenant_id="default", instance_id=instance_id, secret_key="s",
        actor_id="u",
    )
    assert probed["mode"] == "local_validation"
    assert probed["remoteChecked"] is False
    assert probed["executionSupported"] is False
    assert "仅保存凭证" in probed["message"]

    with pytest.raises(AppError) as exc:
        tool_catalog.discover_instance(
            conn, tenant_id="default", instance_id=instance_id,
            secret_key="s", actor_id="u",
        )
    assert exc.value.normalized_code() == "VALIDATION_FAILED"
    assert exc.value.details["reason"] == "execution_not_supported"

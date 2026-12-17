"""V1-04: user CRUD, role assignment, invites, last-admin protection."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "admin.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(db_path=db, secret_key="s", access_ttl_seconds=3600,
                        session_ttl_seconds=86400, embedded_worker=False)
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client


def test_admin_user_crud_and_roles(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    users = client.get("/api/v1/users").json()["items"]
    admin = next(u for u in users if u["username"] == "admin")
    assert admin["roles"] == ["admin"]

    created = client.post("/api/v1/users", json={
        "username": "bob", "display_name": "Bob", "password": "bob-password",
        "email": "bob@example.com", "roles": ["member"],
    })
    assert created.status_code == 201, created.text
    bob_id = created.json()["userId"]
    assert created.json()["role"] == "member"
    assert created.json()["email"] == "bob@example.com"
    audit_rows = client.get("/api/v1/admin/audit",
                            params={"action": "user.create"}).json()["items"]
    assert any(row["resourceId"] == bob_id for row in audit_rows)

    updated = client.patch(f"/api/v1/users/{bob_id}", json={"roles": ["auditor"]})
    assert updated.status_code == 200, updated.text
    assert updated.json()["role"] == "auditor"

    # Last admin cannot be demoted or deleted.
    me = next(u for u in client.get("/api/v1/users").json()["items"]
              if u["username"] == "admin")
    denied = client.patch(f"/api/v1/users/{me['userId']}", json={"roles": ["member"]})
    assert denied.status_code == 409
    assert denied.json()["error"]["details"]["reason"] == "last_admin"
    assert client.delete(f"/api/v1/users/{me['userId']}").status_code == 409

    roles = client.get("/api/v1/roles").json()["items"]
    assert {r["name"] for r in roles} == {"admin", "member", "auditor"}
    assert client.delete(f"/api/v1/users/{bob_id}").status_code == 200


def test_invite_create_preview_accept_and_reuse(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = client.post("/api/v1/invites", json={
        "email": "carol@example.com", "role": "member",
        "expiresInHours": 24,
    })
    assert created.status_code == 201, created.text
    invite = created.json()
    token = invite["token"]

    preview = client.get(f"/api/v1/invites/{token}")
    assert preview.status_code == 200
    assert preview.json()["email"] == "carol@example.com"

    accepted = client.post("/api/v1/invites/accept", json={
        "token": token, "password": "carol-password", "displayName": "Carol",
    })
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["user"]["username"] == "carol"

    reused = client.post("/api/v1/invites/accept", json={
        "token": token, "password": "carol-password",
    })
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "INVITE_USED"

    # Accept logged Carol in; go back to the admin session for management.
    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200
    second = client.post("/api/v1/invites", json={
        "email": "dave@example.com", "role": "member",
    })
    assert second.status_code == 201, second.text
    revoked = second.json()
    assert client.delete(f"/api/v1/invites/{revoked['inviteId']}").status_code == 200
    assert client.get(f"/api/v1/invites/{revoked['token']}").status_code == 400


def test_auditor_can_read_users_but_not_write(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = client.post("/api/v1/users", json={
        "username": "eve", "password": "eve-password", "roles": ["auditor"],
    })
    assert created.status_code == 201
    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login", json={
        "username": "eve", "password": "eve-password",
    })
    assert login.status_code == 200, login.text
    assert client.get("/api/v1/users").status_code == 200
    assert client.post("/api/v1/users", json={
        "username": "nope", "password": "nope-password", "roles": ["member"],
    }).status_code == 403
    assert client.get("/api/v1/invites").status_code == 200


def test_user_profile_fields_avatar_email_and_last_login(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    created = client.post("/api/v1/users", json={
        "username": "frank", "displayName": "Frank", "password": "frank-password",
        "email": "frank@example.com", "roles": ["member"], "avatar": "emoji:🧑‍💻",
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["displayName"] == "Frank"
    assert body["avatarEmoji"] == "🧑‍💻"
    assert body["hasPassword"] is True
    assert body["mfaEnabled"] is False
    assert body["agentCount"] == 0

    # One agent owned by Frank is counted; a soft-deleted one is not.
    conn = m.connect(db)
    now = 1_700_000_000
    for agent_id, deleted in (("ag_frank_1", None), ("ag_frank_2", now)):
        conn.execute(
            "INSERT INTO agents (tenant_id, agent_id, name, created_by,"
            " created_at, updated_at, deleted_at) VALUES ('default', ?, ?, ?, ?, ?, ?)",
            (agent_id, agent_id, body["userId"], now, now, deleted),
        )
    conn.commit()
    conn.close()

    updated = client.patch(f"/api/v1/users/{body['userId']}", json={
        "email": "frank2@example.com", "avatar": "emoji:🧑‍🚀",
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["email"] == "frank2@example.com"
    assert updated.json()["avatarEmoji"] == "🧑‍🚀"
    assert updated.json()["agentCount"] == 1

    # Uploaded avatars are stored as small data URLs and returned separately
    # from the emoji preset field.
    tiny_png = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    )
    uploaded = client.patch(f"/api/v1/users/{body['userId']}", json={
        "avatar": tiny_png,
    })
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["avatarDataUrl"] == tiny_png
    assert uploaded.json()["avatarEmoji"] is None

    # Invalid avatar payloads are rejected instead of silently dropped.
    bad = client.patch(f"/api/v1/users/{body['userId']}", json={
        "avatar": "data:text/plain;base64,AAAA",
    })
    assert bad.status_code == 400

    # Login updates last_login_at (previously always null).
    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200
    admin = next(u for u in client.get("/api/v1/users").json()["items"]
                 if u["username"] == "admin")
    assert isinstance(admin["lastLoginAt"], int)


def test_reset_password_returns_temp_and_revokes_sessions(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = client.post("/api/v1/users", json={
        "username": "grace", "password": "grace-password", "roles": ["member"],
    })
    assert created.status_code == 201
    user_id = created.json()["userId"]

    reset = client.post(f"/api/v1/users/{user_id}/reset-password")
    assert reset.status_code == 200, reset.text
    temporary = reset.json()["temporaryPassword"]
    assert temporary and temporary != "grace-password"

    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "grace", "password": "grace-password",
    }).status_code == 401
    assert client.post("/api/v1/auth/login", json={
        "username": "grace", "password": temporary,
    }).status_code == 200


def test_custom_role_crud_and_permission_effect(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    created = client.post("/api/v1/roles", json={
        "name": "客服", "description": "只读工单与对话",
        "permissions": ["chat:read", "ticket:read"],
    })
    assert created.status_code == 201, created.text
    role = created.json()
    assert role["builtin"] is False
    assert role["userCount"] == 0
    assert set(role["permissions"]) == {"chat:read", "ticket:read"}

    catalog = client.get("/api/v1/roles").json()["catalog"]
    assert "user:write" in catalog and "*" not in catalog

    patched = client.patch(f"/api/v1/roles/{role['id']}", json={
        "permissions": ["chat:read", "ticket:read", "usage:read"],
    })
    assert patched.status_code == 200, patched.text
    assert "usage:read" in patched.json()["permissions"]

    user = client.post("/api/v1/users", json={
        "username": "helen", "password": "helen-password", "roles": ["客服"],
    })
    assert user.status_code == 201, user.text
    user_id = user.json()["userId"]
    roles = client.get("/api/v1/roles").json()["items"]
    custom = next(r for r in roles if r["name"] == "客服")
    assert custom["userCount"] == 1

    # Assigned custom roles cannot be deleted.
    blocked = client.delete(f"/api/v1/roles/{role['id']}")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["details"]["reason"] == "role_in_use"

    # Builtin roles can be edited (except the admin permission set) but not
    # deleted or renamed.
    admin_role = next(r for r in roles if r["name"] == "admin")
    assert client.patch(f"/api/v1/roles/{admin_role['id']}", json={
        "description": "系统管理员",
    }).status_code == 200
    assert client.patch(f"/api/v1/roles/{admin_role['id']}", json={
        "name": "root",
    }).status_code == 409
    assert client.patch(f"/api/v1/roles/{admin_role['id']}", json={
        "permissions": ["chat:read"],
    }).status_code == 409
    assert client.delete(f"/api/v1/roles/{admin_role['id']}").status_code == 409

    member_role = next(r for r in roles if r["name"] == "member")
    edited_member = client.patch(f"/api/v1/roles/{member_role['id']}", json={
        "description": "普通成员（已调整）",
        "permissions": ["chat:read", "usage:read"],
    })
    assert edited_member.status_code == 200, edited_member.text
    assert set(edited_member.json()["permissions"]) == {"chat:read", "usage:read"}
    assert client.delete(f"/api/v1/roles/{member_role['id']}").status_code == 409

    member_user = client.post("/api/v1/users", json={
        "username": "pam", "password": "pam-password", "roles": ["member"],
    })
    assert member_user.status_code == 201
    client.post("/api/v1/auth/logout")
    member_login = client.post("/api/v1/auth/login", json={
        "username": "pam", "password": "pam-password",
    })
    assert member_login.status_code == 200
    assert set(member_login.json()["user"]["permissions"]) == {
        "chat:read", "usage:read",
    }
    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200

    # The custom role's permissions are effective for its member.
    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login", json={
        "username": "helen", "password": "helen-password",
    })
    assert login.status_code == 200, login.text
    assert set(login.json()["user"]["permissions"]) == {
        "chat:read", "ticket:read", "usage:read",
    }
    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200

    assert client.delete(f"/api/v1/users/{user_id}").status_code == 200
    assert client.delete(f"/api/v1/roles/{role['id']}").status_code == 200

    unknown = client.post("/api/v1/roles", json={
        "name": "坏角色", "permissions": ["nope:write"],
    })
    assert unknown.status_code == 400


def test_per_user_permission_override(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = client.post("/api/v1/users", json={
        "username": "ivy", "password": "ivy-password", "roles": ["member"],
        "permissions": ["chat:read", "ticket:read"],
    })
    assert created.status_code == 201, created.text
    user_id = created.json()["userId"]
    assert set(created.json()["permissionsOverride"]) == {"chat:read", "ticket:read"}

    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login", json={
        "username": "ivy", "password": "ivy-password",
    })
    assert login.status_code == 200, login.text
    assert set(login.json()["user"]["permissions"]) == {"chat:read", "ticket:read"}
    assert client.get("/api/v1/agents").status_code == 403

    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200

    patched = client.patch(f"/api/v1/users/{user_id}", json={
        "permissions": ["chat:read", "ticket:read", "usage:read"],
    })
    assert patched.status_code == 200, patched.text
    assert "usage:read" in patched.json()["permissionsOverride"]

    # A write permission implies the matching menu read permission.
    implied = client.patch(f"/api/v1/users/{user_id}", json={
        "permissions": ["chat:write"],
    })
    assert implied.status_code == 200, implied.text
    assert set(implied.json()["permissionsOverride"]) == {
        "chat:write", "chat:read",
    }

    # Changing only the role clears the pinned snapshot back to role defaults.
    reset = client.patch(f"/api/v1/users/{user_id}", json={"roles": ["member"]})
    assert reset.status_code == 200, reset.text
    assert reset.json()["permissionsOverride"] is None


def test_max_agents_limit_is_enforced(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    created = client.post("/api/v1/users", json={
        "username": "jack", "password": "jack-password", "roles": ["member"],
        "maxAgents": 1,
    })
    assert created.status_code == 201, created.text
    assert created.json()["maxAgents"] == 1

    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "jack", "password": "jack-password",
    }).status_code == 200
    first = client.post("/api/v1/agents", json={"name": "唯一专家"})
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/agents", json={"name": "第二个专家"})
    assert second.status_code == 409
    assert second.json()["error"]["details"]["reason"] == "agent_limit_reached"

    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200
    cleared = client.patch(f"/api/v1/users/{created.json()['userId']}", json={
        "maxAgents": 0,
    })
    assert cleared.status_code == 200
    assert cleared.json()["maxAgents"] is None


def test_user_csv_import_and_batch_actions(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    csv_text = (
        "username,display_name,role,email\n"
        "imported,Imported User,member,imported@example.com\n"
        "admin,Admin,admin,admin@example.com\n"
        "bad,Bad,nope,bad@example.com\n"
    )
    encoded = base64.b64encode(csv_text.encode("utf-8")).decode("ascii")

    dry = client.post("/api/v1/users/import", json={
        "csvBase64": encoded, "dryRun": True,
    })
    assert dry.status_code == 200, dry.text
    body = dry.json()
    assert body["dryRun"] is True
    assert body["created"] == 1
    assert body["skipped"] == 1
    assert len(body["failed"]) == 1
    assert [row["verdict"] for row in body["rows"]] == ["create", "skip", "fail"]
    assert all(not row.get("temporaryPassword") for row in body["rows"])

    real = client.post("/api/v1/users/import", json={
        "csvBase64": encoded, "dryRun": False,
    })
    assert real.status_code == 200, real.text
    result = real.json()
    assert result["dryRun"] is False
    assert result["created"] == 1
    assert result["skipped"] == 1
    row = next(item for item in result["rows"] if item["verdict"] == "create")
    assert row["userId"]
    temporary = row["temporaryPassword"]
    assert temporary
    user_id = row["userId"]

    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login", json={
        "username": "imported", "password": temporary,
    })
    assert login.status_code == 200, login.text
    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200

    disabled = client.post("/api/v1/users/batch", json={
        "userIds": [user_id], "action": "disable",
    })
    assert disabled.status_code == 200, disabled.text
    assert disabled.json() == {"ok": 1, "failed": []}
    enabled = client.post("/api/v1/users/batch", json={
        "userIds": [user_id], "action": "enable",
    })
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["ok"] == 1
    deleted = client.post("/api/v1/users/batch", json={
        "userIds": [user_id], "action": "delete",
    })
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["ok"] == 1

    roles = client.get("/api/v1/roles").json()["items"]
    detail = client.get(f"/api/v1/roles/{roles[0]['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == roles[0]["id"]


def test_default_expert_must_be_published_and_visible(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    now = 1_700_000_000
    conn = m.connect(db)
    for agent_id, status, visibility, name in (
        ("ag_public", "published", "all", "公开专家"),
        ("ag_draft", "draft", "all", "草稿专家"),
        ("ag_private", "published", "private", "私有专家"),
    ):
        conn.execute(
            "INSERT INTO agents (tenant_id, agent_id, name, status, visibility,"
            " created_by, created_at, updated_at) VALUES ('default', ?, ?, ?, ?,"
            " 'us_other', ?, ?)",
            (agent_id, name, status, visibility, now, now),
        )
    conn.commit()
    conn.close()

    created = client.post("/api/v1/users", json={
        "username": "kate", "password": "kate-password", "roles": ["member"],
        "defaultAgentId": "ag_public",
    })
    assert created.status_code == 201, created.text
    assert created.json()["defaultAgentId"] == "ag_public"

    for agent_id, reason in (
        ("ag_draft", "not_published"),
        ("ag_private", "not_visible"),
    ):
        bad = client.post("/api/v1/users", json={
            "username": f"bad-{agent_id}", "password": "bad-password-1",
            "roles": ["member"], "defaultAgentId": agent_id,
        })
        assert bad.status_code == 400, bad.text
        assert bad.json()["error"]["details"]["defaultAgentId"] == reason

    # The user's session carries the default expert for the chat page.
    client.post("/api/v1/auth/logout")
    login = client.post("/api/v1/auth/login", json={
        "username": "kate", "password": "kate-password",
    })
    assert login.status_code == 200, login.text
    assert login.json()["user"]["defaultAgentId"] == "ag_public"
    me = client.get("/api/v1/auth/me")
    assert me.json()["user"]["defaultAgentId"] == "ag_public"

    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    }).status_code == 200
    cleared = client.patch(f"/api/v1/users/{created.json()['userId']}", json={
        "defaultAgentId": "",
    })
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["defaultAgentId"] is None


"""Auth endpoints: login / refresh / reauth / MFA / me / logout (V1-03)."""

from __future__ import annotations

import json
import time
from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request, Response
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import (
    COOKIE_NAME,
    REFRESH_COOKIE,
    current_session,
    current_user,
    get_db,
    require_step_up,
)
from polyopus.config import is_dev_env
from polyopus.domains.agents.persona import MBTI_TYPES
from polyopus.domains.identity import lockout, mfa, rbac
from polyopus.domains.identity.service import (
    Session,
    User,
    authenticate,
    create_session,
    mark_step_up,
    revoke_session,
    rotate_session,
)
from polyopus.platform.errors import AppError
from polyopus.platform.security import tokens
from polyopus.platform.security.csrf import (
    CSRF_COOKIE,
    CSRF_MAX_AGE,
    new_csrf_token,
)

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)
    tenant: str | None = Field(default=None, max_length=64)
    mfa_code: str | None = Field(
        default=None, validation_alias=AliasChoices("mfa_code", "mfaCode")
    )


class RefreshBody(BaseModel):
    refresh_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("refresh_token", "refreshToken"),
    )


class UpdateMeBody(BaseModel):
    display_name: str | None = Field(
        default=None, min_length=1, max_length=64,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    notification_prefs: dict[str, bool] | None = Field(
        default=None,
        validation_alias=AliasChoices("notificationPrefs", "notification_prefs"),
    )


class ReauthBody(BaseModel):
    password: str = Field(min_length=1)
    mfa_code: str | None = Field(
        default=None, validation_alias=AliasChoices("mfa_code", "mfaCode")
    )


class MfaCodeBody(BaseModel):
    code: str = Field(min_length=4, max_length=32)


def _user_payload(user: User) -> dict[str, object]:
    return {
        "userId": user.user_id,
        "tenantId": user.tenant_id,
        "username": user.username,
        "displayName": user.display_name,
        "isOwner": user.is_owner,
        "roles": list(user.roles),
        "permissions": list(user.permissions),
        "notificationPrefs": user.preferences.get("notifications", {}),
        "mbti": user.preferences.get("mbti"),
        "defaultAgentId": user.default_agent_id,
    }


def _cookie_secure(request: Request) -> bool:
    settings = request.app.state.settings
    return bool(settings.tls_enabled) or not is_dev_env(settings.env)


def _set_cookies(
    response: Response, *, access: str, refresh: str, access_ttl: int,
    csrf: str, refresh_ttl: int, secure: bool = False,
) -> None:
    response.set_cookie(
        COOKIE_NAME, access, httponly=True, samesite="lax", max_age=access_ttl,
        secure=secure,
    )
    response.set_cookie(
        REFRESH_COOKIE, refresh, httponly=True, samesite="lax",
        max_age=refresh_ttl, path="/api/v1/auth", secure=secure,
    )
    # Double-submit token: readable by the SPA, echoed in X-CSRF-Token.
    response.set_cookie(
        CSRF_COOKIE, csrf, httponly=False, samesite="lax",
        max_age=CSRF_MAX_AGE, path="/", secure=secure,
    )


def _issue_access(request: Request, session_id: str, user: User) -> str:
    settings = request.app.state.settings
    return tokens.issue(
        settings.secret_key,
        {"sid": session_id, "uid": user.user_id, "tid": user.tenant_id},
        settings.access_ttl_seconds,
    )


def _check_login_lockout(
    conn: Connection, tenant: str, username: str,
) -> None:
    remaining = lockout.retry_after(
        conn, tenant_id=tenant, username=username,
    )
    if remaining > 0:
        from polyopus.platform.observability import metrics

        metrics.rate_limited("login_lockout")
        raise AppError(
            "LOGIN_LOCKED",
            details={"retryAfter": remaining},
            retry_after=remaining,
        )


def _require_mfa(
    conn: Connection, user: User, code: str | None, *, secret_key: str = "",
) -> None:
    if not mfa.is_enabled(conn, user):
        return
    if not code or not mfa.verify_code(conn, user, code, secret_key=secret_key):
        raise AppError("AUTH_FAILED", details={"mfaRequired": True})


def _login_subject(
    conn: Connection, body: LoginBody, settings: object,
) -> User:
    tenant = body.tenant or "default"
    _check_login_lockout(conn, tenant, body.username)
    try:
        user = rbac.with_permissions(
            conn,
            authenticate(
                conn, body.username, body.password,
                tenant_id=tenant,
            ),
        )
    except AppError as exc:
        if exc.code == "AUTH_FAILED":
            lockout.record_failure(
                conn, tenant_id=tenant, username=body.username,
                max_attempts=int(getattr(settings, "login_max_attempts", 5)),
                lockout_seconds=int(
                    getattr(settings, "login_lockout_seconds", 900)
                ),
            )
        raise
    try:
        _require_mfa(
            conn, user, body.mfa_code,
            secret_key=str(getattr(settings, "secret_key", "")),
        )
    except AppError as exc:
        if exc.code == "AUTH_FAILED":
            lockout.record_failure(
                conn, tenant_id=tenant, username=body.username,
                max_attempts=int(getattr(settings, "login_max_attempts", 5)),
                lockout_seconds=int(
                    getattr(settings, "login_lockout_seconds", 900)
                ),
            )
        raise
    lockout.clear(conn, tenant_id=tenant, username=body.username)
    conn.execute(
        "UPDATE users SET last_login_at = ? WHERE user_id = ?",
        (int(time.time()), user.user_id),
    )
    conn.commit()
    return user


@router.post("/login")
def login(
    body: LoginBody,
    request: Request,
    response: Response,
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    user = _login_subject(conn, body, settings)
    session_id, refresh = create_session(
        conn,
        user,
        ttl_seconds=settings.session_ttl_seconds,
        user_agent=request.headers.get("User-Agent"),
        ip=request.client.host if request.client else None,
    )
    access = _issue_access(request, session_id, user)
    _set_cookies(
        response, access=access, refresh=refresh,
        access_ttl=settings.access_ttl_seconds, csrf=new_csrf_token(),
        refresh_ttl=settings.session_ttl_seconds,
        secure=_cookie_secure(request),
    )
    return {
        "expiresIn": settings.access_ttl_seconds,
        "user": _user_payload(user),
        "limits": {"maxUploadMb": int(settings.max_upload_mb)},
    }


@router.post("/token")
def token(
    body: LoginBody,
    request: Request,
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """CLI/API login. Browser code uses /auth/login (HttpOnly cookies only)."""
    settings = request.app.state.settings
    user = _login_subject(conn, body, settings)
    session_id, refresh = create_session(
        conn, user,
        ttl_seconds=settings.session_ttl_seconds,
        user_agent=request.headers.get("User-Agent"),
        ip=request.client.host if request.client else None,
    )
    access = _issue_access(request, session_id, user)
    return {
        "accessToken": access,
        "refreshToken": refresh,
        "expiresIn": settings.access_ttl_seconds,
        "user": _user_payload(user),
        "limits": {"maxUploadMb": int(settings.max_upload_mb)},
    }


def _refresh_tokens(
    *,
    request: Request,
    conn: Connection,
    refresh_token: str,
) -> tuple[dict[str, object], str, str]:
    settings = request.app.state.settings
    session_id, new_refresh, user = rotate_session(
        conn, refresh_token,
        ttl_seconds=settings.session_ttl_seconds,
        user_agent=request.headers.get("User-Agent"),
        ip=request.client.host if request.client else None,
        grace_seconds=int(getattr(settings, "refresh_grace_seconds", 0) or 0),
    )
    user = rbac.with_permissions(conn, user)
    access = _issue_access(request, session_id, user)
    return (
        {
            "accessToken": access,
            "refreshToken": new_refresh,
            "expiresIn": settings.access_ttl_seconds,
        },
        access, new_refresh,
    )


@router.post("/refresh")
def refresh(
    request: Request,
    response: Response,
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Rotate the HttpOnly refresh cookie. The response carries no token."""
    settings = request.app.state.settings
    token_value = request.cookies.get(REFRESH_COOKIE)
    if not token_value:
        raise AppError("UNAUTHORIZED")
    _tokens_payload, access, new_refresh = _refresh_tokens(
        request=request, conn=conn, refresh_token=token_value,
    )
    _set_cookies(
        response, access=access, refresh=new_refresh,
        access_ttl=settings.access_ttl_seconds, csrf=new_csrf_token(),
        refresh_ttl=settings.session_ttl_seconds,
        secure=_cookie_secure(request),
    )
    return {"expiresIn": settings.access_ttl_seconds}


@router.post("/token/refresh")
def token_refresh(
    body: RefreshBody,
    request: Request,
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if not body.refresh_token:
        raise AppError("UNAUTHORIZED")
    tokens_payload, _access, _refresh = _refresh_tokens(
        request=request, conn=conn, refresh_token=body.refresh_token,
    )
    return tokens_payload


@router.post("/reauth")
def reauth(
    body: ReauthBody,
    request: Request,
    response: Response,
    session: Session = Depends(current_session),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if session.api_key:
        raise AppError("REAUTH_REQUIRED")
    user = authenticate(
        conn, session.user.username, body.password,
        tenant_id=session.user.tenant_id,
    )
    _require_mfa(
        conn, user, body.mfa_code,
        secret_key=request.app.state.settings.secret_key,
    )
    until = mark_step_up(conn, session.session_id)
    access = _issue_access(request, session.session_id, session.user)
    response.set_cookie(
        COOKIE_NAME, access, httponly=True, samesite="lax",
        max_age=request.app.state.settings.access_ttl_seconds,
        secure=_cookie_secure(request),
    )
    response.set_cookie(
        CSRF_COOKIE, new_csrf_token(), httponly=False, samesite="lax",
        max_age=CSRF_MAX_AGE, path="/", secure=_cookie_secure(request),
    )
    return {
        "accessToken": access,
        "grantToken": access,
        "expiresAt": until,
        "scope": ["step_up"],
    }


@router.post("/mfa/totp/enroll")
def mfa_enroll(
    request: Request,
    session: Session = Depends(current_session),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if session.api_key:
        raise AppError("FORBIDDEN")
    return {
        **mfa.enroll(
            conn, session.user,
            secret_key=request.app.state.settings.secret_key,
        ),
        "recoveryCodes": [],
    }


@router.post("/mfa/totp/verify")
def mfa_verify(
    body: MfaCodeBody,
    request: Request,
    session: Session = Depends(current_session),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if session.api_key:
        raise AppError("FORBIDDEN")
    try:
        codes = mfa.confirm_enrollment(
            conn, session.user, body.code,
            secret_key=request.app.state.settings.secret_key,
        )
    except ValueError as exc:
        raise AppError("AUTH_FAILED", details={"reason": str(exc)}) from exc
    return {"enabled": True, "recoveryCodes": codes}


@router.delete("/mfa/{method}")
def mfa_disable(
    method: str,
    session: Session = Depends(require_step_up),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if method != "totp":
        raise AppError("NOT_FOUND", details={"method": method})
    mfa.disable(conn, session.user)
    return {"enabled": False, "methods": [], "recoveryCodesRemaining": 0}


@router.get("/me")
def me(
    request: Request,
    user: User = Depends(current_user),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return {
        "user": {**_user_payload(user), "mfaEnabled": mfa.is_enabled(conn, user)},
        "limits": {"maxUploadMb": int(settings.max_upload_mb)},
    }


@router.patch("/me")
def update_me(
    body: UpdateMeBody,
    request: Request,
    user: User = Depends(current_user),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if body.display_name is None and body.notification_prefs is None:
        raise AppError(
            "VALIDATION_FAILED", details={"fields": {"displayName": "required"}}
        )
    clean = user.display_name
    if body.display_name is not None:
        clean = body.display_name.strip()
        if not clean:
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"displayName": "required"}}
            )
    preferences = dict(user.preferences)
    if body.notification_prefs is not None:
        current = preferences.get("notifications")
        merged = dict(current) if isinstance(current, dict) else {}
        merged.update(body.notification_prefs)
        preferences["notifications"] = merged
    conn.execute(
        "UPDATE users SET display_name = ?, preferences_json = ?, updated_at = ? "
        "WHERE tenant_id = ? AND user_id = ?",
        (clean, json.dumps(preferences, ensure_ascii=False), int(time.time()),
         user.tenant_id, user.user_id),
    )
    conn.commit()
    settings = request.app.state.settings
    return {
        "user": {
            **_user_payload(user),
            "displayName": clean,
            "notificationPrefs": preferences.get("notifications", {}),
            "mfaEnabled": mfa.is_enabled(conn, user),
        },
        "limits": {"maxUploadMb": int(settings.max_upload_mb)},
    }


@router.post("/logout")
def logout(
    response: Response,
    session: Session = Depends(current_session),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if not session.api_key:
        revoke_session(conn, session.session_id)
    response.delete_cookie(COOKIE_NAME)
    response.delete_cookie(REFRESH_COOKIE, path="/api/v1/auth")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"ok": True}


class PersonalityBody(BaseModel):
    mbti: str | None = Field(default=None, max_length=8)


@router.get("/me/personality")
def get_personality(
    user: User = Depends(current_user),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    row = conn.execute(
        "SELECT preferences_json FROM users WHERE tenant_id = ? AND user_id = ?",
        (user.tenant_id, user.user_id),
    ).fetchone()
    try:
        prefs = json.loads(str(row["preferences_json"] or "{}")) if row else {}
    except ValueError:
        prefs = {}
    value = prefs.get("mbti") if isinstance(prefs, dict) else None
    return {"mbti": value if value in MBTI_TYPES else None}


@router.put("/me/personality")
def set_personality(
    body: PersonalityBody,
    user: User = Depends(current_user),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    raw = (body.mbti or "").strip().upper()
    if raw and raw not in MBTI_TYPES:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "mbti"},
        )
    preferences = dict(user.preferences)
    if raw:
        preferences["mbti"] = raw
    else:
        preferences.pop("mbti", None)
    conn.execute(
        "UPDATE users SET preferences_json = ?, updated_at = ? "
        "WHERE tenant_id = ? AND user_id = ?",
        (json.dumps(preferences, ensure_ascii=False), int(time.time()),
         user.tenant_id, user.user_id),
    )
    conn.commit()
    return {"mbti": raw or None}

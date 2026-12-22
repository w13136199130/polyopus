"""Prometheus `/metrics` endpoint (V1-08 + P1-04).

Exposes aggregate counters/gauges only (no ticket/user identifiers are
labels). Access is restricted to loopback scrapers, a configured
`POLY_METRICS_TOKEN`, or an authenticated tenant admin.
"""

from __future__ import annotations

import hmac
import os
import time
from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from polyopus.api.deps import COOKIE_NAME, get_db
from polyopus.domains.identity import apikey, rbac
from polyopus.domains.identity.service import User, load_session
from polyopus.platform.errors import AppError
from polyopus.platform.observability import metrics, slo
from polyopus.platform.security import tokens

router = APIRouter(tags=["observability"])

_PROCESS_START = time.time()


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        import ipaddress

        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _request_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (
        request.headers.get("X-Metrics-Token")
        or request.cookies.get(COOKIE_NAME)
        or ""
    )


def _resolve_user(conn: Connection, secret_key: str, token: str) -> User | None:
    if not token:
        return None
    if token.startswith("poly_"):
        return apikey.resolve_key(conn, token)
    try:
        claims = tokens.verify(secret_key, token)
        session = load_session(conn, str(claims.get("sid", "")))
    except (AppError, tokens.TokenError):
        return None
    if session.api_key:
        return session.user
    return rbac.with_permissions(conn, session.user)


def _authorize(request: Request, conn: Connection) -> None:
    settings = request.app.state.settings
    token = _request_token(request)
    expected = str(getattr(settings, "metrics_token", "") or "")
    if expected and token and hmac.compare_digest(token, expected):
        return
    client_host = request.client.host if request.client else None
    if _is_loopback(client_host):
        return
    user = _resolve_user(conn, settings.secret_key, token)
    if user is not None and (user.is_owner or "*" in user.permissions):
        return
    raise AppError("FORBIDDEN")


@router.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
def prometheus_metrics(
    request: Request, conn: Connection = Depends(get_db)
) -> PlainTextResponse:
    _authorize(request, conn)
    turns = conn.execute(
        "SELECT count(*) FROM turns WHERE status IN"
        " ('queued', 'picking', 'running', 'waiting_approval')"
    ).fetchone()[0]
    outbox = conn.execute(
        "SELECT count(*) FROM outbox WHERE status = 'pending'"
    ).fetchone()[0]
    attentions = conn.execute(
        "SELECT count(*) FROM attentions WHERE status = 'pending'"
    ).fetchone()[0]
    metrics.gauge("poly_queue_depth", float(turns), queue="turns")
    metrics.gauge("poly_queue_depth", float(outbox), queue="outbox")
    metrics.gauge("poly_queue_depth", float(attentions), queue="attentions")
    metrics.gauge("poly_process_info", 1.0, pid=str(os.getpid()))
    metrics.gauge("poly_process_start_time_seconds", _PROCESS_START)
    # LV2-07: derive SLO values + active alert gauges from DB/metrics state.
    slo.sync_prometheus(slo.evaluate(conn))

    usage = conn.execute(
        "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0),"
        " COALESCE(SUM(cost_micros), 0) FROM usage_ledger"
    ).fetchone()
    metrics.set_counter(
        "poly_usage_tokens_total", float(usage[0]), direction="input"
    )
    metrics.set_counter(
        "poly_usage_tokens_total", float(usage[1]), direction="output"
    )
    metrics.set_counter("poly_usage_cost_micros_total", float(usage[2]))
    return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4")

"""Best-effort audit helper shared by security middlewares (LV1-02)."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from polyopus.domains.audit import service as audit
from polyopus.platform.db.connection import connect_settings


def trace_id_of(request: Request) -> str | None:
    state = request.scope.get("state") or {}
    value = state.get("trace_id") if isinstance(state, dict) else None
    if value:
        return str(value)
    header = request.headers.get("X-Trace-Id")
    return header or None


async def audit_security_event(
    request: Request,
    *,
    action: str,
    reason: str,
    tenant_id: str = "default",
    actor_id: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Write one denied/blocked audit row without blocking the event loop."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return
    path = request.url.path[:200]
    method = request.method
    ip = request.client.host if request.client else None
    trace_id = trace_id_of(request)
    detail: dict[str, Any] = {
        "method": method,
        "path": path,
        "reason": reason,
    }
    if extra:
        detail.update(extra)

    def write() -> None:
        conn = connect_settings(settings)
        try:
            audit.record(
                conn,
                action=action,
                result="denied",
                tenant_id=tenant_id,
                actor_id=actor_id,
                resource_type="http",
                resource_id=path,
                detail=detail,
                ip=ip,
                trace_id=trace_id,
            )
            conn.commit()
        except Exception:  # noqa: BLE001 - audit is best-effort
            pass
        finally:
            conn.close()

    try:
        await run_in_threadpool(write)
    except Exception:  # noqa: BLE001 - never break the request on audit
        pass

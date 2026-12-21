"""Admin memory quality metrics endpoint (D-05)."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Query

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.memory import service as memory_service
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/admin", tags=["admin"])


def _parse_probes(raw: list[str]) -> list[tuple[str, str]] | None:
    probes: list[tuple[str, str]] = []
    for item in raw:
        if "|" not in item:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "probe", "expected": "query|expected"},
            )
        query, expected = item.split("|", 1)
        if not query.strip() or not expected.strip():
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "probe", "expected": "query|expected"},
            )
        probes.append((query.strip(), expected.strip()))
    return probes or None


@router.get("/memory-metrics")
def memory_metrics(
    agent_id: str | None = Query(default=None, alias="agentId"),
    probe: list[str] = Query(default=[]),
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return memory_service.quality_metrics(
        conn, user.tenant_id, agent_id=agent_id, probes=_parse_probes(probe),
    )

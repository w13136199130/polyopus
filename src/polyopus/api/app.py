"""FastAPI application factory (slice ①)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from polyopus import __version__
from polyopus.api.routers import (
    admin_app_api,
    admin_audit,
    admin_backup,
    admin_data_jobs,
    admin_memory_api,
    admin_model_prices_api,
    admin_model_services_api,
    admin_models_api,
    admin_overview_api,
    admin_secrets,
    admin_security_api,
    admin_source_actors,
    admin_storage_api,
    admin_users,
    agent_runs_api,
    agents_api,
    attachments_api,
    attentions,
    auth,
    channels_api,
    chat_assist_api,
    connectors_api,
    cron_api,
    delegations_api,
    documents_api,
    expert_market_api,
    groups_api,
    invites_api,
    knowledge_api,
    labels_api,
    me_api,
    memory_api,
    metrics_api,
    model_runtime_api,
    models_api,
    notifications,
    orchestration_api,
    outbound_api,
    plans_api,
    plugins_api,
    proactive_api,
    quota_api,
    reports_api,
    resource_grants_api,
    roles_api,
    settings_api,
    skills_api,
    storage_api,
    subagents_api,
    teams_api,
    threads,
    tickets_api,
    tools_api,
    turns_api,
    usage_api,
    webhooks,
    workspace_api,
)
from polyopus.config import (
    Settings,
    is_dev_env,
    load_settings,
    validate_runtime_settings,
)
from polyopus.platform.errors import AppError
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.api")
WEB = Path(__file__).resolve().parent.parent / "web"

HTTP_CODE_MAP = {
    400: "VALIDATION_FAILED",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    422: "VALIDATION_FAILED",
    429: "RATE_LIMITED",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager

    effective = settings or load_settings()
    validate_runtime_settings(effective)
    from polyopus.domains.plugins import runtime as plugin_runtime
    from polyopus.domains.plugins import sandbox as plugin_sandbox
    from polyopus.platform.security import secretbox
    from polyopus.workers import async_tools

    secretbox.configure_from_settings(effective)
    async_tools.configure_limits(effective)
    plugin_runtime.configure_sandbox_mode(effective.plugin_sandbox_mode)
    plugin_sandbox.configure_limits(effective)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        from contextlib import suppress

        from polyopus.domains.agents import workspace as agent_workspace
        from polyopus.platform.telemetry import tracing

        tracing.configure_from_env()
        with suppress(OSError):
            agent_workspace.ensure_layout(effective.workspace_dir)
            agent_workspace.migrate_layout(effective.workspace_dir)
        # P0-01: recover expired run leases before any embedded worker claims
        # new work. A missing/legacy schema is tolerated here; the CLI migrate
        # step owns schema creation.
        try:
            from polyopus.platform.db.connection import connect_runtime
            from polyopus.platform.events.store import EventStore
            from polyopus.workers.recovery import recover_expired

            startup_conn = connect_runtime(effective.resolved_database_target())
            try:
                try:
                    from polyopus.domains.storage import coordinator as migration_coordinator

                    recovered = migration_coordinator.recover_migration_state(
                        startup_conn, effective,
                    )
                    if any((
                        recovered["released"],
                        recovered["failedRuns"],
                        recovered["repairedConfigs"],
                    )):
                        tlog.log(logger, 20, "migration.recovered", **recovered)
                except Exception as exc:  # noqa: BLE001 - serve must start
                    tlog.log(
                        logger, 30, "migration.recovery_failed",
                        error=str(exc),
                    )
                recover_expired(
                    startup_conn, EventStore(startup_conn), owner="startup"
                )
                # O-17: materialise builtin tool rows/backfill once at startup
                # instead of on every list_tools/agent_bindings call.
                from polyopus.domains.tools import service as tools_service

                tools_service.ensure_builtin_tools(startup_conn)
                from polyopus.domains.documents import service as documents_service

                documents_service.backfill_existing(startup_conn)
                from polyopus.domains.knowledge import service as knowledge_service
                from polyopus.domains.models import presets as model_presets

                knowledge_service.resume_pending_jobs(startup_conn)
                knowledge_service.process_pending_jobs(startup_conn)
                # LV2-05: merge preset model rows into matching providers
                # without overwriting user-modified rows.
                tenants = {"default"}
                for row in startup_conn.execute(
                    "SELECT DISTINCT tenant_id FROM providers"
                ).fetchall():
                    tenants.add(str(row[0]))
                for tenant in sorted(tenants):
                    model_presets.sync_preset_models(
                        startup_conn, tenant_id=tenant,
                    )
                if effective.embedded_worker:
                    from polyopus.platform.db.worker_lease import is_active

                    if is_active(startup_conn, "standalone_worker"):
                        tlog.log(
                            logger, 30, "worker.mode_conflict",
                            mode="embedded", existing="standalone",
                        )
            finally:
                startup_conn.close()
        except Exception as exc:  # noqa: BLE001 - startup keeps serving
            tlog.log(logger, 20, "startup_recovery_skipped", error=str(exc))
        from polyopus.workers.worker_loops import (
            RunningLoops,
            start_embedded_loops,
        )

        notify_listener = None
        target = effective.resolved_database_target()
        if (
            getattr(target, "is_postgres", False)
            and getattr(target, "url", "")
        ):
            try:
                from polyopus.platform.events.pg_notify import start_listener

                notify_listener = start_listener(str(target.url))
                app.state.pg_notify_listener = notify_listener
            except Exception as exc:  # noqa: BLE001 - SSE poll fallback remains
                tlog.log(
                    logger, 30, "pg_notify_listener_start_failed",
                    error=str(exc),
                )
        running: RunningLoops | None = None
        if effective.embedded_worker:
            running = start_embedded_loops(
                effective.resolved_database_target,
                concurrency=max(1, min(32, int(
                    getattr(effective, "turn_worker_concurrency", 1) or 1
                ))),
                workspace_dir_factory=lambda: effective.workspace_dir,
            )
        try:
            yield
        finally:
            from polyopus.workers.shutdown import shutdown_workers

            shutdown_workers(
                effective.resolved_database_target(),
                stop=running.stop if running is not None else None,
                threads=list(running.threads) if running is not None else None,
                reason="serve_shutdown",
                grace_seconds=effective.shutdown_grace_seconds,
                join_timeout_seconds=effective.shutdown_join_timeout_seconds,
            )
            if notify_listener is not None:
                notify_listener.stop()

    app = FastAPI(
        title="PolyOpus",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if effective.enable_api_docs else None,
        redoc_url="/redoc" if effective.enable_api_docs else None,
    )
    app.state.settings = effective
    if effective.cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(effective.cors_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    from polyopus.api.middleware.rate_limit import (
        ApiRateLimitMiddleware,
        MemorySlidingWindowStore,
    )
    from polyopus.api.middleware.security import SecurityMiddleware

    rate_store = MemorySlidingWindowStore()
    app.state.api_rate_limit_store = rate_store
    # Middleware insertion order: later add_middleware wraps earlier ones, so
    # trace (registered below) -> security headers/CSRF -> rate limit -> CORS.
    app.add_middleware(
        ApiRateLimitMiddleware, settings=effective, store=rate_store,
    )
    app.add_middleware(SecurityMiddleware, settings=effective)

    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(documents_api.router, prefix="/api/v1")
    app.include_router(agents_api.router, prefix="/api/v1")
    app.include_router(agents_api.experts_router, prefix="/api/v1")
    app.include_router(subagents_api.router, prefix="/api/v1")
    app.include_router(subagents_api.catalog_router, prefix="/api/v1")
    app.include_router(skills_api.router, prefix="/api/v1")
    app.include_router(storage_api.router, prefix="/api/v1")
    app.include_router(skills_api.catalog_router, prefix="/api/v1")
    app.include_router(skills_api.market_router, prefix="/api/v1")
    app.include_router(expert_market_api.router, prefix="/api/v1")
    app.include_router(teams_api.router, prefix="/api/v1")
    app.include_router(delegations_api.router, prefix="/api/v1")
    app.include_router(agent_runs_api.router, prefix="/api/v1")
    app.include_router(tools_api.router, prefix="/api/v1")
    app.include_router(labels_api.router, prefix="/api/v1")
    app.include_router(knowledge_api.router, prefix="/api/v1")
    app.include_router(reports_api.router, prefix="/api/v1")
    app.include_router(connectors_api.router, prefix="/api/v1")
    app.include_router(channels_api.router, prefix="/api/v1")
    app.include_router(channels_api.channel_messages_router, prefix="/api/v1")
    app.include_router(plugins_api.router, prefix="/api/v1")
    app.include_router(settings_api.router, prefix="/api/v1")
    app.include_router(threads.router, prefix="/api/v1")
    app.include_router(plans_api.router, prefix="/api/v1")
    app.include_router(plans_api.thread_router, prefix="/api/v1")
    app.include_router(orchestration_api.router, prefix="/api/v1")
    app.include_router(chat_assist_api.router, prefix="/api/v1")
    app.include_router(turns_api.router, prefix="/api/v1")
    app.include_router(turns_api.runs_router, prefix="/api/v1")
    app.include_router(attachments_api.router, prefix="/api/v1")
    app.include_router(models_api.router, prefix="/api/v1")
    app.include_router(model_runtime_api.router, prefix="/api/v1")
    app.include_router(workspace_api.router, prefix="/api/v1")
    app.include_router(attentions.router, prefix="/api/v1")
    app.include_router(webhooks.router, prefix="/api/v1")
    app.include_router(tickets_api.router, prefix="/api/v1")
    app.include_router(usage_api.router, prefix="/api/v1")
    app.include_router(outbound_api.router, prefix="/api/v1")
    app.include_router(admin_audit.router, prefix="/api/v1")
    app.include_router(cron_api.router, prefix="/api/v1")
    app.include_router(me_api.router, prefix="/api/v1")
    app.include_router(admin_users.router, prefix="/api/v1")
    app.include_router(admin_source_actors.router, prefix="/api/v1")
    app.include_router(admin_data_jobs.router, prefix="/api/v1")
    app.include_router(admin_memory_api.router, prefix="/api/v1")
    app.include_router(admin_models_api.router, prefix="/api/v1")
    app.include_router(admin_model_prices_api.router, prefix="/api/v1")
    app.include_router(admin_model_services_api.router, prefix="/api/v1")
    app.include_router(admin_overview_api.router, prefix="/api/v1")
    app.include_router(admin_storage_api.router, prefix="/api/v1")
    app.include_router(admin_security_api.router, prefix="/api/v1")
    app.include_router(admin_secrets.router, prefix="/api/v1")
    app.include_router(admin_app_api.router, prefix="/api/v1")
    app.include_router(admin_backup.router, prefix="/api/v1")
    app.include_router(roles_api.router, prefix="/api/v1")
    app.include_router(groups_api.router, prefix="/api/v1")
    app.include_router(resource_grants_api.router, prefix="/api/v1")
    app.include_router(invites_api.router, prefix="/api/v1")
    app.include_router(quota_api.router, prefix="/api/v1")
    app.include_router(notifications.router, prefix="/api/v1")
    app.include_router(memory_api.router, prefix="/api/v1")
    app.include_router(proactive_api.router, prefix="/api/v1")
    app.include_router(metrics_api.router)

    @app.middleware("http")
    async def trace_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        trace_id = request.headers.get("X-Trace-Id") or tlog.new_trace_id()
        request.state.trace_id = trace_id
        tlog.set_trace_id(trace_id)
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        return response

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        trace_id = getattr(request.state, "trace_id", None)
        locale = request.headers.get("Accept-Language") or "en"
        headers = (
            {"Retry-After": str(exc.retry_after)}
            if exc.retry_after is not None
            else None
        )
        return JSONResponse(
            status_code=exc.status(),
            content=exc.to_payload(trace_id=trace_id, locale=locale),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = [
            {"loc": list(err.get("loc", [])), "msg": err.get("msg"), "type": err.get("type")}
            for err in exc.errors()
        ]
        error = AppError(
            "VALIDATION_FAILED", http_status=422, details={"fields": fields}
        )
        trace_id = getattr(request.state, "trace_id", None)
        return JSONResponse(
            status_code=422, content=error.to_payload(trace_id=trace_id)
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = HTTP_CODE_MAP.get(exc.status_code, "INTERNAL_ERROR")
        error = AppError(
            code,
            http_status=exc.status_code,
            details={"path": request.url.path},
        )
        trace_id = getattr(request.state, "trace_id", None)
        return JSONResponse(
            status_code=exc.status_code, content=error.to_payload(trace_id=trace_id)
        )

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        trace_id = getattr(request.state, "trace_id", None)
        tlog.log(logger, 40, "unhandled_error", path=request.url.path, error=str(exc))
        error = AppError("INTERNAL_ERROR")
        return JSONResponse(
            status_code=500, content=error.to_payload(trace_id=trace_id)
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        """Readiness: DB reachable and migration schema at code version."""
        from polyopus.platform.db import migrator as m

        try:
            from polyopus.platform.db.connection import connect_settings

            conn = connect_settings(effective)
            try:
                row = conn.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                ).fetchone()
                current = int(row[0]) if row is not None else 0
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - readiness reports failure
            return JSONResponse(
                {"status": "not_ready", "reason": "database", "detail": str(exc)[:200]},
                status_code=503,
            )
        expected = max(
            (item.version for item in m.discover(Path(__file__).resolve().parents[3] / "migrations")),
            default=0,
        )
        if current < expected:
            return JSONResponse(
                {
                    "status": "not_ready",
                    "reason": "migration_pending",
                    "current": current,
                    "expected": expected,
                },
                status_code=503,
            )
        return JSONResponse({"status": "ready", "version": __version__})

    # ---- static SPA (docs/49 §12) -----------------------------------------
    # `src/polyopus/web` is the committed Vite build output. Hashed assets are
    # immutable; index is always no-store so a deploy is picked up.
    # Unknown /api paths must stay JSON 404 — the SPA fallback never eats them.

    NO_STORE = {"Cache-Control": "no-store"}
    IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
    FALLBACK_EXCLUDED = ("api/", "assets/", "healthz", "docs", "openapi.json")

    def _dashboard_disabled() -> JSONResponse:
        return JSONResponse(
            {
                "error": {
                    "code": "NOT_FOUND",
                    "message": "Dashboard is disabled by app config (enable_dashboard=false)",
                }
            },
            status_code=404,
        )

    def _spa_or_hint() -> FileResponse | JSONResponse:
        if not effective.enable_dashboard:
            return _dashboard_disabled()
        index = WEB / "index.html"
        if not index.is_file():
            return JSONResponse(
                {"error": {"code": "WEB_DIST_MISSING",
                           "message": "run: pnpm --dir web build"}},
                status_code=500,
            )
        return FileResponse(index, headers=NO_STORE)

    @app.get("/assets/{file_path:path}", include_in_schema=False)
    def spa_asset(file_path: str) -> Response:
        if not effective.enable_dashboard:
            return _dashboard_disabled()
        target = (WEB / "assets" / file_path).resolve()
        if WEB.resolve() not in target.parents or not target.is_file():
            raise StarletteHTTPException(status_code=404)
        return FileResponse(target, headers=IMMUTABLE)

    @app.get("/{path:path}", include_in_schema=False)
    def spa_fallback(path: str) -> Response:
        # O-26: UI kit gallery is a dev/test-only tool.
        if path.rstrip("/") == "__kit" and not is_dev_env(effective.env):
            raise StarletteHTTPException(status_code=404)
        if not effective.enable_dashboard:
            if path.startswith("api/"):
                raise StarletteHTTPException(status_code=404)
            return _dashboard_disabled()
        if path == "" or path.startswith(FALLBACK_EXCLUDED):
            if path.startswith(("api/",)):
                raise StarletteHTTPException(status_code=404)
            return _spa_or_hint()
        if ".." in path.split("/"):
            raise StarletteHTTPException(status_code=404)
        candidate = (WEB / path).resolve()
        if candidate.is_file() and WEB.resolve() in candidate.parents:
            return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
        return _spa_or_hint()

    # LV3-01: attach core wire response schemas to the runtime OpenAPI doc so
    # the generated TS contract is the single source for both requests and
    # responses in the target frontend domains.
    from polyopus.api import openapi_schema_extensions

    _original_openapi = app.openapi

    def _openapi_with_wire_schemas() -> dict[str, object]:
        return openapi_schema_extensions.apply(_original_openapi())

    app.openapi = _openapi_with_wire_schemas  # type: ignore[method-assign]

    return app


app = create_app()

"""CLI entrypoint. M0 scope: `doctor` (5 checks) and `migrate` (forward-only)."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from polyopus import __version__
from polyopus.config import load_settings, validate_runtime_settings
from polyopus.domains.agents import workspace as agent_workspace
from polyopus.platform.db.migrator import (
    Migration,
    MigratorError,
    apply,
    connect,
    discover,
    pending,
    render,
)
from polyopus.platform.db.seed import ensure_admin, has_owner

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS_DIR = ROOT / "migrations"

CHECK_OK = "OK"
CHECK_WARN = "WARN"
CHECK_FAIL = "FAIL"


def _check_python() -> tuple[str, str]:
    v = sys.version_info
    label = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) == (3, 12):
        return CHECK_OK, f"Python {label}"
    return CHECK_FAIL, f"Python {label} (requires >=3.12,<3.13)"


def _check_data_dir(data_dir: Path) -> tuple[str, str]:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".doctor-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return CHECK_OK, f"data dir writable: {data_dir}"
    except OSError as exc:
        return CHECK_FAIL, f"data dir not writable: {data_dir} ({exc})"


def _check_sqlite() -> tuple[str, str]:
    version = sqlite3.sqlite_version
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        conn.close()
    except sqlite3.Error as exc:
        return CHECK_FAIL, f"SQLite {version} without FTS5 ({exc})"
    return CHECK_OK, f"SQLite {version} (FTS5 available)"


def _check_database(settings: object) -> tuple[str, str]:
    from polyopus.platform.db.connection import connect_runtime

    if not MIGRATIONS_DIR.is_dir():
        return CHECK_WARN, "migrations/ not found"
    try:
        target = settings.resolved_database_target()  # type: ignore[attr-defined]
        dialect = _target_dialect(target)
        migrations = discover(MIGRATIONS_DIR, dialect=dialect)
    except Exception as exc:  # noqa: BLE001
        return CHECK_FAIL, f"database target error: {exc}"
    if not migrations:
        return CHECK_WARN, "migrations/ is empty"
    if dialect == "sqlite":
        db_path = settings.resolved_db_path()  # type: ignore[attr-defined]
        if not db_path.exists():
            return CHECK_WARN, (
                f"{len(migrations)} migration(s) pending; database not created"
            )
    try:
        conn = connect_runtime(target)
    except Exception as exc:  # noqa: BLE001
        return CHECK_FAIL, f"database connection failed: {str(exc)[:200]}"
    try:
        pend = pending(conn, migrations)
    except MigratorError as exc:
        return CHECK_FAIL, f"{exc.code}: {exc.message}"
    finally:
        conn.close()
    if pend:
        return CHECK_WARN, f"{len(pend)} pending of {len(migrations)}; run poly migrate"
    return CHECK_OK, (
        f"{dialect}: {len(migrations)} migration(s) applied;"
        f" target {target.describe()}"
    )


def _check_storage(settings: object) -> tuple[str, str]:
    from polyopus.platform.db.connection import connect_runtime
    from polyopus.platform.db.dialect import dialect_of_connection

    try:
        target = settings.resolved_database_target()  # type: ignore[attr-defined]
        conn = connect_runtime(target)
    except Exception as exc:  # noqa: BLE001
        return CHECK_WARN, f"cannot inspect storage backends: {str(exc)[:160]}"
    try:
        if dialect_of_connection(conn) == "sqlite":
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='storage_backends'",
            ).fetchone()
            if exists is None:
                return CHECK_WARN, "storage_backends table not migrated yet"
        rows = conn.execute(
            "SELECT name, kind, status, is_default, secret_enc"
            " FROM storage_backends WHERE tenant_id = 'default'"
            " ORDER BY is_default DESC",
        ).fetchall()
    except Exception as exc:  # noqa: BLE001
        return CHECK_WARN, f"storage backend check failed: {str(exc)[:160]}"
    finally:
        conn.close()
    if not rows:
        return CHECK_WARN, "no storage backend configured for tenant default"
    default = next((row for row in rows if int(row["is_default"]) == 1), None)
    if default is None:
        return CHECK_WARN, "no default storage backend configured"
    kind = str(default["kind"])
    status = str(default["status"])
    if status != "active":
        return CHECK_FAIL, f"default storage {default['name']} is {status}"
    if kind == "s3" and not str(default["secret_enc"] or ""):
        return CHECK_FAIL, f"S3 backend {default['name']} has no secret configured"
    return CHECK_OK, (
        f"default storage: {default['name']} ({kind}, {status});"
        f" {len(rows)} backend(s)"
    )


def _check_deployment(settings: object) -> tuple[str, str]:
    from polyopus.config import deployment_diagnostics

    try:
        info = deployment_diagnostics(settings)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001
        return CHECK_FAIL, f"deployment fingerprint failed: {exc}"
    status = CHECK_OK
    detail = (
        f"fingerprint {info['configFingerprint']} · key {info['keyId']}"
        f" v{info['keyVersion']} · db {info['databaseDriver']}"
    )
    if not info["configExists"]:
        detail += " · config.json absent (env defaults)"
    return status, detail


def _check_clock() -> tuple[str, str]:
    now = datetime.now(UTC)
    return CHECK_OK, f"clock utc={now.isoformat(timespec='seconds')}"


def _check_model(settings: object) -> tuple[str, str]:
    from polyopus.domains.models.router import ModelRouter
    from polyopus.platform.db.connection import connect_runtime

    conn = None
    try:
        target = settings.resolved_database_target()  # type: ignore[attr-defined]
        if _target_dialect(target) != "postgresql":
            db_path = settings.resolved_db_path()  # type: ignore[attr-defined]
            if not db_path.exists():
                target = None
        if target is not None:
            conn = connect_runtime(target)
        registry = ModelRouter(
            conn,
            env_base_url=settings.model_base_url,  # type: ignore[attr-defined]
            env_api_key=settings.model_api_key,  # type: ignore[attr-defined]
            env_model=settings.model_name,  # type: ignore[attr-defined]
        )
        return registry.probe()
    except Exception as exc:  # noqa: BLE001
        return CHECK_WARN, f"model probe unavailable: {str(exc)[:160]}"
    finally:
        if conn is not None:
            conn.close()


def cmd_doctor(_: argparse.Namespace) -> int:
    settings = load_settings()
    checks = [
        ("python", _check_python()),
        ("config", _check_deployment(settings)),
        ("data-dir", _check_data_dir(settings.data_dir)),
        ("sqlite", _check_sqlite()),
        ("database", _check_database(settings)),
        ("storage", _check_storage(settings)),
        ("clock", _check_clock()),
        ("model", _check_model(settings)),
    ]
    width = max(len(name) for name, _ in checks)
    failed = 0
    for name, (status, detail) in checks:
        print(f"{name:<{width}}  {status:<4}  {detail}")
        if status == CHECK_FAIL:
            failed += 1
    return 1 if failed else 0


def _target_dialect(target: object) -> str:
    from polyopus.platform.db.dialect import dialect_of_dsn

    dialect = getattr(target, "dialect", None)
    if isinstance(dialect, str):
        return dialect
    return dialect_of_dsn(str(target))


def _pending_migrations(target: object) -> list[Migration]:
    from polyopus.platform.db.connection import connect_runtime

    migrations = discover(MIGRATIONS_DIR, dialect=_target_dialect(target))
    if hasattr(target, "is_postgres") and not target.is_postgres:
        path = getattr(target, "sqlite_path", target)
        if isinstance(path, (str, Path)) and not Path(path).exists():
            return migrations
    elif isinstance(target, (str, Path)) and not Path(target).exists():
        return migrations
    conn = connect_runtime(target)
    try:
        return pending(conn, migrations)
    finally:
        conn.close()


def cmd_agents_sync(_: argparse.Namespace) -> int:
    """Backfill the per-expert workspace draft from the DB (phase 1)."""
    settings = load_settings()
    db_path = settings.resolved_db_path()
    if not db_path.exists():
        print(f"database not found: {db_path}")
        return 1
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT tenant_id, agent_id FROM agents WHERE deleted_at IS NULL"
            " ORDER BY id"
        ).fetchall()
        total = 0
        failed = 0
        for row in rows:
            try:
                total += agent_workspace.sync_agent_files(
                    conn,
                    tenant_id=str(row["tenant_id"]),
                    agent_id=str(row["agent_id"]),
                    workspace_root=settings.workspace_dir,
                )
            except Exception as exc:  # noqa: BLE001 - report and continue
                failed += 1
                print(f"skip {row['agent_id']}: {exc}")
        print(
            f"synced {len(rows) - failed} agent(s) / {total} file(s)"
            f" -> {settings.workspace_dir / agent_workspace.SYSTEM_DIR}"
        )
        return 1 if failed else 0
    finally:
        conn.close()


def cmd_migrate(args: argparse.Namespace) -> int:
    from polyopus.platform.db.connection import connect_runtime

    settings = load_settings()
    target = settings.resolved_database_target()
    created_admin = False
    one_time_password = ""

    try:
        migrations = discover(MIGRATIONS_DIR, dialect=target.dialect)
        if args.sql:
            print(render(_pending_migrations(target)), end="")
            return 0
        if args.check:
            pend = _pending_migrations(target)
            if pend:
                names = ", ".join(m.path.name for m in pend)
                print(f"{len(pend)} pending: {names}\nrun: poly migrate")
                return 1
            print("up to date")
            return 0

        conn = connect_runtime(target)
        try:
            pending(conn, migrations)  # validate gaps / unknown applied versions
            applied = apply(conn, migrations)
            from polyopus.domains.tools import service as tools_service

            tools_service.ensure_builtin_tools(conn)
            if not has_owner(conn):
                created_admin, one_time_password = ensure_admin(
                    conn, password=os.environ.get("POLY_ADMIN_PASSWORD")
                )
        finally:
            conn.close()
    except MigratorError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1

    if applied:
        print("applied: " + ", ".join(m.path.name for m in applied))
    else:
        print("up to date")

    if created_admin:
        print(f"admin created: username=admin password={one_time_password}")
        print("store this password now; it will not be shown again")
    return 0


def cmd_recover(args: argparse.Namespace) -> int:
    from polyopus.platform.events.store import EventStore
    from polyopus.platform.telemetry import log as tlog
    from polyopus.platform.telemetry import tracing
    from polyopus.workers.recovery import recover_and_resume

    tlog.configure()
    tlog.set_trace_id(tlog.new_trace_id())
    settings = load_settings()
    conn = connect(settings.resolved_db_path())
    try:
        with tracing.span("run.recover", owner=args.owner):
            recovered = recover_and_resume(
                conn, EventStore(conn), owner=args.owner, delay=args.delay
            )
    finally:
        conn.close()

    if not recovered:
        print("nothing to recover")
        return 0
    for item in recovered:
        print(
            f"recovered {item.turn_id}: attempt {item.attempt} "
            f"from step {item.from_step} (run {item.new_run_id})"
        )
    return 0


def _migrate_and_seed() -> int:
    """docs/16 §6: auto-migrate at startup; first boot seeds the owner."""
    import os

    from polyopus.platform.db.seed import ensure_admin, has_owner

    if os.environ.get("POLY_E2E_RESET") == "1":
        # hermetic e2e backends: start from a pristine db+workspace every
        # run (playwright.config sets this) — shared-state leftovers have
        # poisoned runs before (memory atoms leaking between specs)
        import shutil

        settings_for_reset = load_settings()
        target_for_reset = settings_for_reset.resolved_database_target()
        if not target_for_reset.is_postgres:
            db = settings_for_reset.resolved_db_path()
            if db.exists():
                db.unlink()
            for suffix in ("-wal", "-shm"):
                side = db.with_name(db.name + suffix)
                if side.exists():
                    side.unlink()
            ws = settings_for_reset.workspace_dir
            if ws.exists():
                shutil.rmtree(ws, ignore_errors=True)
            print(f"e2e reset: removed {db}")

    from polyopus.platform.db.connection import connect_runtime

    settings = load_settings()
    target = settings.resolved_database_target()
    try:
        migrations = discover(MIGRATIONS_DIR, dialect=target.dialect)
        conn = connect_runtime(target)
        try:
            pending(conn, migrations)  # validate gaps / unknown applied versions
            applied = apply(conn, migrations)
            from polyopus.domains.tools import service as tools_service

            tools_service.ensure_builtin_tools(conn)
            if not has_owner(conn):
                created, password = ensure_admin(
                    conn, password=os.environ.get("POLY_ADMIN_PASSWORD")
                )
                if created:
                    print(f"admin created: username=admin password={password}")
                    print("store this password now; it will not be shown again")
        finally:
            conn.close()
    except MigratorError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        print("server not started; fix the database above (docs/16 §6)", file=sys.stderr)
        return 1
    if applied:
        print("migrated: " + ", ".join(m.path.name for m in applied))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from polyopus.platform.telemetry import log as tlog

    settings = load_settings()
    port = args.port if args.port is not None else settings.port
    if not 1 <= int(port) <= 65535:
        print(
            f"serve: port must be between 1 and 65535 (got {port})",
            file=sys.stderr,
        )
        return 2
    if _migrate_and_seed() != 0:
        return 1
    settings = load_settings()
    validate_runtime_settings(settings)
    tlog.configure(level=settings.log_level)
    if args.no_worker:
        # queue is drained by a standalone `poly worker` process instead
        import os

        os.environ["POLY_EMBEDDED_WORKER"] = "false"
    host = args.host or settings.bind_host
    ssl_certfile = settings.tls_cert_file if settings.tls_enabled else ""
    ssl_keyfile = settings.tls_key_file if settings.tls_enabled else ""
    uvicorn.run(
        "polyopus.api.app:app",
        host=host,
        port=port,
        reload=args.reload,
        ssl_certfile=ssl_certfile or None,
        ssl_keyfile=ssl_keyfile or None,
    )
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    from polyopus.platform.db.connection import connect_runtime
    from polyopus.platform.db.worker_lease import is_active
    from polyopus.workers.worker_loops import (
        LoopSelectionError,
        start_loops,
    )

    if _migrate_and_seed() != 0:
        return 1
    settings = load_settings()
    target_factory = settings.resolved_database_target
    check_conn = connect_runtime(target_factory())
    try:
        if is_active(check_conn, "serve_embedded"):
            print(
                "warning: embedded workers (poly serve) are already running on "
                "this database; duplicate loops rely on leases/CAS claims",
                file=sys.stderr,
            )
        try:
            from polyopus.domains.storage import coordinator as migration_coordinator

            recovered = migration_coordinator.recover_migration_state(
                check_conn, settings,
            )
            if any((
                recovered["released"],
                recovered["failedRuns"],
                recovered["repairedConfigs"],
            )):
                print(
                    "migration recovery: "
                    f"released={len(recovered['released'])} "
                    f"failed={len(recovered['failedRuns'])} "
                    f"repaired={len(recovered['repairedConfigs'])}"
                )
        except Exception as exc:  # noqa: BLE001 - worker still starts
            print(f"migration recovery skipped: {exc}", file=sys.stderr)
    finally:
        check_conn.close()
    concurrency = max(1, min(32, int(getattr(args, "concurrency", 1) or 1)))
    try:
        running = start_loops(
            target_factory,
            mode="standalone",
            concurrency=concurrency,
            once=args.once,
            only=getattr(args, "only", None),
            without=getattr(args, "without", None),
        )
    except LoopSelectionError as exc:
        print(f"worker: {exc}", file=sys.stderr)
        return 2
    target = target_factory()
    target_label = (
        target.describe() if hasattr(target, "describe") else str(target)
    )
    print(
        f"worker: polling on {target_label} (turn workers: {concurrency})"
    )
    print("worker: enabled loops: " + ", ".join(running.enabled))
    if running.disabled:
        detail = ", ".join(
            f"{name} ({running.reasons.get(name, 'disabled')})"
            for name in running.disabled
        )
        print("worker: disabled loops: " + detail)
    import signal
    import threading

    from polyopus.workers.shutdown import shutdown_workers

    crew = running.threads
    shutdown_requested = threading.Event()

    def _on_signal(_signum: int, _frame: object) -> None:
        running.stop.set()
        shutdown_requested.set()

    handlers: dict[int, object] = {}
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            handlers[int(sig)] = signal.getsignal(sig)
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass
    try:
        while not shutdown_requested.wait(0.5):
            if not any(t.is_alive() for t in crew):
                break
    finally:
        report = shutdown_workers(
            target_factory(),
            stop=running.stop,
            threads=crew,
            reason="signal" if shutdown_requested.is_set() else "worker_exit",
            grace_seconds=settings.shutdown_grace_seconds,
            join_timeout_seconds=settings.shutdown_join_timeout_seconds,
        )
        for sig_num, old in handlers.items():
            try:
                signal.signal(sig_num, old)  # type: ignore[arg-type]
            except (ValueError, OSError, TypeError):
                pass
    print(f"worker: stopped ({report.reason})")
    return 0


def _policy_conn() -> sqlite3.Connection:
    from polyopus.platform.db import migrator as m

    settings = load_settings()
    conn = m.connect(settings.resolved_db_path())
    m.apply(conn, m.discover(MIGRATIONS_DIR))
    return conn


def cmd_policy(args: argparse.Namespace) -> int:
    """`poly policy show|publish|rollback|dry-run` (V05-12)."""
    import json as _json

    from polyopus.domains.policy import service as policy

    conn = _policy_conn()
    try:
        if args.action == "show":
            rules, version, source = policy.resolve_rules(conn)
            print(f"active: version={version} source={source} rules={len(rules)}")
            for rule in rules:
                print(f"  [{rule.priority:>3}] {rule.rid}: {rule.effect} {rule.when}")
        elif args.action == "publish":
            rows = _json.loads(Path(args.file).read_text(encoding="utf-8"))
            rules = [policy.rule_from_dict(row) for row in rows]
            out = policy.publish(conn, rules, by=os.environ.get("USERNAME") or "cli")
            print(f"published: version={out['version']} rules={out['rules']}")
        elif args.action == "rollback":
            out = policy.rollback(conn, int(args.to), by="cli")
            print(f"rolled back: version={out['version']}")
        elif args.action == "dry-run":
            samples = _json.loads(Path(args.file).read_text(encoding="utf-8"))
            version = int(args.version) if args.version else None
            out = policy.dry_run(conn, samples, version=version)
            print(f"dry-run: version={out['version']} counts={out['counts']}")
            for result in out["results"]:
                print(f"  {result['tool']}: {result['effect']} ({result['reason']})")
        return 0
    finally:
        conn.close()


def cmd_eval(args: argparse.Namespace) -> int:
    """`poly eval --gate` (V1-17) or the V05-13 dry-run."""
    if args.gate:
        from polyopus.eval import harness

        baseline = Path(args.baseline) if args.baseline else None
        return harness.run_gate(baseline)

    if not args.dry_run or not args.source:
        print("eval: pass --gate, or --dry-run with --source <id>")
        return 2
    from polyopus.domains.intake import assessment
    from polyopus.platform.events.store import EventStore

    conn = _policy_conn()
    try:
        counts = assessment.eval_dry_run(
            conn, EventStore(conn), args.source, hours=args.hours
        )
        total = sum(counts.values())
        print(f"dry-run: source={args.source} triggers={total} counts={counts}")
        print("no tickets were opened")
        return 0
    finally:
        conn.close()


def cmd_backup(args: argparse.Namespace) -> int:
    """`poly backup`: SQLite snapshot + workspace/artifacts manifest."""
    import json as _json

    from polyopus.domains.backup import service as backup
    from polyopus.platform.db import migrator as m

    settings = load_settings()
    conn = m.connect(settings.resolved_db_path())
    try:
        m.apply(conn, m.discover(MIGRATIONS_DIR))
        wanted = {item.strip() for item in args.include.split(",") if item.strip()}
        includes = {
            "db": True,
            "workspace": "workspace" in wanted,
            "artifacts": "artifacts" in wanted,
        }
        offsite = backup.offsite_from_settings(settings)
        if args.offsite_dir:
            offsite["offsite_dir"] = Path(args.offsite_dir)
        result = backup.create_backup(
            conn, db_path=settings.resolved_db_path(),
            data_dir=Path(settings.data_dir),
            workspace_dir=Path(settings.workspace_dir), includes=includes,
            auto=args.auto, secret_key=settings.secret_key, **offsite,
        )
        print(_json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        conn.close()


def cmd_restore(args: argparse.Namespace) -> int:
    """`poly restore <backup_id>`: checksum + schema check, then DB restore."""
    import json as _json

    from polyopus.domains.backup import service as backup
    from polyopus.platform.db import migrator as m

    settings = load_settings()
    conn = m.connect(settings.resolved_db_path())
    try:
        result = backup.restore_backup(
            conn, args.backup_id, workspace_dir=Path(settings.workspace_dir),
            data_dir=Path(settings.data_dir),
            offsite_dir=settings.backup_offsite_dir,
            secret_key=settings.secret_key,
        )
        print(_json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        conn.close()


def cmd_audit(args: argparse.Namespace) -> int:
    """`poly audit verify`: verify the tamper-evident audit hash chain."""
    import json as _json

    from polyopus.domains.audit import service as audit

    settings = load_settings()
    conn = connect(settings.resolved_db_path())
    try:
        apply(conn, discover(MIGRATIONS_DIR))
        if args.audit_action != "verify":
            print(f"unknown audit action: {args.audit_action}", file=sys.stderr)
            return 2
        report = audit.verify_chain(conn, tenant_id=args.tenant)
        print(_json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    finally:
        conn.close()


def cmd_secrets(args: argparse.Namespace) -> int:
    """`poly secrets rotate|verify`: keyring batch migration and validation."""
    import json as _json

    from polyopus.domains.audit import service as audit
    from polyopus.platform.security.keyring_rotation import (
        rotate_database_secrets,
        verify_database_secrets,
    )

    settings = load_settings()
    conn = connect(settings.resolved_db_path())
    try:
        apply(conn, discover(MIGRATIONS_DIR))
        if args.secrets_action == "rotate":
            report = rotate_database_secrets(
                conn, settings.secret_key, dry_run=bool(args.dry_run),
            )
            if not args.dry_run:
                audit.record(
                    conn,
                    action="secret.rotated",
                    result="ok" if not report["errors"] else "error",
                    tenant_id="default",
                    actor_id="cli",
                    resource_type="secret",
                    resource_id="all",
                    detail={
                        "scope": "all",
                        "activeKeyId": report["activeKeyId"],
                        "activeKeyVersion": report["activeKeyVersion"],
                        "scanned": report["scanned"],
                        "rotated": report["rotated"],
                        "skipped": report["skipped"],
                        "errorCount": len(report["errors"]),
                    },
                )
                conn.commit()
        else:
            report = verify_database_secrets(conn, settings.secret_key)
        print(_json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if not report["errors"] else 1
    finally:
        conn.close()


def cmd_db(args: argparse.Namespace) -> int:
    """`poly db compare|shadow|sync|verify|rollback|migrate-pg` (LV2-02)."""
    import json as _json

    from polyopus.platform.db import dual_run
    from polyopus.platform.db.connection import (
        DatabaseConnectionError,
        open_connection,
    )

    action = args.db_action
    try:
        if action in ("compare", "shadow", "sync"):
            source = open_connection(args.source, readonly=(action != "sync"))
            target = open_connection(
                args.target, readonly=(action != "sync"),
            )
            try:
                if action == "compare":
                    tables = [
                        item.strip() for item in (args.tables or "").split(",")
                        if item.strip()
                    ] or None
                    result = dual_run.compare_databases(
                        source, target, tables=tables,
                    )
                    ok = bool(result["ok"])
                elif action == "shadow":
                    queries = list(args.query or [])
                    if args.query_file:
                        text = Path(args.query_file).read_text(encoding="utf-8")
                        queries.extend(
                            item.strip() for item in text.split(";") if item.strip()
                        )
                    result = dual_run.shadow_read(source, target, queries)
                    ok = bool(result["ok"])
                else:
                    tables = [
                        item.strip() for item in (args.tables or "").split(",")
                        if item.strip()
                    ] or None
                    result = dual_run.sync_to_target(
                        source, target, tables=tables, dry_run=bool(args.dry_run),
                    )
                    ok = True
            finally:
                source.close()
                target.close()
        elif action == "verify":
            result = dual_run.verify_sqlite_rollback(
                args.sqlite, migrations_dir=MIGRATIONS_DIR,
            )
            ok = bool(result["ready"])
        elif action == "rollback":
            verify = dual_run.verify_sqlite_rollback(
                args.sqlite, migrations_dir=MIGRATIONS_DIR,
            )
            changed = None
            if verify["ready"] and args.config:
                changed = dual_run.rollback_config_to_sqlite(
                    args.config, sqlite_path=args.sqlite,
                    secret_key=str(load_settings().secret_key),
                )
            result = {
                "verify": verify, "configUpdated": changed is not None,
                "config": args.config,
            }
            ok = bool(verify["ready"])
        else:  # migrate-pg
            migrations = discover(MIGRATIONS_DIR, dialect="postgresql")
            if args.sql:
                print(render(migrations), end="")
                return 0
            conn = open_connection(args.url, readonly=bool(args.check))
            try:
                if args.check:
                    pend = pending(conn, migrations)
                    result = {
                        "ok": not pend,
                        "pending": [item.path.name for item in pend],
                        "total": len(migrations),
                    }
                    ok = not pend
                else:
                    applied_now = apply(conn, migrations)
                    result = {
                        "ok": True,
                        "applied": [item.path.name for item in applied_now],
                        "total": len(migrations),
                    }
                    ok = True
            finally:
                conn.close()
    except DatabaseConnectionError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 3
    except MigratorError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    print(_json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if args.json_out:
        Path(args.json_out).write_text(
            _json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="poly", description="PolyOpus CLI")
    parser.add_argument("--version", action="version", version=f"poly {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check local environment (5 checks)")
    doctor.set_defaults(func=cmd_doctor)

    ev = sub.add_parser("eval", help="deterministic eval gate / assessment dry-run")
    ev.add_argument("--gate", action="store_true",
                    help="run the four v1.0 eval suites and enforce the baseline")
    ev.add_argument("--baseline", default=None, help="baseline JSON path")
    ev.add_argument("--dry-run", action="store_true",
                    help="judge and write dispositions without opening tickets")
    ev.add_argument("--source", default=None, help="source id (src_...)")
    ev.add_argument("--hours", type=int, default=24, help="lookback window")
    ev.set_defaults(func=cmd_eval)

    agents = sub.add_parser("agents", help="agent maintenance")
    agents_sub = agents.add_subparsers(dest="agents_action", required=True)
    agents_sync = agents_sub.add_parser(
        "sync-workspace", help="mirror agent files into the workspace draft",
    )
    agents_sync.set_defaults(func=cmd_agents_sync)

    migrate = sub.add_parser("migrate", help="apply database migrations")
    migrate.add_argument("--sql", action="store_true", help="print SQL instead of applying")
    migrate.add_argument("--check", action="store_true", help="report pending migrations only")
    migrate.set_defaults(func=cmd_migrate)

    policy = sub.add_parser("policy", help="policy bundles: show/publish/rollback/dry-run")
    policy_sub = policy.add_subparsers(dest="action", required=True)
    policy_show = policy_sub.add_parser("show", help="print the resolved active rules")
    policy_show.set_defaults(func=cmd_policy)
    policy_publish = policy_sub.add_parser("publish", help="publish a rules JSON as the next version")
    policy_publish.add_argument("--file", required=True, help="rules JSON file")
    policy_publish.set_defaults(func=cmd_policy)
    policy_rollback = policy_sub.add_parser("rollback", help="re-activate a previous version (LKG)")
    policy_rollback.add_argument("--to", required=True, help="target version")
    policy_rollback.set_defaults(func=cmd_policy)
    policy_dry = policy_sub.add_parser("dry-run", help="evaluate samples without touching the gate")
    policy_dry.add_argument("--file", required=True, help="samples JSON file")
    policy_dry.add_argument("--version", default=None, help="evaluate this version (default: resolved)")
    policy_dry.set_defaults(func=cmd_policy)

    recover = sub.add_parser("recover", help="resume runs whose lease expired")
    recover.add_argument("--owner", default="cli")
    recover.add_argument("--delay", type=float, default=0.0)
    recover.set_defaults(func=cmd_recover)

    serve = sub.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--reload", action="store_true")
    serve.add_argument("--no-worker", action="store_true",
                       help="do not embed the turn worker (run `poly worker` separately)")
    serve.set_defaults(func=cmd_serve)

    worker = sub.add_parser(
        "worker",
        help="run the same background loops as embedded serve (standalone)",
    )
    worker.add_argument("--once", type=int, default=None,
                        help="limit turns/tickets/intake batches per worker")
    worker.add_argument(
        "--concurrency", type=int, default=1,
        help="turn worker threads (1-32); same-thread turns stay serialized",
    )
    worker.add_argument(
        "--only", action="append", default=[], metavar="LOOPS",
        help="comma-separated loop names to run (default: all)",
    )
    worker.add_argument(
        "--without", action="append", default=[], metavar="LOOPS",
        help="comma-separated loop names to disable",
    )
    worker.set_defaults(func=cmd_worker)

    backup = sub.add_parser("backup", help="create a consistent backup")
    backup.add_argument("--include", default="db,workspace,artifacts",
                        help="comma list: db,workspace,artifacts")
    backup.add_argument("--auto", action="store_true", help="mark as auto backup")
    backup.add_argument(
        "--offsite-dir", default=None,
        help="replicate the encrypted backup to this offsite directory",
    )
    backup.set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="restore a backup by id")
    restore.add_argument("backup_id", help="bk_... id from `poly backup`")
    restore.set_defaults(func=cmd_restore)

    audit = sub.add_parser("audit", help="audit log maintenance")
    audit_sub = audit.add_subparsers(dest="audit_action", required=True)
    audit_verify = audit_sub.add_parser(
        "verify", help="verify the append-only audit hash chain",
    )
    audit_verify.add_argument("--tenant", default=None)
    audit_verify.set_defaults(func=cmd_audit)

    secrets = sub.add_parser("secrets", help="keyring rotation/verification")
    secrets_sub = secrets.add_subparsers(dest="secrets_action", required=True)
    secrets_rotate = secrets_sub.add_parser(
        "rotate", help="re-encrypt stored secrets with the active key",
    )
    secrets_rotate.add_argument("--dry-run", action="store_true")
    secrets_rotate.set_defaults(func=cmd_secrets)
    secrets_verify = secrets_sub.add_parser(
        "verify", help="verify all stored secrets decrypt with the keyring",
    )
    secrets_verify.set_defaults(func=cmd_secrets)

    db = sub.add_parser("db", help="SQLite/PostgreSQL dual-run and rollback tools")
    db_sub = db.add_subparsers(dest="db_action", required=True)
    db_compare = db_sub.add_parser("compare", help="compare row sets per table")
    db_compare.add_argument("--source", required=True)
    db_compare.add_argument("--target", required=True)
    db_compare.add_argument("--tables", default=None)
    db_compare.add_argument("--json-out", default=None)
    db_compare.set_defaults(func=cmd_db)
    db_shadow = db_sub.add_parser("shadow", help="compare read query results")
    db_shadow.add_argument("--source", required=True)
    db_shadow.add_argument("--target", required=True)
    db_shadow.add_argument("--query", action="append", default=None)
    db_shadow.add_argument("--query-file", default=None)
    db_shadow.add_argument("--json-out", default=None)
    db_shadow.set_defaults(func=cmd_db)
    db_sync = db_sub.add_parser("sync", help="sync source rows into target")
    db_sync.add_argument("--source", required=True)
    db_sync.add_argument("--target", required=True)
    db_sync.add_argument("--tables", default=None)
    db_sync.add_argument("--dry-run", action="store_true")
    db_sync.add_argument("--json-out", default=None)
    db_sync.set_defaults(func=cmd_db)
    db_verify = db_sub.add_parser("verify", help="verify SQLite rollback readiness")
    db_verify.add_argument("--sqlite", required=True)
    db_verify.add_argument("--json-out", default=None)
    db_verify.set_defaults(func=cmd_db)
    db_rollback = db_sub.add_parser("rollback", help="verify SQLite and reset config")
    db_rollback.add_argument("--sqlite", required=True)
    db_rollback.add_argument("--config", default=None)
    db_rollback.add_argument("--json-out", default=None)
    db_rollback.set_defaults(func=cmd_db)
    db_pg = db_sub.add_parser("migrate-pg", help="apply PG twin migrations")
    db_pg.add_argument("--url", required=True)
    db_pg.add_argument("--check", action="store_true")
    db_pg.add_argument("--sql", action="store_true")
    db_pg.add_argument("--json-out", default=None)
    db_pg.set_defaults(func=cmd_db)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result

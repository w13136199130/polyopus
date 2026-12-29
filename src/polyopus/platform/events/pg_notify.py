"""Cross-process SSE wake-ups via PostgreSQL LISTEN/NOTIFY (LV2-02).

SQLite deployments keep the in-process EventBus plus bounded DB polling.
PostgreSQL deployments publish thread ids on one NOTIFY channel after an
event commit; a bridge connection LISTENs and wakes local SSE followers via
the same EventBus. The events table remains the single source of truth:
NOTIFY is only a wake-up hint and lost notifications are covered by polling.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from polyopus.platform.db.connection import (
    DatabaseConnectionError,
    driver_available,
)
from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection
from polyopus.platform.events.bus import EventBus, bus
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.events")

NOTIFY_CHANNEL = "polyopus_thread_events"
IDENT = "polyopus-thread-events"


def notify_payload(thread_id: str) -> str:
    return json.dumps({"threadId": str(thread_id)}, ensure_ascii=False)


def pg_notify(conn: Any, thread_id: str) -> bool:
    """Publish a transaction hint on PostgreSQL; no-op on SQLite."""
    if dialect_of_connection(conn) != POSTGRESQL:
        return False
    placeholder = "?" if getattr(conn, "dialect", None) == POSTGRESQL else "%s"
    try:
        conn.execute(
            f"SELECT pg_notify({placeholder}, {placeholder})",
            (NOTIFY_CHANNEL, notify_payload(thread_id)),
        )
        if hasattr(conn, "commit") and not getattr(conn, "in_transaction", False):
            conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001 - wake-ups must not break appends
        tlog.log(logger, 30, "pg_notify_failed", error=str(exc)[:200])
        return False


class PgNotifyListener:
    """Background LISTEN bridge feeding the in-process EventBus."""

    def __init__(
        self,
        dsn: str,
        *,
        channel: str = NOTIFY_CHANNEL,
        bus_: EventBus | None = None,
        poll_seconds: float = 1.0,
    ) -> None:
        self.dsn = dsn
        self.channel = channel
        self.bus = bus_ or bus
        self.poll_seconds = max(0.05, float(poll_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False
        self.received = 0
        self.last_error = ""

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if not driver_available():
            raise DatabaseConnectionError(
                "PG_DRIVER_MISSING",
                "PostgreSQL LISTEN/NOTIFY requires psycopg",
            )
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="pg-notify-listener",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        try:
            import importlib

            psycopg = importlib.import_module("psycopg")
            dict_row = importlib.import_module("psycopg.rows").dict_row

            conn = psycopg.connect(
                self.dsn, autocommit=True, row_factory=dict_row,
            )
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:300]
            tlog.log(logger, 30, "pg_notify_connect_failed", error=self.last_error)
            return
        try:
            conn.cursor().execute(f"LISTEN {self.channel}")
            self.connected = True
            while not self._stop.is_set():
                got = False
                for notification in conn.notifies(
                    timeout=self.poll_seconds,
                ):
                    got = True
                    self.received += 1
                    payload = notification.payload
                    thread_id = ""
                    try:
                        parsed = json.loads(payload)
                        if isinstance(parsed, dict):
                            thread_id = str(parsed.get("threadId") or "")
                    except (TypeError, ValueError):
                        thread_id = str(payload or "")
                    if thread_id:
                        self.bus.notify(thread_id)
                if not got:
                    time.sleep(0.01)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:300]
            tlog.log(logger, 30, "pg_notify_listener_failed", error=self.last_error)
        finally:
            self.connected = False
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def start_listener(
    dsn: str, *, channel: str = NOTIFY_CHANNEL,
) -> PgNotifyListener:
    listener = PgNotifyListener(dsn, channel=channel)
    listener.start()
    return listener


__all__ = [
    "IDENT",
    "NOTIFY_CHANNEL",
    "PgNotifyListener",
    "notify_payload",
    "pg_notify",
    "start_listener",
]

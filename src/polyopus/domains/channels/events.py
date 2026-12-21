"""Channel event ingress (P1-09 split from service, P2-10 adapter-driven).

Provider verification/parsing is delegated to the registered
:class:`~polyopus.domains.channels.adapters.base.ChannelAdapter`. For
compatibility, Feishu verification helpers remain exported from this module
and from :mod:`polyopus.domains.channels.service`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any, cast

from polyopus.domains.channels import routing as channel_routing
from polyopus.domains.channels.adapters import get_adapter
from polyopus.domains.channels.adapters.feishu import (
    EVENT_MAX_AGE_SECONDS as EVENT_MAX_AGE_SECONDS,
)
from polyopus.domains.channels.adapters.feishu import (
    _clean_text as _clean_text,
)
from polyopus.domains.channels.adapters.feishu import (
    _decrypt_event as _decrypt_event,
)
from polyopus.domains.channels.adapters.feishu import (
    _event_token as _event_token,
)
from polyopus.domains.channels.adapters.feishu import (
    _stale_event as _stale_event,
)
from polyopus.domains.channels.commands import (
    _handle_card_action,
    _handle_command,
    _parse_command,
)
from polyopus.domains.channels.transport import (
    _channel,
    _config,
    _record_message,
)
from polyopus.domains.intake import service as intake
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore


def _source_of(
    conn: sqlite3.Connection, tenant_id: str, row: sqlite3.Row,
) -> sqlite3.Row:
    source_id = str(_config(row).get("source_id") or "")
    source = conn.execute(
        "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
        (tenant_id, source_id),
    ).fetchone()
    if source is None:
        raise AppError("CHANNEL_NOT_CONFIGURED", details={"reason": "source"})
    return cast(sqlite3.Row, source)


def handle_event(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    channel_id: str,
    body: dict[str, Any],
    schedule: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Provider callback entrypoint driven by the channel's adapter."""
    row = _channel(conn, tenant_id, channel_id)
    if str(row["status"]) != "active":
        raise AppError("CHANNEL_DISABLED")
    adapter = get_adapter(str(row["kind"]))
    parsed = adapter.parse_event(row, body)
    if parsed.kind == "challenge":
        return {"challenge": parsed.challenge}
    if parsed.kind == "card_action":
        return _handle_card_action(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id,
            event=parsed.card_event, schedule=schedule,
        )
    if parsed.kind == "ignored":
        if parsed.ignored == "unsupported_event":
            return {"ignored": "unsupported_event", "eventType": parsed.event_type}
        return {"ignored": parsed.ignored}
    message = parsed.message
    if message is None:
        return {"ignored": "empty_message"}
    body = parsed.body
    from polyopus.domains.identity import source_actors as actor_service

    actor_ref = str(actor_service.ensure_actor(
        conn, tenant_id=tenant_id, source_kind=str(row["kind"]),
        external_id=message.actor, kind="human", commit=False,
    )["actorId"])
    if not message.addressed:
        _record_message(
            conn, tenant_id=tenant_id, channel_id=channel_id,
            direction="inbound", external_id=message.external_id,
            thread_id=None, ticket_id=None, actor_id=actor_ref,
            actor_kind="user", payload=body, status="ignored",
            error_code="no_mention",
        )
        return {"ignored": "no_mention"}

    if _parse_command(message.text) is not None:
        return _handle_command(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id, chat_id=message.chat_id,
            actor=message.actor, actor_id=actor_ref, text=message.text, body=body,
            external_id=message.external_id,
        )

    inserted = _record_message(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        direction="inbound", external_id=message.external_id,
        thread_id=None, ticket_id=None, actor_id=actor_ref,
        actor_kind="user", payload=body, status="received",
    )
    if not inserted:
        return {"duplicate": True, "externalId": message.external_id}

    route = channel_routing.resolve(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        thread_key=message.chat_id, text=message.text, actor=message.actor,
        mentions=message.mentions,
    )

    source = _source_of(conn, tenant_id, row)
    trigger_body = {
        "kind": f"{row['kind']}.message",
        "external_id": message.external_id,
        "thread_key": message.chat_id,
        "actor": {"id": message.actor, "kind": "user"},
        "text": message.text,
        "raw": body,
        "routing": route.to_dict(),
    }
    trigger_id, _key, duplicate = intake.receive(
        conn, store, source, trigger_body, headers_actor=message.actor,
    )
    if duplicate:
        return {"duplicate": True, "triggerId": trigger_id}
    ticket_id = intake.process(conn, store, source, trigger_id)
    thread_id = None
    if ticket_id:
        from polyopus.domains.tickets import service as tickets

        try:
            thread_id = tickets.thread_of_ticket(conn, ticket_id)
        except AppError:
            thread_id = None
        conn.execute(
            "UPDATE channel_messages SET ticket_id = ?, thread_id = ?"
            " WHERE tenant_id = ? AND channel_id = ? AND external_id = ?",
            (ticket_id, thread_id, tenant_id, channel_id, message.external_id),
        )
        conn.commit()
    return {
        "triggerId": trigger_id,
        "ticketId": ticket_id,
        "threadId": thread_id,
        "duplicate": False,
    }

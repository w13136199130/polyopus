"""Tickets facade (P1-09 split).

Implementation lives in ``common`` / ``lifecycle`` / ``budget`` / ``runner`` /
``watchdog``. This module re-exports the original surface so API routers,
workers, tests and monkeypatches keep working unchanged.
"""

from __future__ import annotations

from polyopus.domains.tickets.budget import (
    Budget as Budget,
)
from polyopus.domains.tickets.budget import (
    _budget_exceeded as _budget_exceeded,
)
from polyopus.domains.tickets.budget import (
    _budget_summary as _budget_summary,
)
from polyopus.domains.tickets.budget import (
    add_budget as add_budget,
)
from polyopus.domains.tickets.common import (
    EXECUTOR as EXECUTOR,
)
from polyopus.domains.tickets.common import (
    TENANT as TENANT,
)
from polyopus.domains.tickets.common import (
    _latest_human_message as _latest_human_message,
)
from polyopus.domains.tickets.common import (
    _now as _now,
)
from polyopus.domains.tickets.common import (
    _release_subscriptions as _release_subscriptions,
)
from polyopus.domains.tickets.common import (
    _tenant_of_ticket as _tenant_of_ticket,
)
from polyopus.domains.tickets.common import (
    _ticket as _ticket,
)
from polyopus.domains.tickets.common import (
    _usage_of_thread as _usage_of_thread,
)
from polyopus.domains.tickets.lifecycle import (
    create_manual as create_manual,
)
from polyopus.domains.tickets.lifecycle import (
    delete_ticket as delete_ticket,
)
from polyopus.domains.tickets.lifecycle import (
    finish_after_attention as finish_after_attention,
)
from polyopus.domains.tickets.lifecycle import (
    link_thread as link_thread,
)
from polyopus.domains.tickets.lifecycle import (
    post_human_message as post_human_message,
)
from polyopus.domains.tickets.lifecycle import (
    reassign as reassign,
)
from polyopus.domains.tickets.lifecycle import (
    rerun as rerun,
)
from polyopus.domains.tickets.lifecycle import (
    stop as stop,
)
from polyopus.domains.tickets.lifecycle import (
    thread_of_ticket as thread_of_ticket,
)
from polyopus.domains.tickets.lifecycle import (
    ticket_of_thread as ticket_of_thread,
)
from polyopus.domains.tickets.lifecycle import (
    update_ticket as update_ticket,
)
from polyopus.domains.tickets.lifecycle import (
    wake_thread_ticket as wake_thread_ticket,
)
from polyopus.domains.tickets.runner import (
    _default_engine_config as _default_engine_config,
)
from polyopus.domains.tickets.runner import (
    _enqueue_reply as _enqueue_reply,
)
from polyopus.domains.tickets.runner import (
    _open_attention as _open_attention,
)
from polyopus.domains.tickets.runner import (
    _record_report as _record_report,
)
from polyopus.domains.tickets.runner import (
    assign as assign,
)
from polyopus.domains.tickets.runner import (
    enqueue_assignment as enqueue_assignment,
)
from polyopus.domains.tickets.runner import (
    observe_assignments as observe_assignments,
)
from polyopus.domains.tickets.runner import (
    run_assignment as run_assignment,
)
from polyopus.domains.tickets.watchdog import (
    HEARTBEAT_STALE_SECONDS as HEARTBEAT_STALE_SECONDS,
)
from polyopus.domains.tickets.watchdog import (
    MAX_REQUEUES as MAX_REQUEUES,
)
from polyopus.domains.tickets.watchdog import (
    _insert_watchdog_alert as _insert_watchdog_alert,
)
from polyopus.domains.tickets.watchdog import (
    _open_watchdog_alert as _open_watchdog_alert,
)
from polyopus.domains.tickets.watchdog import (
    watchdog_scan as watchdog_scan,
)

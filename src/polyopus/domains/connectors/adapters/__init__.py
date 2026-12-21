"""Native connector adapter registry (D-07)."""

from __future__ import annotations

from polyopus.domains.connectors.adapters.base import (
    AdapterDiscovery,
    ConnectorAdapter,
    ConnectorToolSpec,
    pkce_challenge,
)
from polyopus.domains.connectors.adapters.feishu import FeishuAdapter
from polyopus.domains.connectors.adapters.github import GitHubAdapter
from polyopus.domains.connectors.adapters.imap import ImapAdapter

_ADAPTERS: dict[str, ConnectorAdapter] = {
    adapter.kind: adapter
    for adapter in (GitHubAdapter(), FeishuAdapter(), ImapAdapter())
}


def get_adapter(kind: str) -> ConnectorAdapter | None:
    return _ADAPTERS.get(kind)


def supported_kinds() -> tuple[str, ...]:
    return tuple(sorted(_ADAPTERS))


def list_adapters() -> tuple[ConnectorAdapter, ...]:
    return tuple(_ADAPTERS[kind] for kind in supported_kinds())


__all__ = [
    "AdapterDiscovery",
    "ConnectorAdapter",
    "ConnectorToolSpec",
    "get_adapter",
    "list_adapters",
    "pkce_challenge",
    "supported_kinds",
]

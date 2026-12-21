"""Channel adapter registry (P2-10).

Only adapters registered here are exposed by ``SUPPORTED_KINDS`` and accepted
by channel creation/callback endpoints. Future IM channels implement
``ChannelAdapter`` and call :func:`register_adapter` without touching ticket,
routing or outbound persistence code.
"""

from __future__ import annotations

from polyopus.domains.channels.adapters.base import (
    ChannelAdapter,
    ChannelDelivery,
    InboundEvent,
    InboundMessage,
)
from polyopus.domains.channels.adapters.feishu import FeishuAdapter
from polyopus.platform.errors import AppError

_ADAPTERS: dict[str, ChannelAdapter] = {}


def register_adapter(adapter: ChannelAdapter) -> None:
    kind = str(adapter.kind or "").strip()
    if not kind:
        raise ValueError("channel adapter kind is required")
    if kind in _ADAPTERS:
        raise ValueError(f"channel adapter already registered: {kind}")
    _ADAPTERS[kind] = adapter


def get_adapter(kind: str) -> ChannelAdapter:
    clean = str(kind or "").strip()
    adapter = _ADAPTERS.get(clean)
    if adapter is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "kind",
                "reason": "unsupported channel",
                "kind": clean,
                "supported": list(_ADAPTERS),
            },
        )
    return adapter


def supported_kinds() -> tuple[str, ...]:
    return tuple(_ADAPTERS)


def adapter_capabilities() -> list[dict[str, object]]:
    return [adapter.capabilities() for adapter in _ADAPTERS.values()]


register_adapter(FeishuAdapter())

__all__ = [
    "ChannelAdapter",
    "ChannelDelivery",
    "InboundEvent",
    "InboundMessage",
    "adapter_capabilities",
    "get_adapter",
    "register_adapter",
    "supported_kinds",
]

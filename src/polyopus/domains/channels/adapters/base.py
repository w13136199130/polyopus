"""Channel adapter contract shared by IM channel implementations (P2-10)."""

from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal


@dataclass(frozen=True)
class ChannelDelivery:
    ok: bool
    message_id: str = ""
    error: str | None = None


@dataclass(frozen=True)
class InboundMessage:
    external_id: str
    chat_id: str
    actor: str
    text: str
    chat_type: str = "p2p"
    addressed: bool = True
    mentions: tuple[str, ...] = ()


@dataclass(frozen=True)
class InboundEvent:
    kind: Literal["challenge", "card_action", "message", "ignored"]
    body: dict[str, Any] = field(default_factory=dict)
    event_type: str = ""
    challenge: str = ""
    card_event: dict[str, Any] = field(default_factory=dict)
    message: InboundMessage | None = None
    ignored: str | None = None


class ChannelAdapter(ABC):
    """One IM provider integration.

    Concrete adapters isolate provider-specific event verification/parsing,
    delivery, probe, and interactive-card payload formats from channel
    persistence/routing/ticket logic. Feishu is the first implementation.
    """

    kind: ClassVar[str]
    display_name: ClassVar[str]
    source_kind: ClassVar[str]

    @abstractmethod
    def capabilities(self) -> dict[str, Any]:
        """Return honest capability metadata for API/UI display."""

    @abstractmethod
    def source_name(self, display_name: str) -> str:
        """Name of the hidden backing source for a created channel."""

    @abstractmethod
    def validate_create(
        self, *, app_id: str, app_secret: str, verification_token: str,
    ) -> None:
        """Reject incomplete/misconfigured provider credentials before insert."""

    @abstractmethod
    def build_config(
        self, *, app_id: str, source_id: str, approvers: list[str],
    ) -> dict[str, Any]:
        """Provider-specific non-secret channel config."""

    @abstractmethod
    def build_credentials(
        self, *, app_secret: str, verification_token: str, encrypt_key: str,
    ) -> dict[str, str]:
        """Provider-specific encrypted credential payload."""

    @abstractmethod
    def parse_event(
        self, row: sqlite3.Row, body: dict[str, Any],
    ) -> InboundEvent:
        """Verify and normalize a provider callback payload."""

    @abstractmethod
    def send(
        self, row: sqlite3.Row, *, chat_id: str, text: str = "",
        card: dict[str, Any] | None = None,
    ) -> ChannelDelivery:
        """Send one text/card message to a chat."""

    @abstractmethod
    def update_card(
        self, row: sqlite3.Row, *, message_id: str, card: dict[str, Any],
    ) -> ChannelDelivery:
        """Update an already-sent interactive card in place."""

    @abstractmethod
    def probe(self, row: sqlite3.Row) -> ChannelDelivery:
        """Test provider credentials/auth (network call for real providers)."""

    @abstractmethod
    def approval_card(self, **kwargs: Any) -> dict[str, Any]:
        """Build a provider-native approval request card."""

    @abstractmethod
    def closed_card(self, **kwargs: Any) -> dict[str, Any]:
        """Build a provider-native terminal approval card."""

    @abstractmethod
    def result_card(self, **kwargs: Any) -> dict[str, Any]:
        """Build a provider-native task result card."""


__all__ = [
    "ChannelAdapter",
    "ChannelDelivery",
    "InboundEvent",
    "InboundMessage",
]

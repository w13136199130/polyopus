"""ModelGateway port + normalized delta types (docs/02 §5.1).

Providers translate vendor SDK/stream shapes into these types. The engine
only ever sees `ModelRequest`/`ModelDelta`/`ModelUsage`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Protocol

type FinishReason = Literal["stop", "length", "tool_calls", "error", "cancelled"]


@dataclass(frozen=True)
class ModelMetricsHooks:
    """Callbacks injected by the platform layer for observability.

    The kernel stays independent of ``platform``; production wiring passes the
    Prometheus metrics adapter while tests may omit it or supply a spy.
    """

    on_request: Callable[[str, str, float, float | None], None] | None = None
    on_retry: Callable[[str, str], None] | None = None


@dataclass(frozen=True)
class ToolCallMessagePart:
    """Assistant-message tool call (OpenAI shape)."""

    id: str
    name: str
    arguments_json: str


@dataclass(frozen=True)
class VisionImage:
    """O-20: display-derivative image attached to a vision request."""

    mime: str
    data_url: str
    name: str = ""
    attachment_id: str = ""


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCallMessagePart, ...] = ()
    tool_call_id: str | None = None
    # DeepSeek thinking models require the assistant reasoning to be passed
    # back on the next turn, including when the message carries tool calls.
    reasoning_content: str | None = None
    # O-20: only populated for user messages when the resolved model declares
    # supports_vision; images are <=2048px display derivatives.
    images: tuple[VisionImage, ...] = ()


@dataclass(frozen=True)
class ReasoningConfig:
    effort: Literal["low", "medium", "high", "max"] = "medium"


@dataclass(frozen=True)
class ModelCaps:
    max_input_tokens: int = 32_000
    max_output_tokens: int = 4_096
    supports_tools: bool = False
    supports_vision: bool = False
    supports_json: bool = False
    supports_audio: bool = False
    supports_reasoning: bool = False
    allow_disable_reasoning: bool = True
    reasoning_effort: Literal["auto", "off", "low", "medium", "high", "max"] = "auto"
    reasoning_levels: tuple[str, ...] = ()
    reasoning_protocol: str = "auto"
    reasoning_strength_type: str = "effort"
    cache_style: Literal["anthropic", "openai", "none"] = "none"
    # O-20 vision limits (only used when supports_vision is true).
    max_images: int = 4
    max_image_bytes: int = 4_000_000


@dataclass(frozen=True)
class ToolSpec:
    """OpenAI function-tool shape; providers translate as needed."""

    name: str
    description: str
    parameters_json_schema: dict[str, Any] = field(default_factory=dict)
    # V05-17: async tools return a handle immediately; the result arrives as
    # a `tool.async_completed` event carrying the original turn_id.
    execution: Literal["sync", "async"] = "sync"
    timeout_seconds: float = 300.0
    # G-CAP-02 tool governance: read-only/idempotent results can be cached for
    # this many seconds, actual invocations are token-bucket limited per
    # minute, and cost_micros is charged to usage_ledger on cache misses.
    cache_ttl_seconds: float = 0.0
    rate_limit_per_minute: int = 0
    cost_micros: int = 0


@dataclass(frozen=True)
class ModelRequest:
    model: str
    messages: tuple[ChatMessage, ...]
    temperature: float = 0.7
    max_output_tokens: int = 2_048
    response_format: Literal["text", "json_object"] | None = None
    reasoning: ReasoningConfig | None = None
    tools: tuple[ToolSpec, ...] = ()
    tenant_id: str = "default"
    trace_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TextDelta:
    text: str
    kind: ClassVar[str] = "text"


@dataclass(frozen=True)
class ReasoningDelta:
    """Thinking-model reasoning stream; kept out of the user-visible message."""

    text: str
    kind: ClassVar[str] = "reasoning"


@dataclass(frozen=True)
class ToolCallDelta:
    """One complete tool call (providers accumulate streamed fragments)."""

    id: str
    name: str
    arguments_json: str
    kind: ClassVar[str] = "tool_call"


@dataclass(frozen=True)
class UsageDelta:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cached_write_tokens: int = 0
    kind: ClassVar[str] = "usage"


@dataclass(frozen=True)
class FinishDelta:
    reason: FinishReason
    kind: ClassVar[str] = "finish"


type ModelDelta = TextDelta | ReasoningDelta | ToolCallDelta | UsageDelta | FinishDelta


class ModelGateway(Protocol):
    def stream(self, req: ModelRequest) -> AsyncIterator[ModelDelta]: ...

    def capabilities(self, model: str) -> ModelCaps: ...


class ModelUnavailableError(RuntimeError):
    """Provider/network/auth failure; carries a stable error code.

    ``failure_kind`` is a coarse classification used by health routing and
    metrics: rate_limit / auth / timeout / network / upstream / content /
    client / unknown. ``status_code`` and ``retry_after`` are optional
    provider hints; existing callers may omit them.
    """

    def __init__(
        self,
        code: str,
        message: str,
        retryable: bool = False,
        *,
        failure_kind: str = "unknown",
        status_code: int | None = None,
        retry_after: float | None = None,
        local_rate_limit: bool = False,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.retryable = retryable
        self.failure_kind = failure_kind
        self.status_code = status_code
        self.retry_after = retry_after
        # P1-08: a configured local bucket is expected backpressure, not a
        # provider outage; routing must not open the health circuit for it.
        self.local_rate_limit = local_rate_limit

"""Minimal OpenTelemetry tracing (M1-04).

A tracer is created from a local provider (not the global singleton) so tests
can install an in-memory exporter without fighting OTel's one-time setup.
Logs pick up the active span's trace id automatically.
"""

from __future__ import annotations

import logging
import os
import random
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from polyopus.platform.telemetry import log as tlog

_tracer: trace.Tracer | None = None
_provider: TracerProvider | None = None
_logger = logging.getLogger(__name__)

_OTLP_ENDPOINT_ENV = (
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
)


def configure(
    service_name: str = "polyopus",
    exporter: Any | None = None,
    *,
    batch: bool = False,
) -> TracerProvider:
    """(Re)create the tracer. Pass an exporter for tests or OTLP wiring."""
    global _tracer, _provider
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter is not None:
        processor = (
            BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter)
        )
        provider.add_span_processor(processor)
    _provider = provider
    _tracer = provider.get_tracer("polyopus")
    return provider


def _otlp_exporter_from_env() -> Any | None:
    endpoint = next(
        (os.environ.get(name, "").strip() for name in _OTLP_ENDPOINT_ENV
         if os.environ.get(name, "").strip()),
        "",
    )
    if not endpoint:
        return None
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
            OTLPSpanExporter,
        )
    except ImportError:
        _logger.warning(
            "OTLP endpoint configured but opentelemetry-exporter-otlp is not "
            "installed; spans stay local"
        )
        return None
    try:
        return OTLPSpanExporter(endpoint=endpoint)
    except Exception as exc:  # noqa: BLE001 - tracing must never block startup
        _logger.warning("failed to configure OTLP exporter: %s", exc)
        return None


def configure_from_env(service_name: str = "polyopus") -> TracerProvider:
    """Wire the OTLP HTTP exporter when configured and installed.

    Default is no external export (local provider only), so development and
    tests never leak telemetry to a third party.
    """
    exporter = _otlp_exporter_from_env()
    if exporter is None:
        if _provider is not None:
            return _provider
        return configure(service_name=service_name)
    return configure(service_name=service_name, exporter=exporter, batch=True)


def get_tracer() -> trace.Tracer:
    if _tracer is None:
        configure()
    assert _tracer is not None
    return _tracer


def current_trace_id() -> str | None:
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if not ctx.is_valid:
        return None
    return format(ctx.trace_id, "032x")


SLOW_SPAN_MS = 1000.0


def should_sample(
    *,
    error: bool = False,
    approval: bool = False,
    deny: bool = False,
    duration_ms: float = 0.0,
    ratio: float = 0.1,
    random_value: float | None = None,
) -> bool:
    """Trace sampling policy: errors/approvals/denies/slow spans always.

    Normal traffic is sampled at `ratio` (default 10%). `random_value` lets
    tests pin the roll without replacing the global RNG.
    """
    if error or approval or deny or duration_ms >= SLOW_SPAN_MS:
        return True
    roll = random.random() if random_value is None else random_value
    return roll < max(0.0, min(1.0, ratio))


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    """Start a span and bind its trace id to structured logs."""
    previous = tlog.get_trace_id()
    with get_tracer().start_as_current_span(name) as current:
        for key, value in attributes.items():
            current.set_attribute(key, value)
        ctx = current.get_span_context()
        if ctx.is_valid:
            tlog.set_trace_id(format(ctx.trace_id, "032x"))
        try:
            yield current
        finally:
            tlog.set_trace_id(previous)


def reset() -> None:
    global _tracer, _provider
    _tracer = None
    _provider = None


def memory_exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()

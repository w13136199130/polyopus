"""M0-20: JSON logs carry trace_id and structured fields."""

# covers: T-OPS-02

from __future__ import annotations

import io
import json
import logging

from polyopus.platform.telemetry import log as tlog


def test_json_log_contains_trace_and_fields() -> None:
    buf = io.StringIO()
    tlog.configure(level="INFO", stream=buf)
    trace_id = tlog.new_trace_id()
    tlog.set_trace_id(trace_id)
    try:
        tlog.log(tlog.get_logger("test"), logging.INFO, "turn.started", turn_id="tu1")
    finally:
        tlog.set_trace_id(None)

    payload = json.loads(buf.getvalue().strip())
    assert payload["trace_id"] == trace_id
    assert payload["event"] == "turn.started"
    assert payload["turn_id"] == "tu1"
    assert payload["level"] == "INFO"
    assert payload["ts"].endswith("Z")


def test_log_without_trace_omits_field() -> None:
    buf = io.StringIO()
    tlog.configure(level="INFO", stream=buf)
    tlog.set_trace_id(None)
    tlog.log(tlog.get_logger("test"), logging.WARNING, "no.trace")

    payload = json.loads(buf.getvalue().strip())
    assert "trace_id" not in payload
    assert payload["event"] == "no.trace"


def test_no_secret_like_fields_added() -> None:
    buf = io.StringIO()
    tlog.configure(level="INFO", stream=buf)
    tlog.set_trace_id(None)
    tlog.log(tlog.get_logger("test"), logging.INFO, "safe", tenant_id="default")

    payload = json.loads(buf.getvalue().strip())
    assert set(payload) == {"ts", "level", "logger", "event", "tenant_id"}


def test_sensitive_fields_are_redacted() -> None:
    buf = io.StringIO()
    tlog.configure(level="INFO", stream=buf)
    tlog.set_trace_id(None)
    tlog.log(
        tlog.get_logger("test"), logging.INFO, "auth",
        api_key="sk-secret", nested={"password": "pw", "user": "alice"},
    )
    payload = json.loads(buf.getvalue().strip())
    assert payload["api_key"] == "***"
    assert payload["nested"] == {"password": "***", "user": "alice"}
    assert "sk-secret" not in buf.getvalue()


def test_sensitive_values_are_redacted() -> None:
    buf = io.StringIO()
    tlog.configure(level="INFO", stream=buf)
    tlog.set_trace_id(None)
    tlog.log(
        tlog.get_logger("test"), logging.INFO,
        "call failed token=abc123456 for alice@example.com",
        detail="sk-1234567890abcdef",
    )
    raw = buf.getvalue()
    assert "abc123456" not in raw
    assert "alice@example.com" not in raw
    assert "sk-1234567890abcdef" not in raw
    payload = json.loads(raw.strip())
    assert payload["event"].startswith("call failed")
    assert payload["detail"] == "sk-***"

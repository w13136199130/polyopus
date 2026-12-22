"""Structured JSON logging with trace propagation (M0-20)."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar
from typing import Any, TextIO

from polyopus.platform.security import pii

_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)
_SENSITIVE_KEY = re.compile(
    r"(secret|token|password|passwd|api[_-]?key|authorization|cookie)", re.I
)
_SECRET_TEXT_PATTERNS = (
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), lambda _m: "sk-***"),
    (
        re.compile(r"(?i)bearer[ \t]+[A-Za-z0-9._-]{8,}"),
        lambda _m: "Bearer ***",
    ),
    (
        re.compile(
            r"(?i)(api[_-]?key|access[_-]?token|secret|password|token)"
            r"[ \t]*[:=][ \t]*[^\s\"',;}]+"
        ),
        lambda match: f"{match.group(1)}=***",
    ),
)


def _redact_text(value: str) -> str:
    text = pii.mask_pii(value)
    for pattern, repl in _SECRET_TEXT_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("***" if _SENSITIVE_KEY.search(str(key)) else _redact(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def new_trace_id() -> str:
    return "tr_" + uuid.uuid4().hex[:16]


def set_trace_id(trace_id: str | None) -> None:
    _trace_id.set(trace_id)


def get_trace_id() -> str | None:
    return _trace_id.get()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
            "level": record.levelname,
            "logger": record.name,
            "event": _redact_text(record.getMessage()),
        }
        trace_id = get_trace_id()
        if trace_id:
            payload["trace_id"] = trace_id
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(_redact(fields))
        if record.exc_info:
            payload["exc"] = _redact_text(
                self.formatException(record.exc_info)
            )
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure(level: str = "INFO", stream: TextIO | None = None) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    logger.log(level, event, extra={"fields": fields})

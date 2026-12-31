"""Gateway/provider: parsing, retries, registry, usage accounting."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from polyopus.domains.agents.models import Registry
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models import openai_compat
from polyopus.kernel.models.fake import FakeModel
from polyopus.kernel.models.openai_compat import OpenAICompatProvider, ProviderConfig
from polyopus.platform.db import migrator as m
from polyopus.platform.observability import metrics

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class _AsyncLines(httpx.AsyncByteStream):
    def __init__(
        self, lines: list[bytes], *, delay: float = 0.0,
        gate: asyncio.Event | None = None,
    ) -> None:
        self._lines = lines
        self._delay = delay
        self._gate = gate
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self._gate is not None:
            await self._gate.wait()
        for line in self._lines:
            if self._delay:
                await asyncio.sleep(self._delay)
            yield line
            await asyncio.sleep(0)

    async def aclose(self) -> None:
        self.closed = True


class _TruncatedAsyncLines(httpx.AsyncByteStream):
    """Yields some SSE lines, then the connection stalls mid-stream."""

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for line in self._lines:
            yield line
        raise httpx.ReadTimeout("stream stalled after partial output")

    async def aclose(self) -> None:
        self.closed = True


def _stream_provider(
    lines: list[bytes], *, delay: float = 0.0,
    gate: asyncio.Event | None = None,
    max_retries: int = 0,
) -> OpenAICompatProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_AsyncLines(lines, delay=delay, gate=gate),
        )

    return OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),
        max_retries=max_retries,
        hooks=metrics.MODEL_METRICS,
    )


async def _collect(provider: OpenAICompatProvider) -> list[gt.ModelDelta]:
    return [
        delta async for delta in provider.stream(
            gt.ModelRequest(
                model="m",
                messages=(gt.ChatMessage(role="user", content="hi"),),
            )
        )
    ]


def test_openai_stream_parse() -> None:
    sse = (
        'data: {"choices":[{"delta":{"content":"你"}}]}\n'
        'data: {"choices":[{"delta":{"content":"好"}}]}\n'
        'data: {"choices":[{"finish_reason":"stop"}],"usage":'
        '{"prompt_tokens":10,"completion_tokens":2,'
        '"prompt_tokens_details":{"cached_tokens":4}}}\n'
        "data: [DONE]\n"
    )
    provider = _stream_provider(sse.encode("utf-8").splitlines(keepends=True))
    deltas = asyncio.run(_collect(provider))
    texts = [d.text for d in deltas if isinstance(d, gt.TextDelta)]
    usage = [d for d in deltas if isinstance(d, gt.UsageDelta)]
    finish = [d for d in deltas if isinstance(d, gt.FinishDelta)]
    assert texts == ["你", "好"]
    assert usage and usage[0].input_tokens == 10 and usage[0].cached_tokens == 4
    assert finish and finish[0].reason == "stop"
    rendered = metrics.render()
    assert 'poly_model_requests_total{model="m",result="ok"}' in rendered
    assert "poly_model_first_token_seconds" in rendered
    assert "poly_model_duration_seconds" in rendered


def test_openai_reasoning_delta() -> None:
    sse = (
        'data: {"choices":[{"delta":{"reasoning_content":"先想"}}]}\n'
        'data: {"choices":[{"delta":{"content":"答案"}}]}\n'
        "data: [DONE]\n"
    )
    provider = _stream_provider(sse.encode("utf-8").splitlines(keepends=True))
    deltas = asyncio.run(_collect(provider))
    reasoning = [d.text for d in deltas if isinstance(d, gt.ReasoningDelta)]
    texts = [d.text for d in deltas if isinstance(d, gt.TextDelta)]
    assert reasoning == ["先想"]
    assert texts == ["答案"]


def test_reasoning_content_is_sent_back() -> None:
    """DeepSeek thinking mode rejects a follow-up that drops reasoning_content."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b"data: [DONE]\n",
        )

    provider = OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),
        hooks=metrics.MODEL_METRICS,
    )
    message = gt.ChatMessage(
        role="assistant",
        content="",
        reasoning_content="thinking...",
        tool_calls=(gt.ToolCallMessagePart(
            id="tc1", name="fs.write", arguments_json="{}"),),
    )

    async def run() -> None:
        async for _ in provider.stream(
            gt.ModelRequest(model="m", messages=(message,))
        ):
            pass

    asyncio.run(run())
    wire = seen["body"]
    assert isinstance(wire, dict)
    sent = wire["messages"][0]
    assert sent["reasoning_content"] == "thinking..."
    assert sent["tool_calls"][0]["function"]["name"] == "fs_write"
    assert seen["url"] == "http://x/v1/chat/completions"


def test_openai_retries_retryable_status_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(openai_compat, "BACKOFF", (0.0, 0.0, 0.0))
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                headers={"retry-after": "0", "content-type": "application/json"},
                content=b'{"error":"slow down"}',
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n'
                b"data: [DONE]\n"
            ),
        )

    provider = OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),
        max_retries=2,
        hooks=metrics.MODEL_METRICS,
    )
    deltas = asyncio.run(_collect(provider))
    assert calls == 2
    assert "".join(d.text for d in deltas if isinstance(d, gt.TextDelta)) == "ok"
    rendered = metrics.render()
    assert 'poly_model_retries_total{model="m",result="rate_limit"}' in rendered


def test_openai_retries_timeout_and_5xx_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(openai_compat, "BACKOFF", (0.0, 0.0, 0.0))
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, content=b"upstream down")
        if calls == 2:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n'
                b"data: [DONE]\n"
            ),
        )

    provider = OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),
        max_retries=3,
        hooks=metrics.MODEL_METRICS,
    )
    deltas = asyncio.run(_collect(provider))
    assert calls == 3
    assert "".join(d.text for d in deltas if isinstance(d, gt.TextDelta)) == "ok"
    rendered = metrics.render()
    assert 'poly_model_retries_total{model="m",result="upstream"}' in rendered
    assert 'poly_model_retries_total{model="m",result="timeout"}' in rendered


def test_openai_does_not_retry_after_partial_stream() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_TruncatedAsyncLines([
                b'data: {"choices":[{"delta":{"content":"half"}}]}\n',
            ]),
        )

    provider = OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),
        max_retries=3,
        hooks=metrics.MODEL_METRICS,
    )

    async def consume() -> tuple[list[gt.ModelDelta], gt.ModelUnavailableError | None]:
        deltas: list[gt.ModelDelta] = []
        error: gt.ModelUnavailableError | None = None
        try:
            async for delta in provider.stream(
                gt.ModelRequest(
                    model="m",
                    messages=(gt.ChatMessage(role="user", content="hi"),),
                )
            ):
                deltas.append(delta)
        except gt.ModelUnavailableError as exc:
            error = exc
        return deltas, error

    deltas, error = asyncio.run(consume())
    # A retry would replay the whole answer on top of the partial "half".
    assert calls == 1
    assert [d.text for d in deltas if isinstance(d, gt.TextDelta)] == ["half"]
    assert error is not None
    assert error.code == "MODEL_NOT_AVAILABLE"
    assert error.failure_kind == "timeout"
    assert error.retryable is False


def test_openai_error_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openai_compat, "BACKOFF", (0.0, 0.0, 0.0))

    async def error_of(
        handler: Any, *, max_retries: int = 0,
    ) -> gt.ModelUnavailableError:
        provider = OpenAICompatProvider(
            ProviderConfig(base_url="http://x/v1"),
            transport=httpx.MockTransport(handler),
            max_retries=max_retries,
            hooks=metrics.MODEL_METRICS,
        )
        try:
            async for _ in provider.stream(
                gt.ModelRequest(
                    model="m",
                    messages=(gt.ChatMessage(role="user", content="hi"),),
                )
            ):
                pass
        except gt.ModelUnavailableError as exc:
            return exc
        raise AssertionError("expected ModelUnavailableError")

    def status(code: int, headers: dict[str, str] | None = None) -> Any:
        return lambda request: httpx.Response(
            code, headers=headers or {}, content=b'{"error":"failed"}',
        )

    auth = asyncio.run(error_of(status(401)))
    assert auth.code == "PROVIDER_AUTH_FAILED"
    assert auth.failure_kind == "auth"
    assert auth.retryable is False
    assert auth.status_code == 401

    content = asyncio.run(error_of(status(400)))
    assert content.failure_kind == "content"
    assert content.retryable is False

    upstream = asyncio.run(error_of(status(500)))
    assert upstream.code == "MODEL_NOT_AVAILABLE"
    assert upstream.failure_kind == "upstream"
    assert upstream.retryable is True
    assert upstream.status_code == 500

    limited = asyncio.run(error_of(status(429, {"retry-after": "2"})))
    assert limited.code == "MODEL_NOT_AVAILABLE"
    assert limited.failure_kind == "rate_limit"
    assert limited.retry_after == 2.0

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    timed_out = asyncio.run(error_of(timeout))
    assert timed_out.code == "MODEL_NOT_AVAILABLE"
    assert timed_out.failure_kind == "timeout"
    assert timed_out.retryable is True

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    net = asyncio.run(error_of(network, max_retries=1))
    assert net.failure_kind == "network"
    assert net.retryable is True


def test_openai_streams_concurrently_and_closes_on_aclose() -> None:
    lines = [
        b'data: {"choices":[{"delta":{"content":"a"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"b"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"c"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"d"}}]}\n',
        b"data: [DONE]\n",
    ]
    created: list[_AsyncLines] = []

    def handler(request: httpx.Request) -> httpx.Response:
        stream = _AsyncLines(lines, delay=0.05)
        created.append(stream)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=stream,
        )

    provider = OpenAICompatProvider(
        ProviderConfig(base_url="http://x/v1"),
        transport=httpx.MockTransport(handler),
        hooks=metrics.MODEL_METRICS,
    )

    async def many() -> tuple[list[list[gt.ModelDelta]], float]:
        started = time.perf_counter()
        results = await asyncio.gather(
            *(_collect(provider) for _ in range(20)),
        )
        return list(results), time.perf_counter() - started

    streams, elapsed = asyncio.run(many())
    assert len(streams) == 20 and all(len(result) == 4 for result in streams)
    assert all(
        isinstance(delta, gt.TextDelta)
        for result in streams for delta in result
    )
    # 20 serial streams would take ~5s; concurrent streams stay bounded.
    assert elapsed < 1.5
    assert len(created) == 20 and all(stream.closed for stream in created)

    # Early consumer close must release the httpx stream too.
    created.clear()

    async def early_close() -> bool:
        agen = provider.stream(
            gt.ModelRequest(
                model="m",
                messages=(gt.ChatMessage(role="user", content="hi"),),
            )
        )
        first_delta = await anext(agen)
        assert isinstance(first_delta, gt.TextDelta)
        await agen.aclose()
        return created[-1].closed

    assert asyncio.run(early_close()) is True


def test_fake_model_matches_gateway_protocol() -> None:
    async def run() -> None:
        deltas = [
            d
            async for d in FakeModel(chunk_words=2).stream(
                gt.ModelRequest(
                    model="fake",
                    messages=(gt.ChatMessage(role="user", content="a b c d"),),
                )
            )
        ]
        texts = "".join(d.text for d in deltas if isinstance(d, gt.TextDelta))
        assert "echo[a]" in texts and "echo[d]" in texts
        usage = [d for d in deltas if isinstance(d, gt.UsageDelta)][0]
        assert usage.output_tokens >= 2

    asyncio.run(run())


NO_ENV = {"env_base_url": "", "env_api_key": "", "env_model": ""}


def test_registry_falls_back_to_fake(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    m.apply(conn, m.discover(MIGRATIONS))
    registry = Registry(conn, **NO_ENV)
    resolved = registry.resolve(None)
    assert resolved.fake is True
    conn.close()


def test_registry_uses_env_provider_first(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    m.apply(conn, m.discover(MIGRATIONS))
    registry = Registry(conn, env_base_url="http://local/v1", env_model="deepseek-chat")
    resolved = registry.resolve(None)
    assert resolved.fake is False
    assert resolved.model == "deepseek-chat"
    assert resolved.provider_id == "env"
    conn.close()


def test_registry_prefers_db_provider_over_env(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    m.apply(conn, m.discover(MIGRATIONS))
    now = 1
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url, status,"
        " models_json, created_at, updated_at) VALUES ('default','pv_1','local',"
        "'openai_compat','http://local/v1','authorized','[]',?,?)", (now, now))
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json) VALUES "
        "('m_1','pv_1','deepseek-chat',?)", ("{}",),
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json) VALUES "
        "('m_2','pv_1','deepseek-reasoner',?)", ("{}",),
    )
    conn.execute("UPDATE models SET is_default = 1 WHERE model_id = 'm_2'")
    conn.commit()
    registry = Registry(
        conn, env_base_url="http://env/v1", env_api_key="k",
        env_model="deepseek-flash",
    )
    resolved = registry.resolve(None)
    assert resolved.provider_id == "pv_1"
    assert resolved.model == "deepseek-reasoner"
    stale = registry.resolve("inactive-unknown-model")
    assert stale.provider_id == "pv_1"
    assert stale.model == "deepseek-reasoner"
    conn.execute("UPDATE providers SET enabled = 0 WHERE provider_id = 'pv_1'")
    conn.commit()
    fallback = registry.resolve(None)
    assert fallback.provider_id == "env"
    assert fallback.model == "deepseek-flash"
    conn.close()


def test_registry_reads_models_table(tmp_path: Path) -> None:
    conn: sqlite3.Connection = m.connect(tmp_path / "t.db")
    m.apply(conn, m.discover(MIGRATIONS))
    now = 1
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url, status,"
        " models_json, created_at, updated_at) VALUES ('default','pv_1','local',"
        "'openai_compat','http://local/v1','authorized','[]',?,?)", (now, now))
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json) VALUES "
        "('m_1','pv_1','qwen3',?)",
        (json.dumps({"max_input_tokens": 131072, "supports_tools": True}),),
    )
    conn.commit()
    registry = Registry(conn, **NO_ENV)
    resolved = registry.resolve("qwen3")
    assert resolved.fake is False
    assert resolved.caps.max_input_tokens == 131072
    assert resolved.caps.supports_tools is True
    conn.close()


def test_registry_legacy_empty_caps_allow_tools_but_explicit_false_stays_off(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "legacy-caps.db")
    m.apply(conn, m.discover(MIGRATIONS))
    now = 1
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " status, models_json, created_at, updated_at)"
        " VALUES ('default','pv_legacy','DeepSeek','openai_compat',"
        " 'http://local/v1','authorized','[]',?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, is_default)"
        " VALUES ('m_legacy','pv_legacy','deepseek-flash','{}',1)",
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, is_default)"
        " VALUES ('m_notools','pv_legacy','no-tool-model',"
        " '{\"supports_tools\": false}',0)",
    )
    conn.commit()
    try:
        registry = Registry(conn, **NO_ENV)
        assert registry.resolve("deepseek-flash").caps.supports_tools is True
        assert registry.resolve("no-tool-model").caps.supports_tools is False
        env_only = Registry(
            None, env_base_url="http://local/v1", env_api_key="k",
            env_model="deepseek-chat", allow_fake_model=False,
        )
        resolved_env = env_only.resolve(None)
        assert resolved_env.provider_id == "env"
        assert resolved_env.caps.supports_tools is True
    finally:
        conn.close()

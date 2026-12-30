"""P1-08: caps-aware fallback, deadlines, provider limits and accounting."""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.domains.agents import models as agents_models
from polyopus.domains.agents.models import Resolved
from polyopus.domains.conversations import text_assist
from polyopus.domains.intake import assessment
from polyopus.domains.memory import extractor as memory_extractor
from polyopus.domains.models import families
from polyopus.domains.models import router as model_router
from polyopus.domains.models import service as model_service
from polyopus.domains.orchestration import agent_runs, supervisor
from polyopus.domains.usage import service as usage
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models.health import (
    OPEN,
    HealthRegistry,
    default_registry,
    reset_health,
)
from polyopus.kernel.models.routing import ModelCandidate, RoutingGateway
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@pytest.fixture(autouse=True)
def _clean_health() -> Any:
    reset_health()
    yield
    reset_health()


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "p108.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


class _Gateway:
    def __init__(
        self,
        caps: gt.ModelCaps,
        *,
        text: str = "ok",
        provider_id: str = "stub-provider",
        delay: float = 0.0,
        slow_after: str | None = None,
    ) -> None:
        self.caps = caps
        self.text = text
        self.last_provider_id = provider_id
        self.last_model = "stub-model"
        self.delay = delay
        self.slow_after = slow_after
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return self.caps

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text=self.text)
        if self.slow_after is not None:
            await asyncio.sleep(self.delay)
            yield gt.TextDelta(text=self.slow_after)
        else:
            yield gt.UsageDelta(input_tokens=11, output_tokens=7)
            yield gt.FinishDelta(reason="stop")


def _collect(
    gateway: gt.ModelGateway, req: gt.ModelRequest | None = None,
) -> str:
    request = req or gt.ModelRequest(
        model="m",
        messages=(gt.ChatMessage(role="user", content="hi"),),
        max_output_tokens=64,
    )

    async def run() -> str:
        parts: list[str] = []
        async for delta in gateway.stream(request):
            if isinstance(delta, gt.TextDelta):
                parts.append(delta.text)
        return "".join(parts)

    return asyncio.run(run())


def test_fallback_skips_tools_vision_and_too_large_context() -> None:
    strong_caps = gt.ModelCaps(
        max_input_tokens=10_000, max_output_tokens=1_000,
        supports_tools=True, supports_vision=True,
    )
    weak_caps = gt.ModelCaps(
        max_input_tokens=64, max_output_tokens=100,
        supports_tools=False, supports_vision=False,
    )

    def route(req: gt.ModelRequest) -> tuple[RoutingGateway, _Gateway, _Gateway]:
        weak = _Gateway(weak_caps)
        strong = _Gateway(strong_caps)
        gateway = RoutingGateway([
            ModelCandidate("weak", "weak-model", weak, weak_caps),
            ModelCandidate("strong", "strong-model", strong, strong_caps),
        ])
        return gateway, weak, strong

    tool = gt.ToolSpec(
        name="demo", description="demo tool",
        parameters_json_schema={"type": "object", "properties": {}},
    )
    tool_req = gt.ModelRequest(
        model="weak-model", messages=(gt.ChatMessage(role="user", content="hi"),),
        tools=(tool,),
    )
    gateway, weak, strong = route(tool_req)
    assert _collect(gateway, tool_req) == "ok"
    assert not weak.requests and len(strong.requests) == 1
    assert gateway.last_model == "strong-model"
    assert gateway.attempt_log[0] == {
        "providerId": "weak", "model": "weak-model",
        "outcome": "skipped", "reason": "tools_unsupported",
    }

    image_req = gt.ModelRequest(
        model="weak-model",
        messages=(gt.ChatMessage(
            role="user", content="hi",
            images=(gt.VisionImage(
                mime="image/png", data_url="data:image/png;base64,AAAA",
            ),),
        ),),
    )
    gateway, weak, strong = route(image_req)
    assert _collect(gateway, image_req) == "ok"
    assert not weak.requests and len(strong.requests) == 1
    assert gateway.attempt_log[0]["reason"] == "vision_unsupported"

    long_req = gt.ModelRequest(
        model="weak-model",
        messages=(gt.ChatMessage(role="user", content="x" * 500),),
    )
    gateway, weak, strong = route(long_req)
    assert _collect(gateway, long_req) == "ok"
    assert not weak.requests and len(strong.requests) == 1
    assert gateway.attempt_log[0]["reason"] == "context_too_large"

    only_weak = RoutingGateway([
        ModelCandidate("weak", "weak-model", weak, weak_caps),
    ])
    with pytest.raises(gt.ModelUnavailableError) as exc:
        _collect(only_weak, tool_req)
    assert exc.value.code == "MODEL_CAPABILITY_MISMATCH"
    assert not weak.requests


def test_fallback_trimming_output_cap_is_explicit() -> None:
    caps = gt.ModelCaps(
        max_input_tokens=10_000, max_output_tokens=100,
        supports_tools=True, supports_vision=True,
    )
    weak = _Gateway(caps)
    gateway = RoutingGateway([
        ModelCandidate("weak", "weak-model", weak, caps),
    ])
    req = gt.ModelRequest(
        model="weak-model",
        messages=(gt.ChatMessage(role="user", content="hi"),),
        max_output_tokens=500,
    )
    async def run() -> None:
        async for _delta in gateway.stream(req):
            pass

    asyncio.run(run())
    assert weak.requests[0].max_output_tokens == 100
    assert gateway.attempt_log[0]["outputTrimmed"] is True
    assert gateway.attempt_log[0]["outcome"] == "completed"


def test_idle_timeout_preserves_partial_and_marks_attempt() -> None:
    slow = _Gateway(gt.ModelCaps(), slow_after="late", delay=0.2)
    gateway = RoutingGateway(
        [ModelCandidate("slow", "slow-model", slow, gt.ModelCaps())],
        idle_timeout_seconds=0.02, total_timeout_seconds=1.0,
    )

    async def run() -> tuple[list[str], gt.ModelUnavailableError | None]:
        parts: list[str] = []
        try:
            async for delta in gateway.stream(gt.ModelRequest(
                model="slow-model",
                messages=(gt.ChatMessage(role="user", content="hi"),),
            )):
                if isinstance(delta, gt.TextDelta):
                    parts.append(delta.text)
        except gt.ModelUnavailableError as exc:
            return parts, exc
        return parts, None

    parts, error = asyncio.run(run())
    assert parts == ["ok"]
    assert error is not None
    assert error.code == "MODEL_TIMEOUT"
    assert error.failure_kind == "timeout"
    assert gateway.attempt_log[0]["outcome"] == "timeout"
    assert gateway.attempt_log[0]["yielded"] is True


def _stub_provider(
    *, active: dict[str, int] | None = None, delay: float = 0.0,
) -> type[Any]:
    class StubProvider:
        def __init__(self, config: Any, hooks: Any = None) -> None:
            self.config = config
            self.hooks = hooks
            self._caps = gt.ModelCaps()

        def set_caps(self, model: str, caps: gt.ModelCaps) -> None:
            self._caps = caps

        def capabilities(self, model: str) -> gt.ModelCaps:
            return self._caps

        async def stream(
            self, req: gt.ModelRequest,
        ) -> AsyncIterator[gt.ModelDelta]:
            if active is not None:
                active["current"] += 1
                active["max"] = max(active["max"], active["current"])
            try:
                if delay:
                    await asyncio.sleep(delay)
                yield gt.TextDelta(text="ok")
                yield gt.UsageDelta(input_tokens=2, output_tokens=1)
                yield gt.FinishDelta(reason="stop")
            finally:
                if active is not None:
                    active["current"] -= 1

    return StubProvider


def _limited_provider(
    conn: sqlite3.Connection, *, name: str, rpm: int, concurrency: int,
) -> tuple[str, str]:
    created = model_service.create_provider(
        conn, tenant_id=TENANT, name=name, base_url="http://limit.local/v1",
        api_key="k", models=["limited-model"], secret_key="s",
        rate_limit_per_minute=rpm, max_concurrency=concurrency,
    )
    return (
        str(created["providerId"]), str(created["models"][0]["name"]),
    )


def test_provider_rpm_is_shared_and_explicitly_rate_limited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _db(tmp_path)
    try:
        provider_id, model = _limited_provider(
            conn, name="限流供应商", rpm=1, concurrency=0,
        )
        created = next(
            item for item in model_service.list_providers(conn)
            if item["providerId"] == provider_id
        )
        assert created["rateLimitPerMinute"] == 1
        assert created["maxConcurrency"] == 0
        monkeypatch.setattr(
            agents_models, "OpenAICompatProvider", _stub_provider(),
        )
        router = model_router.ModelRouter(
            conn, env_base_url="", env_api_key="", env_model="",
            health=HealthRegistry(), total_timeout_seconds=1,
            idle_timeout_seconds=1,
        )
        resolved = router.resolve(model)
        assert _collect(resolved.gateway) == "ok"
        with pytest.raises(gt.ModelUnavailableError) as exc:
            _collect(resolved.gateway)
        assert exc.value.code == "RATE_LIMITED"
        assert exc.value.failure_kind == "rate_limit"
        assert exc.value.retry_after and exc.value.retry_after >= 1
        # Local backpressure must not open the provider circuit: the next
        # call still reports RATE_LIMITED explicitly instead of unavailable.
        with pytest.raises(gt.ModelUnavailableError) as again:
            _collect(resolved.gateway)
        assert again.value.code == "RATE_LIMITED"
        attempts = getattr(resolved.gateway, "attempt_log", [])
        assert any(item["reason"] == "rate_limit" for item in attempts)
    finally:
        conn.close()


def test_provider_concurrency_is_shared_across_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _db(tmp_path)
    try:
        _provider_id, model = _limited_provider(
            conn, name="并发供应商", rpm=0, concurrency=1,
        )
        active = {"current": 0, "max": 0}
        monkeypatch.setattr(
            agents_models, "OpenAICompatProvider",
            _stub_provider(active=active, delay=0.12),
        )
        router = model_router.ModelRouter(
            conn, env_base_url="", env_api_key="", env_model="",
            health=HealthRegistry(), total_timeout_seconds=2,
            idle_timeout_seconds=2,
        )
        first = router.resolve(model)
        second = router.resolve(model)

        async def run() -> list[str]:
            return await asyncio.gather(
                _collect_async(first.gateway),
                _collect_async(second.gateway),
            )

        assert asyncio.run(run()) == ["ok", "ok"]
        assert active["max"] == 1
    finally:
        conn.close()


async def _collect_async(gateway: gt.ModelGateway) -> str:
    parts: list[str] = []
    async for delta in gateway.stream(gt.ModelRequest(
        model="m",
        messages=(gt.ChatMessage(role="user", content="hi"),),
    )):
        if isinstance(delta, gt.TextDelta):
            parts.append(delta.text)
    return "".join(parts)


def test_auxiliary_model_calls_are_accounted_with_actual_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _db(tmp_path)
    try:
        caps = gt.ModelCaps(
            max_input_tokens=1_000, max_output_tokens=200,
            supports_tools=True,
        )
        gateway = _Gateway(
            caps, text='{"items":[]}', provider_id="stub-provider",
        )
        gateway.last_model = "aux-model"
        for model_name in (
            "aux-model", "mem-model", "intake-model", "planner-model",
        ):
            usage.upsert_price(
                conn, model=model_name, currency="CNY",
                input_per_mtok=1000, output_per_mtok=2000,
            )

        class RegistryStub:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            def resolve(self, _hint: str | None = None) -> Resolved:
                return Resolved(
                    gateway=gateway, model="aux-model", caps=caps,
                    provider_id="stub-provider", fake=False,
                )

        monkeypatch.setattr(text_assist, "Registry", RegistryStub)
        result = asyncio.run(text_assist.assist(
            conn, tenant_id=TENANT, text="请润色",
        ))
        assert result["text"] == '{"items":[]}'

        class MemoryGateway(_Gateway):
            pass

        memory_gateway = MemoryGateway(
            caps, text='{"items":[]}', provider_id="stub-provider",
        )
        memory_gateway.last_model = "mem-model"

        class MemoryRegistry:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            def resolve(self, _hint: str | None = None) -> Resolved:
                return Resolved(
                    gateway=memory_gateway, model="mem-model", caps=caps,
                    provider_id="stub-provider", fake=False,
                )

        monkeypatch.setattr(memory_extractor, "Registry", MemoryRegistry)
        assert asyncio.run(memory_extractor.extract_with_model(
            conn, [{"role": "user", "text": "记住我喜欢简洁"}],
            model_hint="mem-model", tenant_id=TENANT, record_job=False,
        )) == []

        intake_gateway = _Gateway(
            caps, text='{"decision":"ignore"}', provider_id="stub-provider",
        )
        intake_gateway.last_model = "intake-model"
        assert assessment._stream_sync(
            intake_gateway, "intake-model", "judge this", json_nudge=False,
            conn=conn, tenant_id=TENANT,
        ) == '{"decision":"ignore"}'

        planner_gateway = _Gateway(
            caps, text='{"summary":"x","tasks":[]}',
            provider_id="stub-provider",
        )
        planner_gateway.last_model = "planner-model"
        request = gt.ModelRequest(
            model="planner-model",
            messages=(gt.ChatMessage(role="user", content="plan"),),
        )
        asyncio.run(supervisor._collect_planner_stream(
            planner_gateway, request, timeout_seconds=1.0, max_tokens=100,
            conn=conn, tenant_id=TENANT, source="team_planner",
        ))

        rows = conn.execute(
            "SELECT source, model, provider, requested_model, caps_json,"
            " input_tokens, output_tokens, cost_micros"
            " FROM usage_ledger ORDER BY source",
        ).fetchall()
        sources = {str(row["source"]) for row in rows}
        assert {"text_assist", "memory_extraction", "intake_assessment",
                "team_planner"} <= sources
        for row in rows:
            assert row["provider"] == "stub-provider"
            assert row["requested_model"]
            assert row["input_tokens"] > 0 and row["output_tokens"] > 0
            assert int(row["cost_micros"]) > 0
            caps_payload = json.loads(str(row["caps_json"]))
            assert caps_payload["max_input_tokens"] == 1_000
            assert caps_payload["supports_tools"] is True
    finally:
        conn.close()


def test_provider_and_service_admin_views_share_one_health_registry(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        provider_id, _model = _limited_provider(
            conn, name="健康供应商", rpm=0, concurrency=0,
        )
        service = families.create_service(
            conn, tenant_id=TENANT, family="embedding", name="健康向量",
            kind="local", base_url="", api_key="",
            config={"models": ["embed-1"], "model": "embed-1"},
            secret_key="s",
        )
        service_id = str(service["item"]["serviceId"])
        default_registry().record_failure(provider_id, "rate_limit")
        default_registry().record_failure(service_id, "rate_limit")

        provider_view = next(
            item for item in model_service.list_providers(conn)
            if item["providerId"] == provider_id
        )
        service_view = next(
            item for item in families.list_services(
                conn, TENANT, "embedding",
            )["items"]
            if item["serviceId"] == service_id
        )
        assert provider_view["health"]["state"] == OPEN
        assert service_view["health"]["state"] == OPEN
        assert provider_view["health"]["failureKind"] == "rate_limit"
        assert service_view["health"]["failureKind"] == "rate_limit"
    finally:
        conn.close()


def test_run_projection_uses_last_actual_fallback_model(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        for model in ("primary-model", "fallback-model"):
            conn.execute(
                "INSERT INTO usage_ledger"
                " (tenant_id, entry_id, turn_id, model, source, input_tokens,"
                "  output_tokens, cache_read, cache_write, reasoning,"
                "  cost_micros, created_at, run_id)"
                " VALUES (?, ?, 'tu_p108', ?, 'chat', 10, 5, 0, 0, 0,"
                " 100, ?, 'run_p108')",
                (
                    TENANT, "us_" + secrets.token_hex(6), model,
                    int(time.time()),
                ),
            )
        conn.commit()
        usage_by_run = agent_runs._ledger_usage(
            conn, tenant_id=TENANT, column="run_id", values=["run_p108"],
        )
        assert usage_by_run["run_p108"]["lastModel"] == "fallback-model"
        assert usage_by_run["run_p108"]["models"] == [
            "fallback-model", "primary-model",
        ]
        # The actual model is what RunPanel renders as run.model.
        view = agent_runs._main_view(
            {
                "run_status": "completed", "turn_status": "completed",
                "model": "primary-model", "finished_at": 2,
                "turn_finished_at": 2, "run_id": "run_p108",
                "thread_id": "th_p108", "turn_id": "tu_p108",
                "plan_task_id": None, "plan_id": None, "started_at": 1,
                "turn_updated_at": 2, "attempt": 1, "mode": "act",
                "plan_revision": None,
            },
            usage=usage_by_run["run_p108"], artifacts=[], error=None,
        )
        assert view["model"] == "fallback-model"
    finally:
        conn.close()


def test_provider_limits_can_be_updated() -> None:
    conn = m.connect(Path(":memory:"))
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        created = model_service.create_provider(
            conn, tenant_id=TENANT, name="可配置限额",
            base_url="http://limit.local/v1", api_key="k",
            models=["m"], secret_key="s",
            rate_limit_per_minute=3, max_concurrency=2,
        )
        updated = model_service.update_provider(
            conn, tenant_id=TENANT, provider_id=str(created["providerId"]),
            rate_limit_per_minute=9, max_concurrency=4, secret_key="s",
        )
        assert created["rateLimitPerMinute"] == 3
        assert created["maxConcurrency"] == 2
        assert updated["rateLimitPerMinute"] == 9
        assert updated["maxConcurrency"] == 4
    finally:
        conn.close()

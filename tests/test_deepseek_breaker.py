import asyncio

import httpx
import pytest

from freedive.providers import deepseek
from freedive.providers.base import ProviderError


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("FREEFALL_REASONING_EFFORT", "low")
    return deepseek.DeepSeekProvider("deepseek-chat", "test", "")


def collect(provider):
    async def read():
        return [chunk async for chunk in provider.stream([])]

    return asyncio.run(read())


@pytest.mark.parametrize("status", [402, 429, 503, 408, None])
def test_cooldown(monkeypatch, provider, status):
    calls = []

    async def stream(*args, **kwargs):
        calls.append(kwargs)
        if status is None:
            raise httpx.ReadTimeout("timeout")
        raise ProviderError("failed", status=status)
        yield

    monkeypatch.setattr(deepseek, "sse_json", stream)
    limit = 1 if status in (402, 429) else 2
    for _ in range(limit):
        with pytest.raises((ProviderError, httpx.ReadTimeout), match="failed|timeout"):
            collect(provider)
    with pytest.raises(ProviderError, match="cooling down"):
        collect(provider)
    assert len(calls) == limit


def test_success_resets_failures_and_fallback_respects_budget(monkeypatch, provider):
    outcomes = iter([503, 401, 422, None, 503, None])
    bodies = []

    async def stream(*args, payload, **kwargs):
        bodies.append(payload)
        status = next(outcomes)
        if status:
            raise ProviderError("failed", status=status)
        yield {"choices": [{"delta": {"content": "ok"}}]}

    monkeypatch.setattr(deepseek, "sse_json", stream)
    for status in [503, 401, None, 503, None]:
        if status:
            with pytest.raises(ProviderError) as err:
                collect(provider)
            assert err.value.status == status
        else:
            assert collect(provider) == ["ok"]
    assert "thinking" in bodies[2] and "thinking" not in bodies[3]
    assert all(body["max_tokens"] == 800 for body in bodies)
    reasoner = deepseek.DeepSeekProvider("deepseek-reasoner", "test", "")
    assert reasoner.payload([], (), 123)["max_tokens"] == 123


def test_no_replay_after_output(monkeypatch, provider):
    calls = []

    async def stream(*args, **kwargs):
        calls.append(kwargs)
        yield {"choices": [{"delta": {"content": "partial"}}]}
        raise ProviderError("bad request", status=400)

    monkeypatch.setattr(deepseek, "sse_json", stream)
    with pytest.raises(ProviderError, match="bad request"):
        collect(provider)
    assert len(calls) == 1


def test_breaker_shared_only_within_session_and_route(monkeypatch):
    from freedive.config import Config
    from freedive.server.session import Session

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    cfg = Config(provider="deepseek:deepseek-chat", decider="local")
    first, second = Session(cfg), Session(cfg)
    calls = []

    async def stream(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise ProviderError("limited", status=429)
        yield {"choices": [{"delta": {"content": "ok"}}]}

    monkeypatch.setattr(deepseek, "sse_json", stream)
    with pytest.raises(ProviderError, match="limited"):
        collect(first.brain().provider)
    with pytest.raises(ProviderError, match="cooling down"):
        collect(first.brain().provider)
    assert collect(second.brain().provider) == ["ok"]
    assert collect(first.brain(provider="deepseek:deepseek-reasoner").provider) == ["ok"]
    assert len(calls) == 3

from __future__ import annotations

import httpx
import pytest

from discfoundry.config import LLMProviderSettings
from discfoundry.llm.provider import (
    CircuitBreaker,
    CompletionRequest,
    EmbeddingResult,
    OpenAICompatibleProvider,
    ProviderError,
    ProviderUnavailableError,
)


class FakeAsyncClient:
    def __init__(self, response: httpx.Response | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error

    async def post(self, *args: object, **kwargs: object) -> httpx.Response:
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response

    async def get(self, *args: object, **kwargs: object) -> httpx.Response:
        assert self.response is not None
        return self.response


@pytest.mark.anyio
async def test_provider_complete_parses_response_and_usage(monkeypatch) -> None:
    response = httpx.Response(
        200,
        json={
            "model": "local",
            "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        },
        request=httpx.Request("POST", "http://test/chat/completions"),
    )
    provider = OpenAICompatibleProvider(LLMProviderSettings())
    monkeypatch.setattr(provider, "_get_client", lambda: _resolved(FakeAsyncClient(response=response)))

    result = await provider.complete(CompletionRequest(model="local", messages=[]))

    assert result.text == "answer"
    assert result.tokens_in == 3
    assert result.tokens_out == 2


@pytest.mark.anyio
async def test_provider_maps_http_and_connection_failures(monkeypatch) -> None:
    request = CompletionRequest(model="local", messages=[])
    http_response = httpx.Response(
        500,
        text="bad gateway",
        request=httpx.Request("POST", "http://test/chat/completions"),
    )
    provider = OpenAICompatibleProvider(LLMProviderSettings())
    monkeypatch.setattr(provider, "_get_client", lambda: _resolved(FakeAsyncClient(response=http_response)))
    with pytest.raises(ProviderError, match="HTTP 500"):
        await provider.complete(request)

    unavailable = OpenAICompatibleProvider(LLMProviderSettings())
    monkeypatch.setattr(
        unavailable,
        "_get_client",
        lambda: _resolved(FakeAsyncClient(error=httpx.ConnectError("offline"))),
    )
    with pytest.raises(ProviderUnavailableError, match="offline"):
        await unavailable.complete(request)


@pytest.mark.anyio
async def test_provider_parses_embedding_vectors(monkeypatch) -> None:
    response = httpx.Response(
        200,
        json={
            "model": "embed-local",
            "data": [
                {"index": 1, "embedding": [0.0, 1.0]},
                {"index": 0, "embedding": [1.0, 0.0]},
            ],
        },
        request=httpx.Request("POST", "http://test/embeddings"),
    )
    provider = OpenAICompatibleProvider(LLMProviderSettings())
    monkeypatch.setattr(provider, "_get_client", lambda: _resolved(FakeAsyncClient(response=response)))

    result = await provider.embed("embed-local", ["disc", "candidate"])

    assert isinstance(result, EmbeddingResult)
    assert result.model == "embed-local"
    assert result.vectors == [[1.0, 0.0], [0.0, 1.0]]


def test_circuit_breaker_opens_and_allows_half_open_trial(monkeypatch) -> None:
    breaker = CircuitBreaker(max_failures=2, cooldown_seconds=30)
    breaker.record_failure()
    assert not breaker.is_open
    breaker.record_failure()
    assert breaker.is_open
    monkeypatch.setattr("discfoundry.llm.provider.time.monotonic", lambda: 100)
    breaker._opened_at = 0
    assert not breaker.is_open
    breaker.record_success()
    assert not breaker.is_open


def test_provider_strips_base_url_whitespace() -> None:
    provider = OpenAICompatibleProvider(
        LLMProviderSettings(base_url="  http://localhost:13305/v1/  ")
    )

    assert provider._base_url == "http://localhost:13305/v1"


async def _return_client(client: FakeAsyncClient) -> FakeAsyncClient:
    return client


def _resolved(client: FakeAsyncClient):
    return _return_client(client)

from __future__ import annotations

import base64
import asyncio
from unittest.mock import Mock, patch
from typing import cast

import pytest

from discfoundry.llm.provider import _model_capabilities
from discfoundry.llm.provider import CompletionResult, OpenAICompatibleProvider
from discfoundry.llm.prompts import PromptCategory
from discfoundry.llm.service import AdvisoryRequestError, LLMAdvisoryService
from discfoundry.config import LLMProfileSettings, LLMSettings


def test_model_capabilities_detect_vision_modalities() -> None:
    capabilities = _model_capabilities({
        "id": "local-model",
        "modalities": {"text": True, "image": True},
    })

    assert "vision" in capabilities
    assert "chat" in capabilities


def test_image_url_is_converted_to_data_uri() -> None:
    response = Mock()
    response.headers = {"content-type": "image/png"}
    response.content = b"poster"
    response.raise_for_status.return_value = None

    with patch("discfoundry.llm.service.requests.get", return_value=response):
        result = LLMAdvisoryService._image_url_to_data_uri("https://example.test/poster")

    assert result == f"data:image/png;base64,{base64.b64encode(b'poster').decode('ascii')}"


def test_llm_response_parser_accepts_markdown_json() -> None:
    service = LLMAdvisoryService()

    result = service._parse_response('```json\n{"title": "Example"}\n```')

    assert result == {"title": "Example"}


def test_llm_response_parser_accepts_unclosed_markdown_json() -> None:
    service = LLMAdvisoryService()

    result = service._parse_response('```json\n{"title": "Example"}')

    assert result == {"title": "Example"}


def test_llm_response_parser_rejects_non_json() -> None:
    service = LLMAdvisoryService()

    assert service._parse_response("not JSON") is None


def test_llm_service_rejects_requests_when_disabled() -> None:
    import asyncio

    service = LLMAdvisoryService()
    service._settings.enabled = False

    with pytest.raises(AdvisoryRequestError, match="disabled"):
        asyncio.run(service.advise(category=PromptCategory.ASSISTANT_QUESTION))


def test_llm_service_reset_runtime_discards_cached_provider() -> None:
    service = LLMAdvisoryService()
    service._provider = cast(OpenAICompatibleProvider, object())
    service._semaphore = cast(asyncio.Semaphore, object())

    service.reset_runtime()

    assert service._provider is None
    assert service._semaphore is None


def test_llm_service_uses_requested_profile_model(monkeypatch) -> None:
    settings = LLMSettings(enabled=True)
    settings.profiles["assistant_chat"] = LLMProfileSettings(model="assistant-model")
    settings.profiles["reasoning_advisor"] = LLMProfileSettings(model="reasoning-model")
    service = LLMAdvisoryService(settings)
    models: list[str] = []

    class Provider:
        async def complete(self, request) -> CompletionResult:
            models.append(request.model)
            return CompletionResult(
                text='{"answer":"ok"}',
                model=request.model,
                tokens_in=1,
                tokens_out=1,
                latency_ms=1.0,
                finish_reason="stop",
                raw={},
            )

    async def create_request(**kwargs) -> int:
        return 1

    async def complete_request(**kwargs) -> None:
        return None

    monkeypatch.setattr(service, "_ensure_provider", lambda: Provider())
    monkeypatch.setattr(service, "_create_request_row", create_request)
    monkeypatch.setattr(service, "_complete_request_row", complete_request)

    async def run() -> None:
        await service.advise(
            category=PromptCategory.ASSISTANT_QUESTION,
            profile_name="assistant_chat",
            user_kwargs={"question": "test"},
        )
        await service.advise(
            category=PromptCategory.ASSISTANT_QUESTION,
            profile_name="reasoning_advisor",
            user_kwargs={"question": "test"},
        )

    asyncio.run(run())

    assert models == ["assistant-model", "reasoning-model"]

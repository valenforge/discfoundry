from __future__ import annotations

import base64
import asyncio
from unittest.mock import Mock, patch
from typing import cast

import pytest

from discfoundry.llm.provider import _model_capabilities
from discfoundry.llm.provider import OpenAICompatibleProvider
from discfoundry.llm.prompts import PromptCategory
from discfoundry.llm.service import AdvisoryRequestError, LLMAdvisoryService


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

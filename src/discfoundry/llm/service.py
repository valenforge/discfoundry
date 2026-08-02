from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime
from typing import Any

import requests

from sqlalchemy import select

from discfoundry.config import LLMSettings, get_settings
from discfoundry.database import LLMRecommendationRow, LLMRequestRow, async_session
from discfoundry.llm.context import build_context
from discfoundry.llm.prompts import PROMPTS, PromptCategory
from discfoundry.llm.provider import (
    CompletionRequest,
    EmbeddingResult,
    OpenAICompatibleProvider,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
)

log = logging.getLogger(__name__)


class AdvisoryRequestError(Exception):
    pass


class LLMAdvisoryService:
    """Core advisory service orchestrating the full LLM request lifecycle."""

    def __init__(self, settings: LLMSettings | None = None) -> None:
        self._settings = settings or get_settings().llm
        self._provider: OpenAICompatibleProvider | None = None
        self._semaphore: asyncio.Semaphore | None = None

    def _ensure_provider(self) -> OpenAICompatibleProvider:
        if self._provider is None:
            self._provider = OpenAICompatibleProvider(self._settings.provider)
        return self._provider

    def _ensure_semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(
                self._settings.concurrency.max_concurrent_requests
            )
        return self._semaphore

    def reset_runtime(self) -> None:
        """Discard cached provider state after runtime settings change."""
        self._provider = None
        self._semaphore = None

    @property
    def enabled(self) -> bool:
        return self._settings.enabled

    async def health(self) -> ProviderHealth:
        provider = self._ensure_provider()
        return await provider.health_check()

    async def advise(
        self,
        category: PromptCategory,
        *,
        untrusted: dict[str, str] | None = None,
        trusted: dict[str, str] | None = None,
        user_kwargs: dict[str, str] | None = None,
        session_id: str | None = None,
        title_id: int | None = None,
        profile_name: str = "reasoning_advisor",
        image_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        """Send an advisory request and return parsed JSON response."""
        if not self.enabled:
            raise AdvisoryRequestError("LLM integration is disabled")

        prompt = PROMPTS.get(category)
        if prompt is None:
            raise AdvisoryRequestError(f"No prompt registered for {category.value}")

        profile = self._settings.profiles.get(profile_name)
        model = profile.model if profile else ""

        context = build_context(
            category=category,
            system_prompt=prompt.system,
            user_template=prompt.user_template,
            untrusted=untrusted,
            trusted=trusted,
            user_kwargs=user_kwargs,
            max_context_tokens=self._settings.policies.max_context_tokens,
        )

        request_id = await self._create_request_row(
            category=category,
            context=context,
            session_id=session_id,
            title_id=title_id,
            model_name=model,
        )

        messages = context.to_messages()
        if image_urls:
            image_data_uris = await asyncio.gather(*[
                asyncio.to_thread(self._image_url_to_data_uri, url)
                for url in image_urls
            ])
            user_message = messages[-1]
            text_content = user_message["content"]
            user_message["content"] = [
                {"type": "text", "text": text_content},
                *[
                    {"type": "image_url", "image_url": {"url": data_uri}}
                    for data_uri in image_data_uris
                ],
            ]

        configured_max_tokens = profile.max_tokens if profile else 1024
        completion_req = CompletionRequest(
            model=model,
            messages=messages,
            temperature=profile.temperature if profile else 0.0,
            max_tokens=(
                max(configured_max_tokens, 2048)
                if category in (PromptCategory.ERROR_EXPLANATION, PromptCategory.ASSISTANT_QUESTION)
                else configured_max_tokens
            ),
            timeout_seconds=self._settings.provider.timeout_seconds,
        )

        semaphore = self._ensure_semaphore()
        provider = self._ensure_provider()

        async with semaphore:
            result_text = ""
            tokens_in = 0
            tokens_out = 0
            latency_ms = 0.0
            error_msg: str | None = None

            for attempt in range(1 + self._settings.provider.max_retries):
                try:
                    result = await provider.complete(completion_req)
                    result_text = result.text
                    tokens_in = result.tokens_in
                    tokens_out = result.tokens_out
                    latency_ms = result.latency_ms
                    if not result_text:
                        choice = result.raw.get("choices", [{}])[0]
                        message = choice.get("message", {}) if isinstance(choice, dict) else {}
                        log.warning(
                            "LLM returned empty content: model=%s finish_reason=%s "
                            "prompt_tokens=%s completion_tokens=%s reasoning_chars=%s",
                            result.model,
                            result.finish_reason,
                            tokens_in,
                            tokens_out,
                            len(message.get("reasoning", "")) if isinstance(message, dict) else 0,
                        )
                    break
                except ProviderUnavailableError as exc:
                    error_msg = f"{type(exc).__name__}: {exc or 'connection failed'}"
                    log.warning(
                        "LLM provider unavailable (attempt %d/%d): %s",
                        attempt + 1,
                        1 + self._settings.provider.max_retries,
                        exc,
                    )
                    if attempt < self._settings.provider.max_retries:
                        await asyncio.sleep(2 ** attempt)
                except ProviderError as exc:
                    error_msg = str(exc)
                    log.error("LLM provider error: %s", exc)
                    break

        parsed = self._parse_response(result_text)
        if category == PromptCategory.ERROR_EXPLANATION and not parsed:
            log.warning("LLM returned empty error-explanation JSON: %r", result_text[:1000])
        if parsed is None and category == PromptCategory.ASSISTANT_QUESTION and result_text.strip():
            # Some compatible providers ignore the JSON-only instruction while
            # still returning a useful plain-text assistant response.
            parsed = {"answer": result_text.strip()}

        await self._complete_request_row(
            request_id=request_id,
            response_text=result_text,
            response_json=parsed,
            error=error_msg,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
        )

        if category == PromptCategory.METADATA_RANKING and parsed:
            await self._store_metadata_recommendation(
                request_id=request_id,
                response=parsed,
                session_id=session_id,
                title_id=title_id,
            )

        if error_msg and parsed is None:
            raise AdvisoryRequestError(f"LLM request failed: {error_msg}")

        return parsed or {}

    async def _store_metadata_recommendation(
        self,
        *,
        request_id: int,
        response: dict[str, Any],
        session_id: str | None,
        title_id: int | None,
    ) -> None:
        rankings = response.get("rankings")
        if not isinstance(rankings, list):
            return
        valid_rankings = [item for item in rankings if isinstance(item, dict)]
        if not valid_rankings:
            return
        selected = min(
            valid_rankings,
            key=lambda item: int(item.get("rank", 999))
            if str(item.get("rank", "")).isdigit() else 999,
        )
        confidence = selected.get("confidence", 0.0)
        try:
            confidence_value = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence_value = 0.0
        async with async_session() as db:
            db.add(LLMRecommendationRow(
                request_id=request_id,
                rec_type=PromptCategory.METADATA_RANKING.value,
                action="select_metadata",
                confidence=confidence_value,
                reasoning=str(selected.get("reason", "")),
                payload=json.dumps({"rankings": valid_rankings}),
                session_id=session_id,
                title_id=title_id,
            ))
            await db.commit()

    async def embed_texts(self, texts: list[str]) -> EmbeddingResult:
        """Create vectors using the configured embedding profile."""
        if not self.enabled:
            raise AdvisoryRequestError("LLM integration is disabled")
        profile = self._settings.profiles.get("embedding_model")
        model = profile.model if profile else ""
        if not model:
            raise AdvisoryRequestError("No embedding model is configured")
        async with self._ensure_semaphore():
            return await self._ensure_provider().embed(model, texts)

    @staticmethod
    def _image_url_to_data_uri(url: str) -> str:
        response = requests.get(url, timeout=20)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "image/jpeg").split(";", 1)[0]
        encoded = base64.b64encode(response.content).decode("ascii")
        return f"data:{content_type};base64,{encoded}"

    def _parse_response(self, text: str) -> dict[str, Any] | None:
        if not text:
            return None
        # Try to extract JSON from markdown code blocks
        if "```json" in text:
            start = text.index("```json") + 7
            end = text.find("```", start)
            text = text[start:end if end != -1 else len(text)].strip()
        elif "```" in text:
            start = text.index("```") + 3
            end = text.find("```", start)
            text = text[start:end if end != -1 else len(text)].strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # Try to find a JSON object in the text
            for open_char, close_char in [("{", "}"), ("[", "]")]:
                start = text.find(open_char)
                end = text.rfind(close_char)
                if start != -1 and end > start:
                    try:
                        return json.loads(text[start : end + 1])
                    except json.JSONDecodeError:
                        continue
            return None

    async def _create_request_row(
        self,
        *,
        category: PromptCategory,
        context: Any,
        session_id: str | None,
        title_id: int | None,
        model_name: str,
    ) -> int:
        async with async_session() as db:
            row = LLMRequestRow(
                request_type=category.value,
                state="ready",
                context=str(context.context_blocks) if hasattr(context, "context_blocks") else "",
                prompt=context.user_message[:1000] if hasattr(context, "user_message") else "",
                model_name=model_name,
                provider_id="openai-compatible",
                session_id=session_id,
                title_id=title_id,
            )
            db.add(row)
            await db.flush()
            return row.id  # type: ignore[return-value]

    async def _complete_request_row(
        self,
        *,
        request_id: int,
        response_text: str,
        response_json: dict[str, Any] | None,
        error: str | None,
        tokens_in: int,
        tokens_out: int,
        latency_ms: float,
    ) -> None:
        async with async_session() as db:
            result = await db.execute(
                select(LLMRequestRow).where(LLMRequestRow.id == request_id)
            )
            row = result.scalar_one_or_none()
            if row:
                row.state = "accepted" if not error else "failed"
                row.response_text = response_text[:4000]
                row.response_json = json.dumps(response_json) if response_json else None
                row.error = error
                row.tokens_in = tokens_in
                row.tokens_out = tokens_out
                row.latency_ms = latency_ms
                row.completed_at = datetime.now()
                await db.commit()

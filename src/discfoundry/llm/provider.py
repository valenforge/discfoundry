from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx

from discfoundry.config import LLMProviderSettings

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

class ProviderHealthStatus(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


@dataclass
class ProviderHealth:
    status: ProviderHealthStatus
    latency_ms: float = 0.0
    models_available: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class ModelInfo:
    id: str
    owned_by: str = ""
    context_window: int = 0
    capabilities: list[str] = field(default_factory=list)


@dataclass
class CompletionRequest:
    model: str
    messages: list[dict[str, Any]]
    temperature: float = 0.0
    max_tokens: int = 1024
    response_format: dict[str, Any] | None = None
    timeout_seconds: int = 120


@dataclass
class CompletionResult:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    finish_reason: str = "stop"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]
    model: str


# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class LLMProvider(Protocol):
    def __init__(self, settings: LLMProviderSettings) -> None: ...

    async def complete(self, request: CompletionRequest) -> CompletionResult: ...

    async def health_check(self) -> ProviderHealth: ...

    async def list_models(self) -> list[ModelInfo]: ...

    async def embed(self, model: str, inputs: list[str]) -> EmbeddingResult: ...


# ---------------------------------------------------------------------------
# OpenAI-compatible provider
# ---------------------------------------------------------------------------

class CircuitBreaker:
    """Simple circuit breaker: closed -> open after max_failures, half-open after cooldown."""

    def __init__(self, max_failures: int = 3, cooldown_seconds: float = 30.0) -> None:
        self.max_failures = max_failures
        self.cooldown_seconds = cooldown_seconds
        self._failures = 0
        self._opened_at: float = 0.0

    @property
    def is_open(self) -> bool:
        if self._failures < self.max_failures:
            return False
        if time.monotonic() - self._opened_at >= self.cooldown_seconds:
            return False  # allow half-open trial
        return True

    def record_success(self) -> None:
        self._failures = 0

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self.max_failures:
            self._opened_at = time.monotonic()
            log.warning("LLM provider circuit breaker OPEN (failures=%d)", self._failures)


class OpenAICompatibleProvider:
    """Provider for any OpenAI-compatible chat-completion API (llama.cpp, vLLM, etc.)."""

    def __init__(self, settings: LLMProviderSettings) -> None:
        self._settings = settings
        self._base_url = settings.base_url.strip().rstrip("/")
        self._client: httpx.AsyncClient | None = None
        self._breaker = CircuitBreaker()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers={
                    "Authorization": f"Bearer {self._settings.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=httpx.Timeout(self._settings.timeout_seconds),
            )
        return self._client

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        if self._breaker.is_open:
            raise ProviderUnavailableError("Circuit breaker open")

        client = await self._get_client()

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": request.messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.response_format is not None:
            payload["response_format"] = request.response_format

        t0 = time.monotonic()
        try:
            resp = await client.post(
                "/chat/completions",
                json=payload,
                timeout=request.timeout_seconds,
            )
            resp.raise_for_status()
            data = resp.json()
            latency_ms = (time.monotonic() - t0) * 1000
            self._breaker.record_success()
        except httpx.HTTPStatusError as exc:
            self._breaker.record_failure()
            raise ProviderError(
                f"HTTP {exc.response.status_code}: {exc.response.text[:500]}"
            ) from exc
        except httpx.NetworkError as exc:
            self._breaker.record_failure()
            detail = str(exc) or repr(exc)
            raise ProviderUnavailableError(
                f"{detail} while requesting model {request.model!r}"
            ) from exc

        choice = data.get("choices", [{}])[0]
        usage = data.get("usage", {})

        return CompletionResult(
            text=choice.get("message", {}).get("content", ""),
            model=data.get("model", request.model),
            tokens_in=usage.get("prompt_tokens", 0),
            tokens_out=usage.get("completion_tokens", 0),
            latency_ms=latency_ms,
            finish_reason=choice.get("finish_reason", "stop"),
            raw=data,
        )

    async def health_check(self) -> ProviderHealth:
        try:
            models = await self.list_models()
            return ProviderHealth(
                status=ProviderHealthStatus.HEALTHY,
                models_available=[m.id for m in models],
            )
        except ProviderUnavailableError:
            return ProviderHealth(
                status=ProviderHealthStatus.UNHEALTHY,
                error="Provider unreachable",
            )
        except ProviderError as exc:
            return ProviderHealth(
                status=ProviderHealthStatus.DEGRADED,
                error=str(exc),
            )

    async def list_models(self) -> list[ModelInfo]:
        client = await self._get_client()
        resp = await client.get("/models")
        resp.raise_for_status()
        data = resp.json()
        models: list[ModelInfo] = []
        for model in data.get("data", []):
            model_id = model["id"]
            capabilities = _model_capabilities(model)
            models.append(
                ModelInfo(
                    id=model_id,
                    owned_by=model.get("owned_by", ""),
                    context_window=model.get("context_window", 0),
                    capabilities=capabilities,
                )
            )
        return models

    async def embed(self, model: str, inputs: list[str]) -> EmbeddingResult:
        if self._breaker.is_open:
            raise ProviderUnavailableError("Circuit breaker open")
        if not inputs:
            return EmbeddingResult(vectors=[], model=model)

        client = await self._get_client()
        try:
            response = await client.post(
                "/embeddings",
                json={"model": model, "input": inputs},
                timeout=self._settings.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data", [])
            vectors = [
                [float(value) for value in item["embedding"]]
                for item in sorted(data, key=lambda item: item.get("index", 0))
                if isinstance(item, dict) and isinstance(item.get("embedding"), list)
            ]
            if len(vectors) != len(inputs):
                raise ProviderError("Embedding provider returned an incomplete response")
            self._breaker.record_success()
            return EmbeddingResult(vectors=vectors, model=str(payload.get("model") or model))
        except httpx.HTTPStatusError as exc:
            self._breaker.record_failure()
            raise ProviderError(
                f"HTTP {exc.response.status_code}: {exc.response.text[:500]}"
            ) from exc
        except httpx.NetworkError as exc:
            self._breaker.record_failure()
            detail = str(exc) or repr(exc)
            raise ProviderUnavailableError(
                f"{detail} while requesting embedding model {model!r}"
            ) from exc

    async def server_version(self) -> str | None:
        """Read the common Ollama-compatible server version endpoint when available."""
        parsed = urlsplit(self._base_url)
        if not parsed.scheme or not parsed.netloc:
            return None
        url = f"{parsed.scheme}://{parsed.netloc}/api/version"
        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {self._settings.api_key}"},
                timeout=httpx.Timeout(self._settings.timeout_seconds),
            ) as client:
                response = await client.get(url)
                if response.status_code != 200:
                    return None
                version = response.json().get("version")
                return str(version) if version else None
        except (httpx.HTTPError, ValueError, TypeError):
            return None


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class ProviderError(Exception):
    pass


class ProviderUnavailableError(ProviderError):
    pass


def _model_capabilities(model: dict[str, Any]) -> list[str]:
    """Normalize optional provider metadata and infer common local model types."""
    model_id = str(model.get("id", ""))
    explicit: list[str] = []
    for key in ("capabilities", "modalities", "input_modalities", "supported_modalities"):
        value = model.get(key)
        if isinstance(value, list):
            explicit.extend(str(item).lower() for item in value)
        elif isinstance(value, dict):
            explicit.extend(str(item).lower() for item, enabled in value.items() if enabled)

    text = " ".join([model_id.lower(), *explicit])
    embedding = any(token in text for token in ("embedding", "embed", "bge-", "e5-", "nomic"))
    vision = any(token in text for token in (
        "vision", "visual", "llava", "minicpm-v", "pixtral", "-vl", "_vl",
        "qwen-vl", "gemma-3",
    )) or any(token in explicit for token in ("image", "image_input", "multimodal"))

    capabilities: list[str] = []
    if embedding:
        capabilities.append("embedding")
    if vision:
        capabilities.extend(["vision", "chat"])
    elif not embedding:
        capabilities.append("chat")
    return capabilities

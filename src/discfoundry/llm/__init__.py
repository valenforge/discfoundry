"""LLM advisory integration for DiscFoundry.

Provides provider abstraction, prompt registry, context assembly,
and a full-lifecycle advisory service with DB tracking.
"""

from discfoundry.llm.context import AssembledContext, ContextBlock, build_context
from discfoundry.llm.prompts import PromptCategory, PromptTemplate, get_prompt
from discfoundry.llm.provider import (
    CircuitBreaker,
    CompletionRequest,
    CompletionResult,
    LLMProvider,
    ModelInfo,
    OpenAICompatibleProvider,
    ProviderError,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderUnavailableError,
)
from discfoundry.llm.service import LLMAdvisoryService, AdvisoryRequestError

__all__ = [
    "AdvisoryRequestError",
    "AssembledContext",
    "CircuitBreaker",
    "CompletionRequest",
    "CompletionResult",
    "ContextBlock",
    "LLMAdvisoryService",
    "LLMProvider",
    "ModelInfo",
    "OpenAICompatibleProvider",
    "ProviderError",
    "ProviderHealth",
    "ProviderHealthStatus",
    "ProviderUnavailableError",
    "PromptCategory",
    "PromptTemplate",
    "build_context",
    "get_prompt",
]

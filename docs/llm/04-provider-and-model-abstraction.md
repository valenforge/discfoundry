# 04. Provider and Model Abstraction

## Supported Provider Shape

The initial provider interface should target OpenAI-compatible chat-completion APIs. This supports local llama.cpp and many other servers.

## Provider Interface

```text
complete(request: CompletionRequest) -> CompletionResult
health() -> ProviderHealth
list_models() -> list[ModelInfo]
```

## Completion Request

- system instructions
- task prompt
- structured context
- response JSON schema
- temperature
- maximum tokens
- timeout
- seed when supported

## Completion Result

- raw text
- parsed JSON
- provider name
- model ID
- latency
- token usage when available
- finish reason
- raw provider metadata

## Model Profiles

DiscFoundry should define logical model profiles rather than hardcode model names:

- `reasoning_advisor`
- `assistant_chat`
- `vision_ocr`
- `embedding_model`

A single model may satisfy several profiles.

## Suggested Defaults for Sean's Environment

- Local endpoint: llama.cpp on the Radeon AI PRO R9700
- Standard tasks: a capable 14B-class model
- More difficult episode/playlist reasoning: 27B-class model when available
- Embeddings and long-term retrieval: MemForge using its configured embedding backend

## Availability Behavior

Provider states:

- healthy
- degraded
- unavailable
- misconfigured
- model_missing

DiscFoundry must never block the ingestion pipeline waiting indefinitely for the LLM. Each advisory task has a timeout and fallback policy.

## Capability Discovery

At startup and periodically:

- Call provider health endpoint
- Query available models if supported
- Validate configured model IDs
- Run a small schema-conformance test
- Record maximum context assumptions in configuration

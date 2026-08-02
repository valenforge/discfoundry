# ADR-002: Use an OpenAI-Compatible Provider Interface

## Status

Accepted

## Context

The initial environment uses llama.cpp, while other users may use Ollama or compatible local servers.

## Decision

Use an internal provider abstraction whose first implementation targets OpenAI-compatible chat-completion APIs.

## Consequences

- llama.cpp integrates cleanly.
- Other providers can be added without changing task logic.
- Provider-specific capabilities remain behind adapters.

# DiscFoundry Local LLM Integration Architecture

This documentation set defines the architecture for integrating DiscFoundry with a local large language model while keeping all critical media-ingestion operations deterministic, testable, and safe.

> **Implementation status:** This is design documentation. MemForge is not
> implemented in the current DiscFoundry source, is not a runtime dependency, and
> is not contacted by DiscFoundry. The MemForge sections describe a possible future
> integration only.

## Documents

1. [Integration Overview](docs/00-integration-overview.md)
2. [Architecture and Components](docs/01-architecture-and-components.md)
3. [Use Cases and Capability Boundaries](docs/02-use-cases-and-boundaries.md)
4. [LLM Advisory Service](docs/03-llm-advisory-service.md)
5. [Provider and Model Abstraction](docs/04-provider-and-model-abstraction.md)
6. [Prompt and Response Contracts](docs/05-prompt-and-response-contracts.md)
7. [Context Assembly and Retrieval](docs/06-context-and-retrieval.md)
8. [MemForge Integration](docs/07-memforge-integration.md)
9. [Metadata and Episode Matching](docs/08-metadata-and-episode-matching.md)
10. [Error Explanation and Retry Advice](docs/09-error-and-retry-advice.md)
11. [UI Assistant and Natural-Language Queries](docs/10-ui-assistant-and-querying.md)
12. [Security and Privacy](docs/11-security-and-privacy.md)
13. [Reliability and Failure Handling](docs/12-reliability-and-failure-handling.md)
14. [Observability and Evaluation](docs/13-observability-and-evaluation.md)
15. [Configuration Reference](docs/14-configuration-reference.md)
16. [Implementation Roadmap](docs/15-implementation-roadmap.md)
17. [Testing Strategy](docs/16-testing-strategy.md)
18. [API Sketches](docs/17-api-sketches.md)
19. [ADRs](docs/adrs/)

## Core Principle

The local LLM is advisory. DiscFoundry Core remains authoritative for drive control, disc scanning, file verification, state transitions, scheduling, transcoding, publishing, and destructive actions.

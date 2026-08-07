# 01. Architecture and Components

## High-Level Architecture

```text
+------------------------------------------------------------------+
|                         DiscFoundry Web UI                          |
|  Review panels | Assistant | Explanations | Recommendation cards |
+------------------------------+-----------------------------------+
                               |
+------------------------------v-----------------------------------+
|                      DiscFoundry Application                        |
|                                                                  |
|  Workflow Coordinator      Recommendation Policy Engine          |
|  Metadata Service          Error Classifier                      |
|  Query Service             Audit/Event Service                   |
+------------+----------------------+------------------+-----------+
             |                      |                  |
             | deterministic data   | advisory request |
             v                      v                  v
+---------------------+  +----------------------+  +----------------+
| DiscFoundry Database   |  | LLM Advisory Service |  | MemForge       |
| Jobs, titles, logs, |  |                      |  | Long-term      |
| metadata, outcomes  |  | Context builder      |  | project memory|
+---------------------+  | Prompt registry      |  +----------------+
                         | Provider abstraction |
                         | Schema validation    |
                         | Result persistence   |
                         +-----------+----------+
                                     |
                                     v
                         +----------------------+
                         | Local LLM Endpoint   |
                         | llama.cpp / Ollama   |
                         | OpenAI-compatible API|
                         +----------------------+
```

## Components

### DiscFoundry Core

Owns all authoritative state and operations. It decides when an advisory request is useful and supplies only the context needed for that request.

### LLM Advisory Service

A bounded internal service responsible for:

- Building context
- Selecting a task-specific prompt
- Calling a configured provider
- Validating structured output
- Applying confidence and policy rules
- Persisting the complete advisory trace
- Returning a recommendation to DiscFoundry Core

### Recommendation Policy Engine

Determines whether a valid recommendation may be:

- Auto-accepted
- Presented for confirmation
- Presented as informational only
- Rejected

The policy engine is deterministic and independent of the LLM.

### MemForge Adapter

Retrieves prior decisions, known disc fingerprints, successful playlist choices, drive-specific behavior, user preferences, and prior corrections.

### Provider Adapter

Normalizes differences between llama.cpp, Ollama, and other OpenAI-compatible local endpoints.

### Prompt Registry

Stores versioned prompt templates and response schemas for each advisory task.

## Deployment Model

Initially, the LLM Advisory Service may run inside the DiscFoundry application process. The interface must nevertheless be designed as if it were a separate service so it can later become:

- A separate process
- A separate container
- A remote service on the LAN
- A shared service used by multiple DiscFoundry instances

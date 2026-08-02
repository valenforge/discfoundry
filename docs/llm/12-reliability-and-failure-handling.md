# 12. Reliability and Failure Handling

## Core Rule

LLM failure must degrade to deterministic behavior, not pipeline failure.

## Failure Modes

- Provider unavailable
- Model missing
- Timeout
- Invalid JSON
- Schema violation
- Unknown identifier
- Hallucinated candidate
- Context too large
- MemForge unavailable
- Model returns low confidence
- Recommendation conflicts with deterministic rules

## Fallbacks

| Failure | Fallback |
|---|---|
| Provider unavailable | Continue without advisory result |
| Timeout | Mark advisory timed out; do not retry indefinitely |
| Invalid response | One constrained repair attempt, then reject |
| Low confidence | Require review or use deterministic default |
| MemForge unavailable | Continue with current structured context |
| Conflict with rules | Reject recommendation and log conflict |

## Retry Policy

LLM calls may use a small retry policy for transient network errors. Do not retry semantic failures repeatedly.

Suggested defaults:

- connection errors: up to 2 retries
- timeout: 1 retry for non-interactive tasks
- invalid JSON: 1 repair request
- schema violation: no blind retry after repair fails

## Circuit Breaker

After repeated provider failures:

- mark provider degraded
- stop automatic advisory requests temporarily
- keep manual assistant requests available only if desired
- periodically probe health

## Startup Recovery

Incomplete advisory requests become `interrupted` and may be safely reissued if still relevant.

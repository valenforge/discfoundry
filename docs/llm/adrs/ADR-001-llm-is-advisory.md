# ADR-001: The LLM Is Advisory, Not Authoritative

## Status

Accepted

## Context

DiscFoundry controls physical devices and valuable media files. LLM output is probabilistic and may be incorrect.

## Decision

The LLM may produce recommendations and explanations only. DiscFoundry Core retains authority over state transitions and actions.

## Consequences

- The application works without an LLM.
- Additional deterministic validation is required.
- High-confidence safe recommendations may be auto-accepted only through policy rules.

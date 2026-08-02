# ADR-004: MemForge Supplements, but Does Not Replace, the DiscFoundry Database

## Status

Accepted

## Context

DiscFoundry requires exact transactional state, while MemForge provides semantic retrieval and long-term contextual memory.

## Decision

Store authoritative operational data in DiscFoundry's relational database. Store compact experiential summaries and preferences in MemForge.

## Consequences

- DiscFoundry remains consistent if MemForge is unavailable.
- Memories can improve later recommendations.
- Conflicts must be resolved in favor of current deterministic evidence.

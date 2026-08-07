# ADR-005: The Initial Assistant Uses Read-Only Tools

## Status

Accepted

## Context

A conversational interface is useful, but granting model-controlled mutations creates unnecessary risk.

## Decision

The first assistant implementation may call only typed, read-only DiscFoundry tools. Mutations remain explicit UI actions.

## Consequences

- Natural-language questions are safe and auditable.
- Users cannot ask the assistant to delete or publish files directly.
- A future confirmation architecture can be evaluated separately.

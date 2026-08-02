# ADR-003: Require Structured Output

## Status

Accepted

## Context

Free-form model output is difficult to validate and unsafe for workflow decisions.

## Decision

All machine-consumed recommendations must conform to versioned JSON schemas and semantic validation.

## Consequences

- Invalid output can be rejected safely.
- Prompts and schemas require version management.
- Explanatory prose remains available inside bounded schema fields.

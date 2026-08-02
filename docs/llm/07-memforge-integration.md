# 07. MemForge Integration

> **Planned integration:** MemForge is not currently implemented or required by
> DiscFoundry. The adapter, memory reads, memory writes, and HTTP/MCP operations
> described here are design proposals only. This document must not be used as a
> deployment requirement for the current application.

## Purpose

MemForge provides long-term semantic memory across DiscFoundry sessions. It supplements the structured DiscFoundry database; it does not replace it.

## What Belongs in DiscFoundry's Database

- Jobs and state
- Disc fingerprints
- Title and playlist data
- Files and verification
- Model requests and results
- User approvals and corrections
- Exact provider IDs

## What Belongs in MemForge

- Human-readable summaries of successful disc handling
- Known quirks for a disc edition
- Drive-specific observations
- User preferences and recurring corrections
- Explanations of unusual failures and successful remedies
- Cross-session heuristics

## Example Memory

```text
Disc fingerprint: abc123
Series: The Vampire Diaries
Season: 6
Disc: 4
Titles 0-3 mapped to episodes 13-16 in playlist order.
Title 4 was a three-minute featurette.
LG WH16NS60 completed all titles without read errors.
User retained English DTS-HD, commentary, and forced subtitles.
```

## Memory Write Policy

Write memories only when:

- A job completes successfully
- A user corrects a recommendation
- A retry strategy succeeds
- A recurring issue is confirmed
- The user explicitly asks DiscFoundry to remember a preference

Do not write raw secrets, access tokens, or large logs.

## Memory Read Policy

MemForge results must be treated as advisory evidence. Exact current-disc facts take precedence.

## Suggested MCP/HTTP Adapter Operations

- search memories by disc fingerprint and title
- retrieve a specific memory
- write a success summary
- update a corrected memory
- soft-delete invalid memories

## Conflict Handling

When memory conflicts with current deterministic evidence:

1. Prefer current evidence.
2. Lower recommendation confidence.
3. Surface the conflict to the user.
4. Update or retire the stale memory after confirmation.

# 06. Context Assembly and Retrieval

## Context Sources

The advisory service may retrieve from:

- Current disc session
- Title and stream metadata
- MakeMKV parsed messages
- Deterministic verification results
- TMDB candidate cache
- Jellyfin library inventory
- Prior DiscFoundry outcomes
- MemForge memories
- User preferences
- Optional sampled-frame/OCR results

## Context Budgeting

Each task defines a strict context budget. Prefer compact structured facts over raw logs.

Example order for an error explanation:

1. Normalized error category
2. Relevant command exit code
3. Selected log lines around the failure
4. Current title and drive state
5. Previous attempts
6. Matching historical incidents from MemForge

## Raw Log Handling

Do not send entire logs by default. Use deterministic extraction:

- Error and warning lines
- N lines before and after the first failure
- Repeated-message counts
- Summary of progress before failure
- Sanitized command metadata

## Retrieval Strategy

Use hybrid retrieval:

- Exact lookup by disc fingerprint
- Exact lookup by drive stable ID
- Structured database filters
- Semantic MemForge search
- Recency weighting

## Context Provenance

Every context item should record:

- source type
- source ID
- timestamp
- confidence or trust level
- whether it was user-provided, deterministic, external metadata, or model-generated

Model-generated material should never be silently treated as authoritative evidence in later requests.

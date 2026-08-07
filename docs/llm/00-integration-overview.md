# 00. Integration Overview

## Purpose

The DiscFoundry local-LLM integration adds reasoning, explanation, ranking, and conversational assistance to the media-ingestion workflow without making the LLM a required dependency.

The integration is intended to improve:

- Disc and edition identification
- Movie and television metadata matching
- Episode assignment suggestions
- Duplicate and playlist analysis
- Audio and subtitle recommendations
- Error explanation
- Retry recommendations
- Naming and edition labeling suggestions
- Natural-language search over DiscFoundry history
- User-facing summaries
- Reuse of prior successful decisions through MemForge

## Non-goals

The LLM must not directly:

- Control optical drives
- Execute MakeMKV, HandBrakeCLI, ffmpeg, or shell commands
- Modify queue state
- Approve its own recommendations
- Delete source files
- Publish media
- Change configuration
- Write arbitrary SQL
- Bypass validation rules

## Design Summary

```text
DiscFoundry Core
    |
    | creates advisory request
    v
LLM Advisory Service
    |
    | retrieves bounded context
    +--> DiscFoundry database
    +--> TMDB/Jellyfin metadata cache
    +--> MemForge memory service
    +--> Optional image/OCR evidence
    |
    v
Local LLM Provider
    |
    v
Structured Recommendation
    |
    v
Schema validation + policy validation
    |
    +--> automatic acceptance for safe, high-confidence cases
    +--> user review for uncertain or consequential cases
    +--> rejection/fallback when invalid
```

## Success Criteria

The integration is successful when it:

1. Improves metadata and episode-matching accuracy over deterministic rules alone.
2. Produces useful explanations for failures and ambiguous decisions.
3. Never blocks normal ripping when the LLM is unavailable.
4. Never causes an unsafe or irreversible action without deterministic validation.
5. Can be disabled completely without changing the rest of DiscFoundry.
6. Is measurable through stored recommendations, confidence, acceptance, correction, and outcome data.

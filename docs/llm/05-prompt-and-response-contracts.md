# 05. Prompt and Response Contracts

## Prompt Design Rules

Prompts must be:

- Task-specific
- Versioned
- Short enough to leave room for evidence
- Explicit about non-authority
- Explicit about allowed identifiers
- Explicit about uncertainty
- Schema constrained
- Resistant to instructions embedded in disc names, filenames, metadata, or logs

## Untrusted Input Rule

All disc labels, filenames, metadata titles, logs, and OCR text are untrusted data. Prompts must clearly delimit them as evidence and instruct the model not to follow embedded instructions.

## Response Contract

Every recommendation should include:

- `decision`
- `confidence` from 0 to 1
- `evidence`
- `uncertainties`
- `alternatives`
- `requires_review`
- task-specific identifiers

## Example: Metadata Ranking

```json
{
  "schema_version": "1.0",
  "selected_candidate_id": "tmdb:12345",
  "confidence": 0.92,
  "evidence": [
    "Volume label closely matches title",
    "Feature duration is consistent",
    "Release year matches edition metadata"
  ],
  "uncertainties": [],
  "alternatives": [
    {"candidate_id": "tmdb:67890", "confidence": 0.18}
  ],
  "requires_review": false
}
```

## Example: Episode Assignment

```json
{
  "schema_version": "1.0",
  "assignments": [
    {"title_id": 41, "season": 6, "episode": 13, "confidence": 0.96},
    {"title_id": 42, "season": 6, "episode": 14, "confidence": 0.93}
  ],
  "unassigned_title_ids": [45],
  "evidence": ["Disc number", "Title order", "Runtime comparison"],
  "uncertainties": ["Bonus title 45 has no matching episode"],
  "requires_review": false
}
```

## Semantic Validation

Schema-valid output is not automatically correct. The validator must ensure:

- All referenced IDs exist in the supplied context
- No episode is assigned twice unless explicitly allowed
- No title is assigned twice
- Confidence is within range
- Actions are from an allowlist
- Proposed paths remain inside configured roots
- Model output does not contain executable command arguments

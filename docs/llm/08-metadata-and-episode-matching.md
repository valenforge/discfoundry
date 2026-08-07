# 08. Metadata and Episode Matching

## Pipeline

1. Deterministic candidate generation
2. Structured evidence assembly
3. LLM candidate ranking
4. Semantic validation
5. Policy disposition
6. User review when required
7. Persist final assignment and outcome

## Deterministic Candidate Generation

Candidates should come from real providers such as TMDB. The LLM must rank supplied candidates, not invent provider records.

Evidence may include:

- Volume label
- Disc title
- Release year hints
- Feature duration
- Season/disc number hints
- Episode runtimes
- Existing Jellyfin library gaps
- Title count
- Known edition data
- MemForge history

## Episode Assignment Constraints

- One primary episode per title
- One title per episode unless multi-episode titles are explicitly supported
- Assignments must remain within selected season bounds
- Existing library files should be considered but never overwritten silently
- Extras remain unassigned or receive an extras classification

## Confidence Policy

Suggested initial thresholds:

- `>= 0.95`: may auto-accept when all deterministic checks pass
- `0.75-0.94`: present as recommended mapping
- `< 0.75`: require manual review

Thresholds should be task-specific and adjustable.

## Learning from Corrections

When the user changes a mapping:

- Store the before and after values
- Record the evidence available at the time
- Write a compact MemForge correction memory
- Include the case in future evaluation datasets

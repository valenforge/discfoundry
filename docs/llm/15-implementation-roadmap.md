# 15. Implementation Roadmap

## Phase 1: Foundations

- Add LLM configuration model
- Define provider interface
- Implement OpenAI-compatible adapter
- Add health and model checks
- Create advisory request tables
- Add prompt registry

## Phase 2: Error Explanations and Summaries

Start with low-risk, high-value use cases:

- Error explanations
- Completion summaries
- Why-is-this-waiting explanations

Exit criterion: the pipeline remains fully functional with the provider disabled.

## Phase 3: Metadata Ranking

- Deterministic candidate generation
- Ranking prompt and schema
- Recommendation UI
- Acceptance and correction tracking

## Phase 4: Episode Assignment

- Episode evidence model
- Assignment constraints
- Confidence policy
- Manual mapping review

## Phase 5: MemForge

- Search adapter
- Success-memory writer
- Correction-memory writer
- Conflict handling

## Phase 6: Retry Advice and Playlist Analysis

- Allowlisted retry actions
- Duplicate/playlist evidence packaging
- Recommendation review panels

## Phase 7: UI Assistant

- Read-only tool registry
- Assistant conversation model
- Provenance and citations
- Query limits and audit

## Phase 8: Evaluation and Calibration

- Regression dataset
- Prompt comparison tooling
- Confidence calibration
- Model-profile benchmarking

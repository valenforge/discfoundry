# 02. Use Cases and Capability Boundaries

## Recommended LLM Use Cases

### Tier 1: High-value, low-risk

- Explain errors in plain language
- Summarize a completed rip
- Rank metadata candidates
- Classify title roles such as episode, feature, extra, trailer, or commentary
- Suggest audio and subtitle track retention
- Explain why a job is waiting
- Search historical events using approved query tools

### Tier 2: High-value, moderate-risk

- Suggest episode assignments
- Suggest the canonical playlist among near-duplicates
- Identify edition labels
- Recommend retry strategies
- Suggest filenames

These require deterministic validation and may require user review.

### Tier 3: Experimental

- OCR-assisted episode-title recognition
- Visual comparison of title cards
- Cross-disc season sequencing
- Learned drive-selection advice
- Automatic confidence calibration from prior outcomes

## Deterministic Responsibilities

The following remain entirely outside LLM control:

- Device discovery and locking
- Disc fingerprint generation
- MakeMKV parsing
- File integrity verification
- Duplicate hashes and similarity measurements
- Queue scheduling
- Process execution
- State machines
- Path and filename sanitation
- File deletion
- Publishing
- Jellyfin refresh
- Credentials and authorization

## Decision Matrix

| Task | LLM Role | Deterministic Validation | Default Action |
|---|---|---|---|
| Error explanation | Explain | Error code and log references | Show automatically |
| Metadata ranking | Rank candidates | Provider IDs must exist | Auto-accept only at high confidence |
| Episode mapping | Suggest mapping | Unique title/episode constraints | Review unless very high confidence |
| Retry advice | Recommend | Allowed action list | User confirms |
| Audio selection | Suggest tracks | Stream IDs and policy constraints | Review or profile policy |
| Natural-language query | Select approved query plan | Read-only tool and row limits | Execute read-only |
| Deletion | No role | N/A | Never allowed |

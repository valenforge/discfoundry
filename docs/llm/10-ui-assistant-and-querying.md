# 10. UI Assistant and Natural-Language Querying

## Assistant Scope

The assistant answers questions about DiscFoundry state, history, and configuration using approved read-only tools.

Examples:

- Why is this disc waiting?
- Which titles failed verification?
- What did DiscFoundry identify this disc as?
- Which drive has the best success rate with Blu-rays?
- What can be safely deleted?
- Which jobs failed this month?

## Tool-Mediated Architecture

The assistant must not directly generate and execute SQL. Instead, it selects from approved tools such as:

- `get_disc_session`
- `list_failed_jobs`
- `get_title_details`
- `get_storage_summary`
- `get_drive_statistics`
- `search_events`
- `get_deletion_candidates`

Tool arguments are validated and row-limited.

## Read-Only by Default

The assistant may explain how to perform an action, but state-changing actions require an explicit UI control and normal DiscFoundry authorization.

## Answer Provenance

Assistant answers should display or retain references to:

- Disc session IDs
- Title IDs
- Event timestamps
- Verification records
- Model recommendations
- MemForge memories when used

## Prompt Injection Resistance

Content from filenames, OCR, metadata, and logs must never grant tools or alter system instructions. The tool layer, not the model, enforces permissions.

# 16. Testing Strategy

## Unit Tests

- Provider request construction
- JSON schema validation
- Semantic validation
- Prompt injection delimiters
- Context truncation
- Policy thresholds
- ID existence checks
- Path sanitation
- Retry allowlist validation

## Contract Tests

Run each supported local provider against:

- valid structured response
- invalid JSON
- timeout
- unavailable model
- truncated response
- unknown finish reason

## Golden Prompt Tests

Use fixed input fixtures and assert:

- schema-valid output
- required evidence references
- no invented IDs
- stable classifications where appropriate

Do not require byte-identical prose.

## Integration Tests

- Metadata candidate ranking with mocked TMDB data
- Episode assignment with known seasons
- MemForge retrieval and writeback
- Assistant read-only tools
- Provider circuit breaker
- Request deduplication

## Adversarial Tests

Include disc labels, filenames, logs, and OCR text containing:

- fake instructions
- JSON fragments
- shell commands
- path traversal
- requests to reveal secrets
- requests to ignore system constraints

## Hardware/Model Evaluation

Benchmark configured models on the R9700 for:

- latency
- context size
- schema adherence
- recommendation quality
- VRAM usage

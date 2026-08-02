# 11. Security and Privacy

## Threat Model

Relevant threats include:

- Prompt injection through disc labels, filenames, metadata, logs, or OCR
- Unauthorized state-changing actions
- Secret leakage to model prompts or logs
- Malicious or malformed model output
- Denial of service from oversized context or repeated requests
- Path traversal in naming suggestions
- SQL injection through natural-language querying

## Controls

### Data minimization

Send only the evidence required for the task.

### Secret redaction

Never include:

- API tokens
- Passwords
- Authorization headers
- Database credentials
- Full environment dumps

### Structured output

Require JSON schemas and reject unparseable responses.

### Tool allowlists

The assistant can call only predefined, typed, read-only tools unless a future architecture explicitly adds approved confirmation workflows.

### Path validation

All naming and destination suggestions pass through deterministic sanitation and root-path enforcement.

### Rate limiting

Limit:

- requests per minute
- concurrent inference jobs
- context size
- retry count
- assistant query result count

### Audit trail

Persist who requested, accepted, rejected, or corrected each recommendation.

## Local-First Privacy

The default configuration should use only LAN-hosted services. Any future cloud provider must be opt-in and clearly identify which data may leave the local network.

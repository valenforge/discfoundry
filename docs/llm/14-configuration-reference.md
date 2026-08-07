# 14. Configuration Reference

> The MemForge configuration below is for the planned integration described in
> this documentation set. Current DiscFoundry releases do not read these settings
> or contact a MemForge service.

## Example Configuration

```yaml
llm:
  enabled: true
  provider: openai_compatible
  base_url: http://host.docker.internal:8001/v1
  api_key_env: DISCFOUNDRY_LLM_API_KEY

  profiles:
    reasoning_advisor:
      model: gemma-3-27b-it-Q4_K_M.gguf
      temperature: 0.1
      timeout_seconds: 90
      max_output_tokens: 2400

  concurrency:
    max_requests: 1
    queue_limit: 20

  policies:
    metadata_auto_accept_threshold: 0.95
    episode_auto_accept_threshold: 0.97
    allow_completion_summaries: true
    allow_natural_language_queries: true

  context:
    max_log_lines: 80
    max_memories: 8
    max_candidate_count: 20

memforge:
  enabled: true
   endpoint: http://<memforge-host>:PORT
  auth_token_env: DISCFOUNDRY_MEMFORGE_TOKEN
  namespace: discfoundry
```

## Environment Variables

- `DISCFOUNDRY_LLM_API_KEY`
- `DISCFOUNDRY_MEMFORGE_TOKEN`
- `DISCFOUNDRY_LLM_BASE_URL`
- `DISCFOUNDRY_LLM_ENABLED`

## Per-Task Settings

Each task may configure:

- enabled
- model profile
- timeout
- auto-accept threshold
- maximum context size
- whether MemForge retrieval is used
- whether user review is mandatory

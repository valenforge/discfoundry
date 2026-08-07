# 03. LLM Advisory Service

## Responsibilities

The LLM Advisory Service is a stateless decision-support layer with durable request and result records.

It must:

1. Receive a typed advisory request.
2. Load the corresponding prompt definition.
3. Assemble bounded context from approved sources.
4. Apply redaction and token limits.
5. Call the configured model provider.
6. Require structured output.
7. Validate the response schema.
8. Run deterministic semantic validation.
9. Calculate final policy disposition.
10. Persist the request, response, timing, model, prompt version, and disposition.

## Request Lifecycle

```text
requested
  -> context_building
  -> ready
  -> inferencing
  -> validating
  -> accepted | review_required | rejected | failed | timed_out
```

## Advisory Request Types

- `disc_identification`
- `title_classification`
- `metadata_ranking`
- `episode_assignment`
- `playlist_analysis`
- `audio_subtitle_recommendation`
- `error_explanation`
- `retry_recommendation`
- `naming_suggestion`
- `completion_summary`
- `assistant_question`
- `natural_language_query_plan`

## Persistence

Recommended tables:

### `llm_requests`

- `id`
- `request_type`
- `entity_type`
- `entity_id`
- `status`
- `provider`
- `model`
- `prompt_version`
- `input_hash`
- `context_summary_json`
- `created_at`
- `started_at`
- `completed_at`
- `latency_ms`
- `token_usage_json`
- `error_category`

### `llm_recommendations`

- `id`
- `request_id`
- `schema_version`
- `recommendation_json`
- `model_confidence`
- `policy_confidence`
- `disposition`
- `accepted`
- `accepted_by`
- `corrected_json`
- `outcome_json`
- `created_at`

## Idempotency

Requests should be deduplicated using a hash of:

- request type
- entity ID
- relevant entity version
- prompt version
- model configuration
- normalized context

An identical completed request may reuse the previous recommendation unless explicitly refreshed.

# 13. Observability and Evaluation

## Metrics

- request count by task
- success/failure/timeout rate
- latency by model and task
- token usage when available
- schema-valid response rate
- auto-accept rate
- user acceptance rate
- correction rate
- downstream success rate
- provider availability
- context size
- MemForge retrieval hit rate

## Quality Metrics

### Metadata ranking

- top-1 accuracy
- top-3 accuracy
- user correction rate

### Episode assignment

- exact mapping accuracy
- partial mapping accuracy
- duplicate-assignment violations

### Retry advice

- recommended action success rate
- unnecessary retry rate

### Error explanation

- user usefulness rating
- classification consistency

## Evaluation Dataset

Build a local regression corpus from:

- Captured MakeMKV logs
- Known discs
- User-confirmed metadata matches
- Corrected episode mappings
- Failed and successful retry cases
- Duplicate playlist cases

## Prompt and Model Comparison

Each evaluation run should record:

- prompt version
- model ID
- inference settings
- schema version
- dataset version
- results

## UI Transparency

Display when a result is model-generated and distinguish:

- deterministic fact
- external metadata
- historical memory
- model inference

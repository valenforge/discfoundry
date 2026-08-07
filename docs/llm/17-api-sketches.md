# 17. API Sketches

## Internal Advisory API

### Create recommendation

`POST /api/v1/advisory/requests`

```json
{
  "request_type": "metadata_ranking",
  "entity_type": "disc_session",
  "entity_id": 112,
  "force_refresh": false
}
```

### Get recommendation

`GET /api/v1/advisory/requests/{request_id}`

### Accept recommendation

`POST /api/v1/advisory/recommendations/{recommendation_id}/accept`

### Correct recommendation

`POST /api/v1/advisory/recommendations/{recommendation_id}/correct`

```json
{
  "corrected_value": {
    "selected_candidate_id": "tmdb:12345"
  },
  "reason": "Confirmed from disc packaging"
}
```

## Provider Adapter Interface

```python
class LLMProvider(Protocol):
    async def health(self) -> ProviderHealth: ...
    async def list_models(self) -> list[ModelInfo]: ...
    async def complete(self, request: CompletionRequest) -> CompletionResult: ...
```

## MemForge Adapter Interface

```python
class MemoryService(Protocol):
    async def search(self, query: MemoryQuery) -> list[MemoryResult]: ...
    async def remember(self, memory: MemoryWrite) -> str: ...
    async def update(self, memory_id: str, memory: MemoryWrite) -> None: ...
```

## Assistant Tool Interface

```python
class AssistantTool(Protocol):
    name: str
    input_schema: dict
    read_only: bool
    async def execute(self, arguments: dict) -> ToolResult: ...
```

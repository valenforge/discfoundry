# Architecture

Components:
- FastAPI + HTMX UI
- Application Coordinator
- Drive Manager
- Drive Workers
- MakeMKV Service
- Verification
- Metadata
- TheDiscDb read-only playlist matching
- Dedupe
- HandBrake Queue
- Publishing
- Jellyfin
- SQLite

The coordinator queries TheDiscDb after a TMDB match. Movie lookups can select a
cataloged main playlist; show lookups are used only when every eligible title
has a unique strong season/episode match. The service is advisory and failures
fall back to the existing local inference paths. TheDiscDb is read-only from
DiscFoundry; contribution uploads remain a manual browser workflow.

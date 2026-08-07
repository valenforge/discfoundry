# Workflows

TV: Detect → Scan → Rip → Verify → Identify → Transcode → Publish.

Movies follow the same pattern focused on the feature title.

During Identify, TMDB supplies the primary movie or show identity. DiscFoundry then
performs a read-only TheDiscDb lookup by TMDB ID. Matching MakeMKV playlist,
duration, and size data can select a movie feature or assign a complete set of
TV season/episode numbers. Incomplete or ambiguous matches do not override the
existing title-order, runtime, continuity, or review workflow.

TheDiscDb contributions are not submitted by DiscFoundry. Missing layouts must be
submitted manually through TheDiscDb's browser contribution flow using a
MakeMKV scan log.

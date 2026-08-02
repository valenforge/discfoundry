# Changelog

All notable DiscFoundry changes are documented here. Version `0.1.0` is the first
public release target.

## [Unreleased]

### Release preparation

- Added user documentation covering the workflow, dashboard, CLI, recovery, and
  troubleshooting.
- Added an About page with software and provider attribution.
- Added third-party license and redistribution notices.
- Added persistent episode-assignment evidence and review metadata.
- Added metadata candidate ranking review for ambiguous TMDB matches.
- Improved container desktop-notification icon handling.
- Added read-only TheDiscDb playlist matching for movie feature selection and
  complete TV episode assignment sets, with fallback to existing identification
  behavior when catalog data is unavailable or ambiguous.

## [0.1.0] - 2026-07-31

### Added

- Concurrent optical-drive detection and independent disc sessions.
- MakeMKV scan and rip orchestration with retries, progress, and eject support.
- Automatic media verification with ffprobe and optional MD5 checksums.
- TMDB-backed movie and TV identification with confidence-based review.
- Optional TVDB, OMDb, and OpenSubtitles evidence integrations.
- TV episode review with ordering, exclusions, and manual assignment.
- DVD, Blu-ray, and UHD HandBrake transcoding profiles.
- Duplicate detection and post-rip perceptual duplicate handling.
- Resumable scan, rip, verification, identification, transcode, and publish
  workflows.
- Optional Jellyfin/filesystem publishing with NFO metadata.
- FastAPI and HTMX dashboard for drives, sessions, logs, settings, and review.
- Optional advisory OpenAI-compatible LLM features, disabled by default.
- SQLite by default with PostgreSQL setup and migration support.

### Known limitations

- The web application does not provide authentication. Protect it with network
  controls or an authenticated reverse proxy before exposing it beyond a
  trusted network.
- Optical-drive access in the Docker deployment requires privileged host access.
- MakeMKV is proprietary software. Public Docker redistribution requires a
  written determination that the exact MakeMKV packages and packaging source
  permit redistribution; the release must not proceed until that determination
  is recorded.
- Identification and episode assignment remain reviewable recommendations,
  even when confidence is high.

# Changelog

All notable DiscFoundry changes are documented here. Version `0.1.0` is the first
public release target.

## [Unreleased]

## [0.2.0] - 2026-08-07

### Since `0.1.0`

- Added a headless Java runtime to the container for MakeMKV DVD workflows.
- Added a trash button to delete sessions and their related database history from
  the sessions list.
- Added explicit TV season selection when manually assigning a TMDB title; the
  selected season is persisted and used for episode assignment and filenames.
- Added an episode-review override for manually forcing season and episode
  assignments when automatic runtime or season detection disagrees.
- Fixed episode review to honor a manually selected season instead of retaining
  stale assignments from another season.
- Styled the TMDB season selector to match the dark modal UI and remain usable on
  narrow screens.
- Fixed preview seeking for Matroska files whose metadata is not ready when a
  seek is requested.
- Replaced browser session-delete confirmation with a native DiscFoundry modal.
- Used `SxxEyy` hints from ripped MakeMKV filenames during episode identification
  while retaining runtime and metadata validation.
- Added optical-drive brand, model, firmware, media capabilities, and reported
  read-speed details to the drives dashboard when provided by the host system.
- Made the drives dashboard tray control toggle between opening and closing the
  optical-drive tray.
- Improved episode evidence reporting with OpenSubtitles diagnostics and clearer
  review states when subtitle or OCR evidence is unavailable.
- Prevented advisory LLM title classifications from automatically skipping
  possible extras or trailers; flagged titles are now sent for review instead.
- Excluded skipped and deleted titles from episode review and reassignment views.
- Added source title, playlist, segment, and detected subtitle-stream details to
  title inspection.
- Added source-title numbers to episode review rows for easier correlation with
  MakeMKV output.
- Made LLM model discovery use the selected profile's base URL, API key, and
  model configuration, with coverage for profile-specific model selection.

### Release preparation

- Added user documentation covering the workflow, dashboard, CLI, recovery, and
  troubleshooting.
- Documented the Linux SCSI-generic (`sg`) module prerequisite for MakeMKV optical
  drive access.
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

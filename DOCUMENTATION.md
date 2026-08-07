# DiscFoundry User Documentation

DiscFoundry is a self-hosted optical-media ingestion platform. It detects discs in
one or more optical drives, scans and extracts titles with MakeMKV, verifies the
result, identifies movies and television episodes, transcodes media with
HandBrake, and optionally publishes the result to Jellyfin or a filesystem
library.

This guide covers normal operation, the web dashboard, CLI tools, configuration,
manual review, recovery, and common troubleshooting tasks.

## Contents

- [What DiscFoundry Does](#what-discfoundry-does)
- [Requirements](#requirements)
- [First-Time Setup](#first-time-setup)
- [The Standard Workflow](#the-standard-workflow)
- [Using the Web Dashboard](#using-the-web-dashboard)
- [Using the CLI](#using-the-cli)
- [Features](#features)
- [Manual Overrides and Recovery](#manual-overrides-and-recovery)
- [How-To Recipes](#how-to-recipes)
- [Configuration Reference](#configuration-reference)
- [Storage and Database](#storage-and-database)
- [Troubleshooting](#troubleshooting)
- [Safety and Operational Notes](#safety-and-operational-notes)

## What DiscFoundry Does

DiscFoundry coordinates the following stages:

```text
Detect -> Scan -> Rip -> Verify -> Identify -> Transcode -> Publish
```

The web application keeps polling for drive changes and can operate several
drives concurrently. Each inserted disc receives its own session and event log.
The core application owns drive control, state transitions, retries, and
destructive actions. Optional metadata providers and LLM services provide
evidence or recommendations, but cannot control the pipeline.

### Main capabilities

- Concurrent multi-drive detection, scanning, and ripping.
- MakeMKV title selection, minimum-length filtering, and retry tracking.
- Automatic verification with `ffprobe`, with optional MD5 checksums.
- TMDB movie and TV identification, with confidence-based review queues.
- Optional TVDB series cross-checking and episode catalog data.
- TheDiscDb playlist matching for movie feature selection and complete TV episode assignments.
- Optional OMDb fallback and OpenSubtitles evidence.
- TV episode assignment using title order, runtime, continuity, and disc hints.
- Optional poster and media OCR through local tools or an advisory vision model.
- Duplicate playlist and post-rip duplicate detection without deleting source files
  in the automatic workflow.
- Per-source DVD, Blu-ray, and UHD Blu-ray HandBrake profiles.
- Progress bars and estimated remaining time for ripping and transcoding.
- Resumption of interrupted work after an application restart.
- Manual title retry, verification, identification, episode review, transcoding,
  publishing, and unpublished-transcode deletion.
- Optional Jellyfin publication with NFO metadata and library refresh.
- SQLite by default, with PostgreSQL setup and SQLite migration in Settings.
- Desktop notifications and an optional read-only LLM assistant.

## Requirements

### Native runtime

- Linux with udev and access to the optical drives.
- Python 3.14 or newer.
- MakeMKV and the `makemkvcon` command.
- HandBrake and the `HandBrakeCLI` command.
- FFmpeg and the `ffprobe` command.
- A writable DiscFoundry data directory.

Metadata and publishing integrations are optional. A TMDB API key is strongly
recommended for automatic identification.

### Docker runtime

Docker deployments use the published image from GitHub Container Registry. The
image includes DiscFoundry and its runtime dependencies; the application source
code does not need to be mounted into the container.

Install Docker Engine with the Compose plugin, then use the repository's
`docker-compose.yml` from its directory:

```bash
DISCFOUNDRY_IMAGE=ghcr.io/valenforge/discfoundry:0.1.0 docker compose pull
DISCFOUNDRY_IMAGE=ghcr.io/valenforge/discfoundry:0.1.0 docker compose up -d
```

The versioned image is recommended for repeatable deployments. Use
`ghcr.io/valenforge/discfoundry:latest` when you explicitly want the moving latest
image. The Compose configuration passes through optical devices and udev,
persists application data below `~/discfoundry`, exposes the dashboard on port
`8320`, and configures the host D-Bus session for notifications.

#### Optical-drive kernel prerequisite

MakeMKV needs the Linux SCSI-generic (`sg`) interface in addition to the normal
`/dev/sr*` optical-drive devices. Load the module on the Docker host before
starting the service and verify that SCSI-generic devices exist:

```bash
sudo modprobe sg
ls -l /dev/sg*
```

To load the module automatically after reboot, persist it in the host's module
configuration:

```bash
echo sg | sudo tee /etc/modules-load.d/sg.conf
```

If `/dev/sr*` exists but `/dev/sg*` does not, MakeMKV may report that it cannot
find any usable optical drives. The Compose service already runs privileged and
passes the host `/dev` and `/run/udev` trees into the container, so no additional
container device mapping is normally required.

Verify the container and view its startup logs with:

```bash
docker compose ps
docker compose logs -f discfoundry
```

Open `http://localhost:8320` after the service reports healthy. Pulling an image
does not create a container; use `docker compose up -d` or `docker run` to create
one. The Compose deployment is recommended for optical-drive access because a
plain `docker run` command must reproduce its privileged mode and device, udev,
data, media, MakeMKV, and D-Bus mounts manually.

## First-Time Setup

1. Confirm that MakeMKV, HandBrake, and ffprobe are available and that DiscFoundry
   can access the optical drives.
2. Start DiscFoundry and open the Settings page.
3. Set the TMDB API key in **Integrations** and use **Test metadata services**.
4. Optionally configure TVDB, OMDb, and OpenSubtitles credentials.
5. Configure MakeMKV settings, including minimum title length and retry count.
6. Review the DVD, Blu-ray, and UHD HandBrake profiles.
7. Configure Jellyfin URL, API key, and filesystem destinations if publishing
   is required. Run the Jellyfin health check.
8. Decide whether to enable desktop notifications.
9. Keep the default conservative safeguards until a few discs have completed
   successfully.

The first startup imports non-bootstrap environment settings into the database.
After that, normal application settings are stored in the active database and
edited through Settings. Bootstrap storage and database connection values must
remain available in the environment so DiscFoundry can open its database.

For Docker deployments, an LLM server running on the host is reachable through
`host.docker.internal`, not `127.0.0.1`. For example, use
`http://host.docker.internal:13305/v1` for a host Lemonade server. Native
DiscFoundry processes can use `http://127.0.0.1:13305/v1`. The host LLM server must
listen on a host-reachable interface rather than only its loopback interface.

## The Standard Workflow

### 1. Insert a disc

With the web application running, insert a disc. The drive watcher detects it,
creates a session, reserves the drive, and starts a scan. Multiple drives can
be active independently.

You can also select **Sessions > New Session**. This uses the first idle drive;
it is useful when a disc is already inserted but automatic detection did not
create a session.

### 2. Scan

MakeMKV enumerates the disc titles, chapters, durations, sizes, playlists, and
segments. The session detail page shows each title and its detected content
role. Short titles, duplicate structures, compilations, trailers, and other
special features may be marked as excluded or skipped by the automatic policy.

The scan timeout is controlled by `makemkv_scan_timeout_minutes`.

### 3. Select and rip

By default, DiscFoundry rips all qualifying titles. Set **Title selection** to
**Main feature only** to restrict automatic ripping to the main feature.
`makemkv_minlength` excludes titles shorter than the configured number of
seconds. Each title is written below:

```text
<data directory>/rips/<session-id>/
```

The configured retry count applies after the initial failed attempt. Each
attempt remains in the session history. When automatic ripping completes, the
drive is normally ejected by the coordinator.

### 4. Verify

When automatic verification is enabled, each completed rip is inspected with
ffprobe before downstream processing. A valid file must have a readable video
stream, dimensions, and a positive duration. Optional MD5 calculation adds an
integrity checksum but reads the entire file again.

A failed verification stops that title. It does not silently proceed to
identification or transcoding.

### 5. Identify

TMDB is the primary metadata provider. For movies, DiscFoundry records the title,
year, TMDB ID, and available IMDb evidence. For TV, it identifies the show and
uses season and episode catalogs plus title order and runtime evidence.

After a TMDB match, DiscFoundry performs a read-only TheDiscDb lookup using the TMDB
ID. It compares TheDiscDb playlist, duration, and size information with the
MakeMKV scan. For movies, a strong match can replace longest-title selection
with the cataloged feature playlist. For TV, assignments are applied only when
every eligible scanned title has a unique, strong playlist match with season and
episode data. Missing, partial, or ambiguous results fall back to normal
DiscFoundry identification and episode inference.

The identification review queue contains unresolved or low-confidence results.
The configured metadata and episode auto-accept thresholds determine whether a
result proceeds automatically. Confidence is evidence, not a guarantee;
review unfamiliar or ambiguous discs.

### 6. Transcode

DiscFoundry selects a HandBrake profile based on source dimensions:

- DVD: below Blu-ray dimensions.
- Blu-ray: at least 1200 pixels wide or 700 pixels high.
- UHD Blu-ray: at least 3000 pixels wide or 1600 pixels high.

HandBrake preserves audio, applies the configured video encoder and quality,
and handles chapters and subtitles according to the selected profile. The
source rip is removed after a successful transcode. If preservation checks fail,
the output is rejected rather than silently accepted.

Automatic output is stored under:

```text
<data directory>/transcode/movies/<movie>/
<data directory>/transcode/shows/<show>/Season <number>/
<data directory>/transcode/unidentified/<title>/
```

The transcode concurrency setting controls how many HandBrake jobs can encode
at once. Additional jobs wait in the queue.

### 7. Publish

Publishing is manual from the session detail page. The title must have a
completed transcode and valid metadata. Movies are placed in the configured
Movies destination. Episodes are placed in the configured TV Shows destination,
under the show and season directory, with names such as:

```text
Show Name - S02E03.mkv
```

DiscFoundry writes NFO metadata when provider IDs are available. If Jellyfin is
configured, DiscFoundry triggers a library refresh after publication.

## Using the Web Dashboard

### Dashboard

The Dashboard shows session totals, ripped titles, completed and failed counts,
media-file counts, recent sessions, recent events, and the identification review
queue. When enabled, the read-only assistant appears below these panels.

The WebSocket indicator in the navigation shows whether live events are
connected. Pages also poll periodically, so a disconnected WebSocket does not
necessarily stop pipeline work.

### Sessions

Use **Sessions** to list all disc sessions. Open a session to see:

- Session state, drive, disc title, and poster.
- Every scanned title, content role, duration, state, and progress.
- Rip attempt counts and error messages.
- Event history for the latest pipeline activity.
- Metadata, media, checksum, and transcode details for a selected title.

The session page exposes stage actions only when the title is in a valid state.
This prevents, for example, publishing a title that has not been transcoded or
identifying a title whose rip has not been verified.

### Drives

The Drives page shows detected devices, current disc labels, drive states, and
the associated session. Use **Eject** to eject a disc. If the drive is scanning
or ripping, DiscFoundry aborts the active session first and then ejects the tray.

### Logs

The Logs page groups the application log by service category. Use it when a
session error does not contain enough detail. The page displays recent entries
for the selected stream and can clear the current and rotated log files.

The main log is normally:

```text
<data directory>/logs/discfoundry.log
```

### Settings

Settings is divided into **System**, **Media Pipeline**, **Integrations**, and
**Intelligence**. Changes are persisted when **Save Changes** is pressed.

The theme selector supports the built-in ValenForge, Nord, Gruvbox, Tokyo,
Dracula, and Catppuccin variants included in the project. Additional YAML themes
can be imported from the Settings page.

## Using the CLI

The CLI is useful for one-off operations, diagnostics, scripts, and systems
where the web UI is not needed. It does not replace the web coordinator's
continuous drive watcher.

### Scan a disc

```bash
uv run discfoundry scan --device /dev/sr0
```

Use JSON output for scripts:

```bash
uv run discfoundry scan --device /dev/sr0 --json
```

### Rip one title

```bash
uv run discfoundry rip --device /dev/sr0 --title 0 --output /path/to/rips --eject
```

The title number is the MakeMKV title ID shown by `scan`. If `--output` is
omitted, the configured DiscFoundry rip directory is used. The CLI command is a
direct MakeMKV operation and does not create the same database session history
as a web-coordinated rip.

### Transcode a file

```bash
uv run discfoundry transcode input.mkv --output output.mkv
```

Use `--preset` and `--quality` to override the CLI transcode defaults for this
operation. If no output is supplied, DiscFoundry writes an unidentified transcode
below the configured transcode directory.

### Verify a file

```bash
uv run discfoundry verify output.mkv
```

The command reports container format, video codec, dimensions, and duration.
Dashboard verification can also compute an MD5 checksum when
`verification_hash` is enabled; the direct CLI verification command does not
enable checksum calculation by default.

### Find duplicate files

Always begin with the default dry run:

```bash
uv run discfoundry dedupe /path/to/media
```

The command compares complete file hashes and reports duplicate/keep pairs.
To delete the reported duplicates:

```bash
uv run discfoundry dedupe /path/to/media --delete
```

Review the output before using `--delete`. The CLI deletion is permanent. The
automatic workflow's deduplication is safer and retains source files.

### Start the web UI

```bash
uv run discfoundry serve
uv run discfoundry serve --host 127.0.0.1 --port 8320
```

Use `--reload` only for development.

### Run diagnostics

```bash
uv run discfoundry doctor
```

## Features

### Multi-drive support

udev-backed polling discovers optical drives and creates a worker for each
device. Drive state is visible as idle, scanning, ripping, ejecting, error, or
offline. A disc removal during active work aborts the session and marks it
failed rather than leaving a process attached to a missing device.

### Disc retry tracking

DiscFoundry stores scan fingerprints and title outcomes. Reinserting a recognized
disc reuses local metadata, skips successful titles, and retries titles that
failed previously. Completed titles remain available for deliberate manual
ripping.

### Deduplication

The automatic workflow removes duplicate title candidates from processing while
retaining the files. It can also recognize post-rip perceptual duplicates. The
CLI `dedupe` command is separate and only compares files in the selected
directory.

Use a lower similarity threshold to reduce false positives. Disable automatic
deduplication for discs where every title must be retained.

### Metadata evidence

TMDB provides canonical movie and TV matches. TVDB can corroborate the show and
provide episode catalogs. OMDb can act as a fallback when TMDB search is
unavailable and provide title/year or IMDb evidence. OpenSubtitles can provide
episode evidence from subtitle text. These integrations are optional and can be
tested independently in Settings.

TheDiscDb is queried automatically after a TMDB movie or show match. It receives
the TMDB ID, not media files or scan logs. Movie matches can identify the main
MakeMKV playlist; complete TV matches can identify season and episode numbers.
The result and confidence are recorded in the session event log.

TheDiscDb currently has no public write endpoint. To contribute missing disc
data, use its [browser contribution workflow](https://thediscdb.com/help/contributing)
to upload a MakeMKV scan log, enter release details, label titles, and submit
the entry for review. DiscFoundry does not automate that submission.

### TV episode review

For an identified TV show, choose **Review episodes** on the session page. For
each title you can:

- Select a season and episode or a two-episode block.
- Filter the candidate list by values such as `S06` or `S06E01`.
- Show all seasons when the default season is wrong.
- Drag titles into the correct source order.
- Exclude extras or titles that should not receive episode naming.
- Apply the complete assignment set together.

Transcoding waits for confirmed episode assignments when a TV title is not
identified sufficiently. This is intentional: it avoids publishing incorrectly
numbered episodes.

### Verification and preservation checks

Verification checks that a file is readable and contains usable video metadata.
HandBrake checks chapter and subtitle preservation after encoding. Enable MD5
checksums when an additional content fingerprint is useful and the extra disk
read is acceptable.

### Jellyfin publication

DiscFoundry copies, rather than moves, a completed transcode into the configured
library destination. It generates movie, show, and episode NFO files when IDs
are available. Configure paths as paths visible to the DiscFoundry process. In
Docker, this means container paths.

### Advisory LLM

LLM support is disabled by default and uses an OpenAI-compatible endpoint when
enabled. It can assist with episode assignment, metadata ranking, OCR,
explanations, session summaries, and read-only questions about current state.

The assistant receives a bounded snapshot of DiscFoundry state and cannot eject,
rip, transcode, publish, or change settings. Keep **Sanitize untrusted text**
enabled. Keep **Allow network fetch** disabled unless it is explicitly needed.

## Manual Overrides and Recovery

### Abort an active session

Open the session and choose **Abort session**, then confirm. DiscFoundry stops the
active MakeMKV operation, marks unfinished titles as skipped, and marks the
session failed. The files and event history already created are not deleted.

Use **Drives > Eject** when the physical disc must be removed. Ejecting an
active drive also aborts its scan or rip first.

### Retry a failed title

On the session detail page, choose **Rip** beside a failed, skipped, deleted, or
unfinished title while the session is still in a rip-capable state. Check the
event log and physical disc first. If the disc was removed, reinsert it and
allow the fingerprint-based session handling to recognize it.

For a direct one-off extraction, use the CLI `rip` command with the MakeMKV
title ID.

### Rerun verification

After repairing or replacing a source file, choose **Verify** beside a ripped
title. A successful verification changes the title to verified and records the
media information. A failed verification leaves the title blocked from later
stages.

### Rerun identification

Choose **Identify** on a verified title. If the provider key is missing or the
result is ambiguous, use the review controls rather than lowering thresholds
blindly.

### Correct a movie or show

On the session page, choose **Change TMDB title**, search for the correct movie
or show, select it, and choose **Set Title**. The selection is stored as the
session's corrected metadata and can be followed by episode review for TV.

**Review metadata ranking** shows the deterministic provider candidates and,
when enabled, an LLM recommendation. The LLM can recommend only from the
candidates supplied by DiscFoundry. Accepting a candidate records the correction;
it does not grant the model control over the pipeline.

### Replace episode assignments

Use **Review episodes**, correct every included title, exclude extras, and apply
the assignments. Apply the full set in one operation so the resulting episode
order is consistent.

### Retry a failed transcode

Choose **Transcode** for a title in `ripped`, `verified`, `identified`,
`deleted`, or `transcode_failed` state. Inspect the error first. Common causes
include unreadable input, unsupported source media, missing chapter markers, or
subtitle preservation conflicts.

### Delete an unpublished transcode

For a completed but unpublished title, choose the trash action and confirm.
DiscFoundry deletes only a completed output inside its configured transcode
directory. If the original rip still exists, the title is reset so it can be
transcoded again. If the source rip was removed after transcoding, re-ripping is
required. Published outputs cannot be removed through this action.

### Recover after restart

DiscFoundry persists pipeline state and automatically recovers interrupted scans,
rips, verification, identification, transcoding, and publishing. A rip can
resume only when the source disc is available. File-based stages can resume
from stored files.

If recovery does not proceed, inspect the session event log and the relevant
service log. Do not manually delete database rows while a session is active.

### Reset database history

Settings contains **Reset Database History**. It requires typing `RESET` and
cannot run while a session is active. It removes sessions, titles, events, rip
attempts, metadata, and job history, but does not remove media files, logs, or
settings. Back up anything important before using it.

## How-To Recipes

### Rip only the main feature

1. Open **Settings > Media Pipeline**.
2. Set **Title selection** to **Main feature only**.
3. Save changes.
4. Insert the disc and monitor the session.

This affects automatic title selection. It does not prevent manually ripping a
specific scanned title.

### Keep subtitles in English and Japanese

1. Open the relevant DVD, Blu-ray, and UHD profile in **Settings > Media
   Pipeline > HandBrake**.
2. Set **Subtitle tracks** to **All tracks** or **Forced tracks only**.
3. Set **Subtitle languages** to `eng,jpn`.
4. Choose whether the first selected subtitle is the default.
5. Save changes and transcode new titles.

Existing transcodes are not changed by a settings update.

### Improve identification conservatism

1. Set **Matching aggressiveness** to **Conservative**.
2. Raise metadata and episode auto-accept thresholds if needed.
3. Leave the review queue enabled and correct uncertain results manually.

Conservative matching narrows candidate discovery and runtime tolerance. It can
increase manual review, which is preferable to incorrect episode numbering.

### Use an existing MakeMKV configuration

For Docker, set the host MakeMKV directory in `.env`:

```env
DISCFOUNDRY_MAKEMKV_CONFIG_PATH=/home/your-user/.MakeMKV
```

Recreate the service:

```bash
docker compose up -d
```

The directory must be writable by the container. In the default deployment,
MakeMKV configuration is persisted at `~/discfoundry/.MakeMKV` and mounted as
`/root/.MakeMKV`.

### Update the MakeMKV beta key or KEYDB

1. Open **Settings > Media Pipeline > MakeMKV**.
2. Choose **Refresh key** for the current official beta key, or **Refresh
   KEYDB.cfg** for the latest disc key database.
3. Confirm the updated status and retry the scan.

### Move the data directory in Docker

Set the host path before starting or recreating Compose:

```bash
DISCFOUNDRY_DATA_PATH=/srv/discfoundry docker compose up -d
```

Create the directory first when you want host ownership:

```bash
mkdir -p /srv/discfoundry
```

### Switch to PostgreSQL

1. Open **Settings > System > Database**.
2. Enable **Use PostgreSQL**.
3. Enter the PostgreSQL host, port, database, administrative username, and
   password.
4. Leave **Migrate existing SQLite data** enabled unless starting empty.
5. Choose **Connect** and wait for the result.

DiscFoundry creates the configured database and schema when possible. Keep the
connection values available in the bootstrap environment so the service can
reconnect after restart. Use the SQLite action to switch back; it can migrate
PostgreSQL data into SQLite.

### Configure desktop notifications

Enable notifications in **Settings > System > Notifications**, then choose the
session, ripping, transcoding, and publishing events to announce. Native Linux
uses `notify-send`. Docker requires an active host D-Bus session and matching
`DISCFOUNDRY_DESKTOP_UID` and `DISCFOUNDRY_RUNTIME_DIR` values:

```bash
DISCFOUNDRY_DESKTOP_UID=$(id -u) \
DISCFOUNDRY_RUNTIME_DIR=/run/user/$(id -u) \
docker compose up -d
```

Notification failures are non-fatal to media processing.

### Ask the read-only assistant about a session

1. Enable LLM support in **Settings > Intelligence**.
2. Enter the OpenAI-compatible base URL and API key, if required.
3. Select models for the reasoning and assistant profiles.
4. Test the connection and save.
5. Ask questions such as “What is currently running?” or “Why is this session
   waiting?”

The assistant is explanatory only. Use the dashboard controls for all actions.

## Configuration Reference

All environment variables use the `DISCFOUNDRY_` prefix. Nested LLM settings use
double underscores, for example `DISCFOUNDRY_LLM__ENABLED=true`.

### Bootstrap settings

These values are needed before the database can be opened:

| Variable | Default | Purpose |
| --- | --- | --- |
| `DISCFOUNDRY_DATA_DIR` | `~/discfoundry` | Persistent application data |
| `DISCFOUNDRY_DATABASE_URL` | `sqlite+aiosqlite:///discfoundry.db` | SQLite or explicit database URL |
| `DISCFOUNDRY_DATABASE_BACKEND` | `sqlite` | `sqlite` or `postgres` |
| `DISCFOUNDRY_POSTGRES_HOST` | empty | PostgreSQL host |
| `DISCFOUNDRY_POSTGRES_PORT` | `5432` | PostgreSQL port |
| `DISCFOUNDRY_POSTGRES_DATABASE` | `discfoundry` | PostgreSQL database name |
| `DISCFOUNDRY_POSTGRES_USERNAME` | empty | PostgreSQL username |
| `DISCFOUNDRY_POSTGRES_PASSWORD` | empty | PostgreSQL password |

### Media pipeline settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `makemkv_minlength` | `1200` seconds | Minimum automatic title length |
| `makemkv_scan_timeout_minutes` | `15` | Maximum scan duration |
| `makemkv_title_timeout_minutes` | `60` | Maximum duration for one title rip |
| `makemkv_rip_retries` | `2` | Automatic retries after the first attempt |
| `verification_auto` | `true` | Verify rips before downstream work |
| `verification_hash` | `false` | Compute MD5 during verification |
| `title_selection_policy` | `all` | `all` qualifying titles or `main` feature |
| `dedupe_enabled` | `true` | Enable automatic duplicate filtering |
| `dedupe_threshold` | `5.0` | Perceptual similarity threshold |
| `transcode_max_concurrent` | `1` | Concurrent HandBrake jobs |

Each `dvd`, `bluray`, and `uhd` HandBrake profile has settings for preset,
quality, encoder, CPU cores, chapter preservation, missing-chapter behavior,
subtitle mode, default subtitle, and comma-separated subtitle languages.

### Identification settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `metadata_auto_accept_threshold` | `0.95` | Movie/show automatic acceptance threshold |
| `episode_auto_accept_threshold` | `0.97` | Episode automatic acceptance threshold |
| `llm_recommendation_threshold` | `0.75` | Threshold for an LLM metadata recommendation |
| `identification_aggressiveness` | `balanced` | `conservative`, `balanced`, or `aggressive` |

### Integration variables

| Variable | Purpose |
| --- | --- |
| `DISCFOUNDRY_TMDB_API_KEY` | Primary movie and TV metadata |
| `DISCFOUNDRY_TVDB_API_KEY` | Optional TVDB v4 series and episode cross-check |
| `DISCFOUNDRY_TVDB_PIN` | Optional TVDB subscriber PIN |
| `DISCFOUNDRY_OMDB_API_KEY` | Optional title/year and IMDb fallback evidence |
| `DISCFOUNDRY_OPENSUBTITLES_API_TOKEN` | Optional subtitle episode evidence |
| `DISCFOUNDRY_JELLYFIN_URL` | Jellyfin server URL |
| `DISCFOUNDRY_JELLYFIN_API_KEY` | Jellyfin API key |
| `DISCFOUNDRY_JELLYFIN_MEDIA_PATH` | Common filesystem media root |
| `DISCFOUNDRY_JELLYFIN_MOVIES_PATH` | Movies destination |
| `DISCFOUNDRY_JELLYFIN_SHOWS_PATH` | TV Shows destination |

### LLM variables

The Settings page is recommended for LLM configuration. The equivalent nested
environment names include:

```env
DISCFOUNDRY_LLM__ENABLED=true
DISCFOUNDRY_LLM__PROVIDER__BASE_URL=http://localhost:8080/v1
DISCFOUNDRY_LLM__PROVIDER__API_KEY=not-needed
DISCFOUNDRY_LLM__PROVIDER__TIMEOUT_SECONDS=120
DISCFOUNDRY_LLM__PROFILES__REASONING_ADVISOR__MODEL=your-model
DISCFOUNDRY_LLM__PROFILES__ASSISTANT_CHAT__MODEL=your-model
DISCFOUNDRY_LLM__PROFILES__VISION_OCR__MODEL=your-vision-model
DISCFOUNDRY_LLM__PROFILES__EMBEDDING_MODEL__MODEL=your-embedding-model
```

LLM settings also control retries, concurrency, request queue size, maximum
context tokens, untrusted-text sanitization, and network fetching.

## Storage and Database

For a default data directory of `~/discfoundry`:

```text
~/discfoundry/
├── discfoundry.db
├── rips/<session-id>/
├── transcode/
├── publish/
├── logs/discfoundry.log
├── themes/
└── .MakeMKV/
```

The database contains operational history, not the media itself. Resetting or
switching database backends does not delete media, but a database reset removes
the records needed to locate and manage that media from the UI.

Back up both the database and media directories before migrations, upgrades, or
large-scale cleanup.

## Troubleshooting

### No drives are detected

- Run `uv run discfoundry doctor`.
- Confirm the drive exists under `/dev` and the user or container can access it.
- Confirm the host SCSI-generic module is loaded with `lsmod | grep '^sg '` and
  that `/dev/sg*` exists. If needed, run `sudo modprobe sg` and restart the
  service.
- For Docker, confirm `/dev` and `/run/udev` are mounted and recreate the service.
- Reload the Drives page.
- Check the drive and `drive_manager` log streams.

### MakeMKV cannot read the disc

- If MakeMKV logs `The program can't find any usable optical drives` or reports
  an `Unknown device` while `/dev/sr*` is present, check the SCSI-generic
  prerequisite above before troubleshooting the disc or key.
- Confirm MakeMKV licensing and the beta key.
- Use **Refresh key** and **Refresh KEYDB.cfg** in Settings.
- Check that `/root/.MakeMKV` in Docker is writable and persistent.
- Inspect the session event log and MakeMKV log stream.
- Try a clean reinsertion and allow the scan fingerprint to settle.

### A rip repeatedly fails

- Check the physical disc and optical drive for dust, scratches, or vibration.
- Increase the title timeout only when the drive is genuinely slow.
- Set automatic retries high enough for transient read errors, but do not use
  retries to hide a consistently bad source.
- Reinsert the disc and retry the individual title.
- Use the LLM explanation only as a diagnostic aid; trust the event and service
  logs for the actual failure.

### A title is not identified

- Confirm the TMDB key and test metadata services.
- Inspect the disc title, volume label, title names, and durations.
- Use **Review metadata ranking** if candidates exist.
- Use **Change TMDB title** to select the correct show or movie.
- For TV, use **Review episodes** and assign episodes manually.
- Lowering thresholds may increase automation but also increases false matches.

### Episodes are out of order

- Open **Review episodes** on the session page.
- Drag titles into source order.
- Select the correct season and episode for each title.
- Exclude compilations, trailers, and extras from episode naming.
- Apply the assignments before transcoding or publishing.

### Transcoding fails

- Verify the source title first.
- Check that `HandBrakeCLI` and `ffprobe` are available.
- Inspect the transcode error and preservation warning.
- Review chapter and subtitle settings, especially strict missing-chapter
  handling.
- Ensure the data directory has sufficient free space and write permission.
- Delete an invalid unpublished output, then queue the transcode again.

### Jellyfin does not see a published file

- Run the Jellyfin health check.
- Confirm the configured path exists and is writable from the DiscFoundry process.
- In Docker, use the container path, not the host path.
- Confirm that the path is also mounted and visible to Jellyfin itself.
- Check the publishing log stream and trigger a Jellyfin library refresh.

### The web UI is unavailable

- Check `docker compose ps` and `docker compose logs discfoundry` for Compose.
- Check `logs/discfoundry.log` for native deployments.
- Confirm port `8320` is not already in use.
- In Docker, remember that Settings cannot change the container-managed host
  and port fields; use `DISCFOUNDRY_WEB_PORT` and Compose instead.
- Verify the health endpoint at `http://localhost:8320/`.

### Work does not resume after a restart

- Ensure the original data directory and database are still mounted.
- For an interrupted rip, reinsert the source disc in the same accessible drive.
- For file-based stages, verify that source files still exist.
- Inspect the session state and recent events after startup.
- Do not start a second manual operation until the recovery attempt has settled.

## Safety and Operational Notes

- DiscFoundry has no authentication layer in the application. Do not expose the
  web UI directly to an untrusted network; place it behind appropriate network
  controls or a reverse proxy with authentication.
- Docker mode is privileged and exposes optical devices. Treat the host and
  container configuration as trusted infrastructure.
- Automatic deduplication retains source files, but the CLI `--delete` option
  permanently removes files. Use it only after reviewing the dry run.
- Successful transcoding normally removes the source rip. Keep backups if the
  original extraction is important.
- Deleting an unpublished transcode may require re-ripping when the source rip
  has already been removed.
- Publishing copies media into the destination and normally removes the
  transcoded source file from the transcode directory. It retains the database
  history and the published copy.
- LLM responses are advisory and may be wrong. Provider evidence, explicit
  review, and DiscFoundry's persisted state remain authoritative.
- Keep API keys, Jellyfin credentials, PostgreSQL passwords, and `.env` files
  private.
- Back up the database and media before resetting history, migrating backends,
  changing storage mounts, or deleting duplicates.

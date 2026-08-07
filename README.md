# DiscFoundry

Self-hosted optical media ingestion platform with concurrent multi-drive support and an automated pipeline from disc detection through transcoding, with optional Jellyfin publishing.

## Features

- **Multi-drive support** — Scan and rip from multiple optical drives independently
- **Automated pipeline** — Detect → Scan → Rip → Dedupe → Identify → Transcode → Verify → Publish
- **TV & Movies** — TMDB-backed matching for shows and movies, including multi-disc season continuity, with optional OMDb fallback and corroborating metadata
- **TVDB cross-checking** — Optional TVDB v4 authentication, series matching, and episode-catalog lookup for identified shows
- **TheDiscDb playlist matching** — Uses the public TheDiscDb catalog to improve movie feature selection and complete TV episode assignments from MakeMKV playlists
- **OpenSubtitles evidence** — Optional episode and title evidence to improve TV episode assignment
- **Poster OCR** — Optional vision-model OCR can refine disc titles from TMDB posters
- **Safe controls** — Abort active sessions, automatically eject discs after ripping, and keep destructive decisions in core logic
- **Web UI** — Dashboard, drive management, session monitoring, episode review, metadata correction, LLM explanations, and read-only assistant via FastAPI + HTMX
- **Media server integration** — Manually publish identified and transcoded files to Jellyfin
- **Deduplication** — Skip duplicate playlists and perceptual post-rip duplicates without deleting source files
- **Database options** — SQLite by default, with PostgreSQL setup, schema creation, and SQLite migration from the web UI
- **Disc retry tracking** — Recognize reinserted discs, reuse local metadata, skip completed titles, and automatically retry failed titles
- **Resumable workflows** — Recover interrupted scans, ripping, verification, identification, transcoding, and publishing after restart
- **Live progress** — Per-title rip and transcode progress bars with estimated remaining time
- **Advisory LLM** — Optional OpenAI-compatible integration for episode assignment, OCR, explanations, session summaries, and read-only assistance; disabled by default
- **Configurable matching** — Metadata, episode, LLM recommendation, and deduplication thresholds can be adjusted in Settings or environment variables

## Prerequisites

- Python 3.14+
- [MakeMKV](https://www.makemkv.com/) (`makemkvcon`)
- [HandBrake CLI](https://handbrake.fr/) (`HandBrakeCLI`)
- [FFmpeg](https://ffmpeg.org/) (`ffprobe`)
- Linux with udev (for drive detection)

## Installation

```bash
# Clone the repository
git clone https://github.com/valenforge/discfoundry.git
cd discfoundry

# Install dependencies
uv sync

# Verify system dependencies
uv run discfoundry doctor
```

### Docker Compose

The included Compose setup runs an Ubuntu 24.04 image with Python 3.14,
MakeMKV, HandBrake, FFmpeg, udev, and `notify-send`. It uses APT packages and
does not install or require Snap. Normal deployments use the published image:

```bash
docker compose pull
docker compose up -d
```

For local development, build the image from the checked-out source with the
development override:

```bash
DISCFOUNDRY_DESKTOP_UID=$(id -u) DISCFOUNDRY_RUNTIME_DIR=/run/user/$(id -u) \
  docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

The development override uses the local `Dockerfile`; it does not change the
persistent data, optical-drive, or D-Bus configuration. The UID and runtime
directory values allow `notify-send` inside the container to use the current
desktop user's D-Bus session. An active user D-Bus session is required.

The optional project `.env` file belongs beside `docker-compose.yml` at the
repository root. A starter file is provided:

```bash
cp .env.example .env
```

Edit `.env` to set host paths, the D-Bus runtime directory, API credentials,
or Jellyfin settings. Compose reads it automatically, and DiscFoundry receives
the values when the container starts. Keep `.env` private because it may
contain credentials.

Open `http://localhost:8320`. DiscFoundry stores its SQLite database, rips,
transcodes, publishes, logs, and themes in `~/discfoundry`, which is mounted as
its configured `/data` directory inside the container.

When DiscFoundry runs in Docker and an OpenAI-compatible LLM server runs on the
Docker host, configure the provider with the host gateway rather than
`127.0.0.1`. For example, Lemonade should use:

```text
http://host.docker.internal:13305/v1
```

The Compose configuration maps `host.docker.internal` to the host gateway on
Linux. Lemonade must listen on a host-reachable interface, not only its host
loopback address. A native, non-containerized DiscFoundry process can use
`http://127.0.0.1:13305/v1` instead.

Host-mounted NAS media is not automatically visible inside a container. The
Compose file mounts `/mnt/truenas/media` from the host at the same path inside
the container so configured Jellyfin paths such as
`/mnt/truenas/media/Movies` and `/mnt/truenas/media/Shows` remain valid. Set
`DISCFOUNDRY_MEDIA_PATH` in `.env` when the host uses a different mount point:

```env
DISCFOUNDRY_MEDIA_PATH=/srv/media
```

The host media directory must already be mounted before starting Compose, and
the container mount is read-write so DiscFoundry can publish files.

#### NAS Media Mounts

Mount the NAS share on the Docker host first. For example, if the host mounts
the share at `/srv/media`, set this in `.env`:

```env
DISCFOUNDRY_MEDIA_PATH=/srv/media
```

Compose maps that host path to `/mnt/truenas/media` inside the container:

```text
Host:      /srv/media
Container: /mnt/truenas/media
```

Configure DiscFoundry and Jellyfin paths using the **container** path, not the
host path:

```text
/mnt/truenas/media/Movies
/mnt/truenas/media/Shows
```

After mounting the share and updating `.env`, recreate the service:

```bash
docker compose up -d
```

Verify that the container can see the mounted directories:

```bash
docker compose exec discfoundry ls -la /mnt/truenas/media
```

The host mount must be available before Docker starts the container. Ensure
the host user or Docker service has permission to read and write the share.

#### MakeMKV Configuration

The container runs as root for optical-drive access, so DiscFoundry uses
`/root/.MakeMKV` for MakeMKV settings. Compose persists that directory at
`~/discfoundry/.MakeMKV`, including `settings.conf` and `KEYDB.cfg`, so the
MakeMKV key and key-database updates survive container recreation.

To reuse an existing host MakeMKV configuration instead, set this in `.env`:

```env
DISCFOUNDRY_MAKEMKV_CONFIG_PATH=/home/your-user/.MakeMKV
```

Ensure the mapped directory is writable by the container. Recreate the service
after changing the setting:

```bash
docker compose up -d
```

The Compose file uses the host's `${HOME}` variable, so it does not contain a
hardcoded username. Compose expands `${HOME}` before contacting Docker. Create
the directory first if you want its files to remain owned by your host user:

```bash
mkdir -p ~/discfoundry
```

If the directory does not exist, Docker may create it as root because the
container runs with the privileges required for optical-drive access.

The host data directory and published web port can be changed at startup. These
settings work with either the published image or the development override:

```bash
DISCFOUNDRY_DATA_PATH=/srv/discfoundry DISCFOUNDRY_WEB_PORT=9000 docker compose up -d
```

Set `DISCFOUNDRY_IMAGE` in `.env` to select a different published image or tag.

### REST API

FastAPI's interactive documentation and the source of truth for the REST API
are available at [http://localhost:8320/docs](http://localhost:8320/docs) when
DiscFoundry is running. The OpenAPI schema is also available at
`http://localhost:8320/openapi.json`, and the HTTP endpoints can be queried
with `curl`.

The web API does not currently require authentication. Do not expose the web
port to untrusted networks because it includes operations that can control
drives and change DiscFoundry state.

Stop the service with `docker compose down`. The data directory is retained
when the container is removed.

For optical-drive access, the Compose service exposes `/dev` and `/run/udev`
and runs with the privileges required by MakeMKV and drive eject operations.
This is intentionally broader access than a web-only container needs.

MakeMKV also requires the host Linux SCSI-generic (`sg`) module. Before starting
the service, load it and confirm that the host exposes `/dev/sg*` devices:

```bash
sudo modprobe sg
ls -l /dev/sg*
```

Persist the module across reboots with:

```bash
echo sg | sudo tee /etc/modules-load.d/sg.conf
```

If `/dev/sr*` exists but `/dev/sg*` does not, MakeMKV can report that it cannot
find any usable optical drives even though Docker has access to `/dev`.

Desktop notifications use the host D-Bus sockets. The default Compose file is
configured for a host user with UID 1000 and runtime directory
`/run/user/1000`. If the desktop user differs, set the host runtime directory
before starting the service:

```bash
DISCFOUNDRY_DESKTOP_UID=$(id -u) DISCFOUNDRY_RUNTIME_DIR=/run/user/$(id -u) docker compose up -d
```

The host must have an active user D-Bus session for desktop notifications to be
delivered. Notification failures are non-fatal to the ripping pipeline.

The Compose service also mounts `/etc/localtime` read-only, so container logs
and scheduled work use the same timezone as the host.

## Usage

### CLI Commands

```bash
# Scan for optical drives
uv run discfoundry scan

# Rip a disc
uv run discfoundry rip

# Transcode a media file
uv run discfoundry transcode input.mkv --output output.mkv

# Verify a media file
uv run discfoundry verify output.mkv

# Find duplicates (dry run by default)
uv run discfoundry dedupe /path/to/media

# Launch web dashboard
uv run discfoundry serve

# Check system dependencies
uv run discfoundry doctor
```

### Web Dashboard

```bash
# Start the web UI
uv run discfoundry serve
```

Access at `http://localhost:8320` by default.

## Configuration

DiscFoundry uses a small set of environment variables with the `DISCFOUNDRY_` prefix to
bootstrap storage and database access. The remaining settings are stored in the
active database and can be edited in the web UI. Create a `.env` file:

```env
# Storage and database
DISCFOUNDRY_DATA_DIR=/home/user/discfoundry
DISCFOUNDRY_DATABASE_URL=sqlite+aiosqlite:///discfoundry.db
# SQLite is the default. PostgreSQL connection settings can also be configured
# in the web UI; they remain bootstrap settings so DiscFoundry can reconnect after
# a restart.
# DISCFOUNDRY_DATABASE_BACKEND=postgres
# DISCFOUNDRY_POSTGRES_HOST=192.168.1.20
# DISCFOUNDRY_POSTGRES_PORT=5432
# DISCFOUNDRY_POSTGRES_DATABASE=discfoundry
# DISCFOUNDRY_POSTGRES_USERNAME=postgres
# DISCFOUNDRY_POSTGRES_PASSWORD=your_password

```

On first startup, existing non-bootstrap environment settings are imported into
the database. After that, the database is the source of truth for application
settings. TVDB is optional: when configured, identified TV shows are
cross-checked against TVDB and the service records the matching series and
episode-catalog information in the session event log.

## Architecture

```mermaid
flowchart TB
    UI[Web UI<br/>FastAPI + HTMX]
    CLI[CLI<br/>Typer]
    COORD[Application Coordinator]
DB[(SQLite or PostgreSQL<br/>SQLAlchemy async)]

    UI --> COORD
    CLI --> COORD
    COORD --> DB

    subgraph DRIVES[Concurrent drive workflows]
        DM[Drive Manager]
        W1[Drive Worker<br/>/dev/sr0]
        W2[Drive Worker<br/>/dev/sr1]
        DM --> W1
        DM --> W2
    end

    COORD --> DM
    W1 --> MKV[MakeMKV]
    W2 --> MKV

    COORD --> DEDUPE[Dedupe Service]
    COORD --> VERIFY[Verification<br/>ffprobe]
    COORD --> META[Metadata Service]
    COORD --> TRANS[Transcode Service<br/>HandBrakeCLI]
    COORD --> PUB[Publishing Service]

    META --> TMDB[TMDB API]
    META -. optional fallback and evidence .-> OMDB[OMDb API]
    META -. optional TV series cross-check .-> TVDB[TVDB v4 API]
    META -. optional episode evidence .-> OST[OpenSubtitles API]
    TRANS --> HB[HandBrakeCLI]
    PUB --> JF[Jellyfin / Filesystem]
    COORD -. optional advisory .-> LLM[OpenAI-compatible LLM<br/>Reasoning + Vision OCR]
```

### Pipeline

1. **Detect** — Poll for optical drive insertion and create an independent session per drive
2. **Scan** — MakeMKV reads disc structure and titles
3. **Rip** — Extract selected titles to MKV files; the disc is ejected when ripping completes
4. **Dedupe** — Remove duplicate title candidates from the automatic workflow while retaining files
5. **Identify** — Match shows and movies to TMDB; TheDiscDb can corroborate MakeMKV playlists for movies and complete TV episode assignments, with source order, runtime matching, persisted multi-disc continuity, and optional LLM assistance as fallback evidence
6. **Transcode** — HandBrake encodes identified/main-feature titles using configurable CPU cores
7. **Verify** — Available as a manual integrity and checksum action using ffprobe and MD5
8. **Publish** — Available as a manual Jellyfin/filesystem action after valid identification and transcoding

Automatic transcodes are stored under:

```text
transcode/movies/<title>/
transcode/shows/<title>/Season <number>/
transcode/unidentified/<title>/
```

The Settings page can connect DiscFoundry to PostgreSQL, create the configured database and tables, and migrate an existing SQLite database. SQLite remains available as the default and as a fallback backend.

When a disc is reinserted, DiscFoundry uses its stored scan fingerprint to reuse prior metadata and title outcomes. Existing successful output is skipped, while previously failed titles are automatically retried. Previously completed titles remain available for manual re-ripping.

The coordinator persists pipeline state and recovers interrupted operations after restart. Ripping can resume only when the source disc is still available; transcoding, verification, identification, and publishing resume from stored files and database state.

Sessions can be aborted from the Sessions list. The active MakeMKV process is stopped and unfinished titles are marked skipped.

### Metadata Providers

TMDB is the primary provider for movie and TV metadata matching. TVDB is an
optional secondary provider for TV-series cross-checking. OMDb is optional and
can provide a fallback when TMDB search is unavailable, as well as corroborating
title and IMDb evidence. OpenSubtitles is optional and can provide episode and
title evidence during TV episode assignment.

TheDiscDb is a read-only public catalog of DVD, Blu-ray, and UHD disc layouts.
After TMDB identifies a movie or show, DiscFoundry sends the TMDB ID to TheDiscDb
and compares returned playlist, duration, and size data with the local MakeMKV
scan. A strong movie match can select the correct feature playlist; a complete
show match can supply season and episode assignments. Partial, ambiguous, or
unavailable results leave existing DiscFoundry behavior unchanged.

TheDiscDb does not currently expose a public write API. DiscFoundry cannot submit
new disc data automatically. Contributions must use TheDiscDb's browser
workflow, which requires a MakeMKV scan-log upload, release details, title
labels, and review. See the [TheDiscDb contribution guide](https://thediscdb.com/help/contributing).

Configure the providers with the following environment variables or on the
Settings page:

- `DISCFOUNDRY_TMDB_API_KEY` — Primary movie and TV metadata provider
- `DISCFOUNDRY_TVDB_API_KEY` and optional `DISCFOUNDRY_TVDB_PIN` — TV-series cross-checking
- `DISCFOUNDRY_OMDB_API_KEY` — Optional OMDb fallback and metadata evidence
- `DISCFOUNDRY_OPENSUBTITLES_API_TOKEN` — Optional OpenSubtitles episode evidence

TVDB credentials are cached in memory and are not required for movie
identification. These providers, including TheDiscDb, are advisory; DiscFoundry remains authoritative for
pipeline state and destructive actions.

## Development

```bash
# Lint
uv run ruff check .

# Format
uv run ruff format .

# Type check (when basedpyright is installed)
uv run basedpyright

# Run tests
uv run pytest
```

## Project Structure

```
discfoundry/
├── src/discfoundry/
│   ├── cli/           # Typer CLI commands
│   ├── config/        # Pydantic settings
│   ├── database/      # SQLAlchemy async models
│   ├── services/      # Business logic
│   │   ├── tvdb.py    # Optional TVDB v4 cross-checking
│   │   └── thediscdb.py # Read-only TheDiscDb playlist matching
│   ├── llm/           # LLM integration (advisory)
│   ├── models/        # Data models
│   ├── templates/     # Jinja2 HTML templates
│   └── ui/            # UI utilities
├── docs/              # Documentation
└── tests/             # Test suite
```

## License

[MPL 2.0](LICENSE.md)

# OpenCode Instructions for DiscFoundry

## Project Overview
DiscFoundry is a self-hosted optical media ingestion platform that automates disc detection, ripping, verification, metadata lookup, transcoding, and publishing to media servers like Jellyfin.

## Development Workflow

### Before Making Changes
1. Run `uv run discfoundry doctor` to verify system dependencies
2. Check existing code patterns in the package you're modifying
3. Follow Pydantic conventions for models and settings

### Code Style
- Use ruff defaults (no custom config in pyproject.toml)
- Follow existing import patterns (async/await for database operations)
- Type hints are required (basedpyright enforced)
- Docstrings are optional but recommended for public APIs

### Testing
- Run `uv run pytest` to execute tests
- Tests and shared fixtures live under `tests/`; add focused coverage when changing behavior
- Test database operations against SQLite (aiosqlite)

### Linting & Type Checking
- `uv run ruff check .` — linting
- `uv run ruff format .` — formatting
- `uv run basedpyright` — type checking

## Architecture Notes

### Pipeline Flow
Detect → Scan → Rip → Verify → Identify → Transcode → Publish

### Key Patterns
- **Async everywhere**: Database operations use SQLAlchemy async
- **Settings via Pydantic**: All config through `DISCFOUNDRY_` env prefix
- **LLM is advisory**: Never let LLM make destructive decisions
- **Drive management**: Uses udev for device detection

### Database
- SQLAlchemy async with aiosqlite (SQLite)
- Tables: drives, disc_sessions, disc_titles, media_files, rip_attempts, transcode_jobs, publish_jobs, metadata_matches, episode_assignments, events, settings

### CLI Structure
- Typer-based CLI with subcommands
- Entry point: `discfoundry.__main__:main`
- Commands: scan, rip, transcode, verify, dedupe, serve, doctor

### Web UI
- FastAPI + Jinja2 with vanilla JavaScript and WebSockets
- Dashboard, drives, sessions, session_detail, logs, and settings templates

### Themes
- Built-in YAML themes live in `src/discfoundry/themes/`
- User-imported themes live under `<data_dir>/themes/`
- Themes can define `colors` and optional `fonts` maps
- Theme changes are applied dynamically in the web UI

## Important Notes

### Licensing
- The project is distributed under the Mozilla Public License 2.0; see `LICENSE.md`

### LLM Integration
- LLM is disabled by default
- OpenAI-compatible provider with multiple profiles
- Advisory only — core is authoritative for all operations
- Configuration in `config/__init__.py` and `llm/` package

### External Dependencies
- `makemkvcon` — MakeMKV command-line tool
- `HandBrakeCLI` — HandBrake command-line encoder
- `ffprobe` — FFprobe media analyzer
- All required for full functionality

### Legacy Code
- Standalone scripts in `src/` root are prototypes
- Not part of the installed package
- Reference only — do not modify for package features

## Common Tasks

### Adding a New CLI Command
1. Create new file in `cli/` (e.g., `cli/mycommand.py`)
2. Define Typer command function
3. Register in `cli/__init__.py` with `app.command()`

### Adding a New Service
1. Create new file in `services/`
2. Use async/await for database operations
3. Import from `database/` for table access
4. Follow existing patterns in `services/drive_manager.py`

### Modifying Database Schema
1. Update table definition in `database/`
2. Add migration if needed (currently using create_all)
3. Update related models in `models/`

### Working with LLM
1. Check if LLM is enabled in config
2. Use advisory patterns — never let LLM control drives or files directly
3. See `docs/llm/` for full architecture

## Verification Checklist

Before completing any task:
- [ ] Run `uv run ruff check .` — no linting errors
- [ ] Run `uv run basedpyright` — no type errors
- [ ] Run `uv run pytest` — all tests pass (if tests exist)
- [ ] Verify code follows existing patterns
- [ ] Check that destructive operations require explicit user confirmation
- [ ] Ensure LLM remains advisory (never authoritative)

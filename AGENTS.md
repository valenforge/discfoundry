# AGENTS.md

Guidance for AI coding agents working in this repository.

## Quick Reference

| Item | Value |
|------|-------|
| Python | 3.14 (`>=3.14` in pyproject.toml, `.python-version`) |
| Package manager | uv (build-backend: `uv_build`) |
| Entry point | `discfoundry = "discfoundry.__main__:main"` |
| CLI framework | Typer (`cli/__init__.py`) |
| Web framework | FastAPI + HTMX + Jinja2 |
| Database | SQLAlchemy async + aiosqlite (SQLite) |
| LLM | OpenAI-compatible provider, advisory only, disabled by default |
| External tools | `makemkvcon`, `HandBrakeCLI`, `ffprobe` |

## Commands

```bash
# Run CLI
uv run discfoundry scan
uv run discfoundry rip
uv run discfoundry dashboard
uv run discfoundry settings
uv run discfoundry doctor

# Lint/typecheck (dev deps: ruff, basedpyright)
uv run ruff check .
uv run basedpyright

# Run tests (pytest is a dev dep, but no tests exist yet)
uv run pytest
```

## Architecture

**Pipeline**: Detect → Scan → Rip → Verify → Identify → Transcode → Publish

**Entry flow**: `__main__.py` → `app.py` (re-exports Typer app) → `cli/__init__.py`

**Key packages under `src/discfoundry/`**:
- `cli/` — Typer commands: scan, rip, dashboard, settings, doctor
- `config/` — Pydantic Settings, env prefix `DISCFOUNDRY_`, loads `.env`
- `database/` — SQLAlchemy async, tables: drives, disc_sessions, disc_titles, media_files, rip_attempts, transcode_jobs, publish_jobs, metadata_matches, episode_assignments, events, settings
- `services/` — Business logic: drive_manager, makemkv, verification, metadata, thediscdb, transcode, publishing, dedupe, llm_advisory
- `providers/` — Provider abstraction layer
- `llm/` — OpenAI-compatible provider, multiple profiles (reasoning_advisor, assistant_chat, vision_ocr, embedding_model)
- `models/` — Data models
- `templates/` — Jinja2 HTML (base, dashboard, drives, sessions, session_detail, settings)
- `ui/` — UI utilities
- `utils/` — Shared helpers

**Drive management** (`services/drive_manager.py`): Uses udev for device detection. `DriveManager` orchestrates `DriveWorker` instances.

## Conventions

- No ruff config section in pyproject.toml — uses ruff defaults
- No pre-commit config file (despite pre-commit in dev deps)
- No CI workflows (no `.github/` directory)
- No existing `CLAUDE.md`, `.cursor/rules/`, `.github/copilot-instructions.md`, or `opencode.json`
- LLM is advisory only — DiscFoundry core is authoritative for all drive control, state transitions, and destructive actions

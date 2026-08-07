from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import uuid
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from discfoundry.config import LLMProfileSettings, LLMProviderSettings, get_settings, is_containerized, save_settings_to_env
from discfoundry.coordinator import get_coordinator
from discfoundry.database import (
    DiscSessionRow,
    DriveRow,
    EpisodeAssignmentRow,
    EventRow,
    LLMRequestRow,
    LLMRecommendationRow,
    MediaFileRow,
    MediaFingerprintRow,
    PublishJobRow,
    RipAttemptRow,
    TitleRow,
    TranscodeJobRow,
    MetadataMatchRow,
    async_session,
    clear_database_history,
    init_db,
    save_database_settings,
    setup_postgres,
    switch_to_sqlite,
)
from discfoundry.llm.prompts import PromptCategory
from discfoundry.llm.provider import OpenAICompatibleProvider
from discfoundry.llm.service import AdvisoryRequestError
from discfoundry.models import DriveState, LLMAdvisoryRequest, LLMHealthResponse, TitleState
from discfoundry.services.makemkv import (
    download_latest_keydb,
    fetch_latest_beta_key,
    get_makemkv_keydb_updated_at,
    get_makemkv_key,
    clear_makemkv_key_manual,
    mark_makemkv_key_manual,
    set_makemkv_key,
)
from discfoundry.services.publishing import PublishingService
from discfoundry.services.omdb import OMDbService
from discfoundry.services.opensubtitles import OpenSubtitlesService
from discfoundry.services.tvdb import TVDBService
from discfoundry.services.metadata import MetadataService
from discfoundry.themes import import_theme, load_themes
from discfoundry.utils import setup_logging
from sqlalchemy import delete, func, or_, select

logger = logging.getLogger("discfoundry.ui")


def _subtitle_streams(filepath: str | None) -> list[dict[str, str | int | None]]:
    if not filepath:
        return []
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "s",
                "-show_entries", "stream=index,codec_name:stream_tags=language,title",
                "-of", "json", filepath,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        payload = json.loads(result.stdout or "{}")
        return [
            {
                "index": stream.get("index"),
                "codec": stream.get("codec_name"),
                "language": stream.get("tags", {}).get("language"),
                "title": stream.get("tags", {}).get("title"),
            }
            for stream in payload.get("streams", [])
            if isinstance(stream, dict)
        ]
    except (FileNotFoundError, OSError, subprocess.SubprocessError, ValueError, TypeError):
        return []

try:
    app_version = version("discfoundry")
except PackageNotFoundError:
    app_version = "unknown"

app = FastAPI(title="DiscFoundry", version=app_version)
HANDBRAKE_PROFILES = ("dvd", "bluray", "uhd")
HANDBRAKE_PROFILE_OPTIONS = (
    "preset", "quality", "encoder", "cpu_cores", "preserve_chapters", "fail_on_missing_chapters",
    "subtitle_mode", "subtitle_default", "subtitle_languages",
)


def _display_disc_title(disc_title: str | None, volume_label: str | None) -> str | None:
    if volume_label and (
        not disc_title or re.fullmatch(r"[A-Z]\d(?:_t\d+)?", disc_title)
    ):
        return volume_label
    return disc_title


def _canonical_movie_title(title: str | None, year: int | None) -> str | None:
    if not title:
        return None
    return f"{title} ({year})" if year else title

_static_dir = Path(__file__).parent.parent / "static"
app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

_templates_dir = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(_templates_dir))


def _available_themes() -> dict[str, dict[str, Any]]:
    return load_themes(get_settings().data_dir / "themes")


template_globals = cast(dict[str, object], templates.env.globals)
template_globals["available_themes"] = _available_themes
template_globals["app_version"] = app_version

_connections: list[WebSocket] = []


def _parse_event_details(value: str | None) -> dict[str, Any] | str | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else value
    except (TypeError, ValueError):
        return value


def _review_reason_from_event(event: EventRow | None) -> tuple[str, str | None]:
    if event is None:
        return "missing_telemetry", None
    message = event.message or ""
    lowered = message.casefold()
    if "scan failed" in lowered:
        return "scan_failed", message
    if "identif" in lowered and any(marker in lowered for marker in ("failed", "error", "unidentified")):
        return "identification_failed", message
    if "failure" in lowered or "failed" in lowered or "error" in lowered:
        return "pipeline_failed", message
    return event.event_type or "pipeline_event", message or None


async def _broadcast(event_type: str, data: dict[str, Any]) -> None:
    payload = json.dumps({"type": event_type, "data": data})
    stale: list[WebSocket] = []
    for ws in _connections:
        try:
            await ws.send_text(payload)
        except Exception:
            stale.append(ws)
    for ws in stale:
        _connections.remove(ws)


# ─── Startup / Shutdown ──────────────────────────────────────────────

@app.on_event("startup")
async def _startup() -> None:
    setup_logging()
    await init_db()
    save_settings_to_env()
    coord = get_coordinator()
    await coord.initialize()
    coord.start_background()
    logger.info("DiscFoundry web UI started")


@app.on_event("shutdown")
async def _shutdown() -> None:
    coord = get_coordinator()
    coord.stop_background()


# ─── HTML Pages ──────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def page_dashboard(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {"request": request, "llm_enabled": get_settings().llm.enabled},
    )


@app.get("/api/themes")
async def api_themes() -> dict[str, dict[str, Any]]:
    return _available_themes()


@app.post("/api/themes/import")
async def api_import_theme(body: dict[str, Any]) -> dict[str, Any]:
    filename = body.get("filename")
    content = body.get("content")
    if not isinstance(filename, str) or not isinstance(content, str):
        raise HTTPException(status_code=400, detail="filename and content are required")
    try:
        theme = import_theme(filename, content, get_settings().data_dir / "themes")
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"theme": theme, "themes": _available_themes()}


@app.get("/sessions", response_class=HTMLResponse)
async def page_sessions(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "sessions.html", {"request": request})


@app.get("/sessions/{session_id}", response_class=HTMLResponse)
async def page_session_detail(request: Request, session_id: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "session_detail.html", {"request": request, "session_id": session_id}
    )


@app.get("/drives", response_class=HTMLResponse)
async def page_drives(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "drives.html", {"request": request})


@app.get("/settings", response_class=HTMLResponse)
async def page_settings(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "settings.html",
        {"request": request, "containerized": is_containerized()},
    )


@app.get("/about", response_class=HTMLResponse)
async def page_about(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "about.html", {"request": request})


@app.get("/logs", response_class=HTMLResponse)
async def page_logs(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "logs.html", {"request": request})


# ─── JSON API ────────────────────────────────────────────────────────

_LOG_CATEGORY_RE = re.compile(r"discfoundry(?:\.([\w.-]+))?")


def _read_log_entries() -> dict[str, list[str]]:
    log_path = get_settings().log_dir / "discfoundry.log"
    if not log_path.exists():
        return {}

    categories: dict[str, list[str]] = {}
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _LOG_CATEGORY_RE.search(line)
        category = match.group(1).split(".")[0] if match and match.group(1) else "app"
        categories.setdefault(category, []).append(line)
    return categories


def _clear_log_file() -> None:
    log_path = get_settings().log_dir / "discfoundry.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    file_handlers = [
        handler
        for handler in logging.getLogger("discfoundry").handlers
        if getattr(handler, "_discfoundry_file", False)
    ]
    for handler in file_handlers:
        handler.acquire()
        try:
            handler.flush()
            stream = getattr(handler, "stream", None)
            if stream is not None:
                stream.seek(0)
                stream.truncate(0)
                stream.flush()
        finally:
            handler.release()
    if not file_handlers:
        log_path.write_text("", encoding="utf-8")
    for rotated_path in log_path.parent.glob(f"{log_path.name}.*"):
        try:
            rotated_path.unlink()
        except OSError:
            logger.warning("Unable to remove rotated log file %s", rotated_path)


@app.get("/api/logs")
async def api_logs() -> dict[str, Any]:
    categories = _read_log_entries()
    response: dict[str, Any] = {
        "categories": [
            {"name": name, "count": len(lines)}
            for name, lines in sorted(categories.items())
        ]
    }
    return response


@app.post("/api/logs/clear")
async def api_clear_logs() -> dict[str, bool]:
    await asyncio.to_thread(_clear_log_file)
    return {"ok": True}


@app.get("/api/logs/{category}")
async def api_log_category(category: str) -> dict[str, Any]:
    categories = _read_log_entries()
    lines = categories.get(category, [])
    return {"category": category, "lines": lines[-1000:]}

@app.get("/api/drives")
async def api_drives() -> list[dict[str, Any]]:
    coord = get_coordinator()
    dm = coord.drive_manager
    return [d.model_dump() for d in dm.get_all_drives()]


def _existing_storage_path(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def _storage_volumes() -> list[dict[str, Any]]:
    settings = get_settings()
    configured_paths = (
        ("DiscFoundry data", settings.data_dir),
        ("Movies", Path(settings.jellyfin_movies_path))
        if settings.jellyfin_movies_path
        else None,
        ("Shows", Path(settings.jellyfin_shows_path))
        if settings.jellyfin_shows_path
        else None,
    )
    volumes: dict[int, dict[str, Any]] = {}
    unavailable: list[dict[str, Any]] = []

    for configured in configured_paths:
        if configured is None:
            continue
        label, path = configured
        try:
            volume_path = _existing_storage_path(path)
            stat = os.stat(volume_path)
            usage = os.statvfs(volume_path)
        except OSError as exc:
            unavailable.append({"label": label, "path": str(path), "error": str(exc)})
            continue

        volume = volumes.setdefault(
            stat.st_dev,
            {
                "paths": [],
                "total_bytes": usage.f_frsize * usage.f_blocks,
                "free_bytes": usage.f_frsize * usage.f_bavail,
            },
        )
        volume["paths"].append({"label": label, "path": str(path)})

    result = list(volumes.values())
    if unavailable:
        result.append({"unavailable": unavailable})
    return result


@app.get("/api/storage")
async def api_storage() -> dict[str, Any]:
    return {"volumes": await asyncio.to_thread(_storage_volumes)}


@app.post("/api/drives/{device:path}/eject")
async def api_eject_drive(device: str) -> dict[str, Any]:
    coord = get_coordinator()
    try:
        worker = coord.drive_manager.get_worker(device)
        if worker is None:
            return {"ok": False, "error": f"Drive {device} is not available"}
        if worker.current_session_id and worker.state in (
            DriveState.SCANNING,
            DriveState.RIPPING,
        ):
            await coord.abort_session(worker.current_session_id)
            # MakeMKV observes the abort event from its worker thread. Give it
            # a moment to release the optical device before calling eject.
            await asyncio.sleep(1)
        # Device commands can wait on the kernel while the tray is moving;
        # keep that blocking work off FastAPI's event loop.
        await asyncio.to_thread(coord.drive_manager.eject_drive, device)
        return {"ok": True, "device": device}
    except Exception as exc:
        logger.exception("Eject failed")
        return {"ok": False, "error": str(exc)}


@app.get("/api/sessions")
async def api_sessions() -> list[dict[str, Any]]:
    async with async_session() as db:
        result = await db.execute(
            select(DiscSessionRow).order_by(DiscSessionRow.created_at.desc())
        )
        rows = result.scalars().all()
        metadata_result = await db.execute(
            select(TitleRow.session_id, MetadataMatchRow.movie_title, MetadataMatchRow.year)
            .join(MetadataMatchRow, MetadataMatchRow.title_id == TitleRow.id)
            .where(MetadataMatchRow.movie_title.is_not(None))
            .order_by(MetadataMatchRow.created_at.asc())
        )
        movie_titles: dict[str, str | None] = {}
        for session_id, movie_title, year in metadata_result.all():
            movie_titles.setdefault(
                session_id,
                _canonical_movie_title(movie_title, year),
            )
        title_states_result = await db.execute(
            select(TitleRow.session_id, TitleRow.state)
        )
        title_states_by_session: dict[str, list[str]] = {}
        for session_id, state in title_states_result.all():
            title_states_by_session.setdefault(session_id, []).append(state)
        published_sessions = {
            session_id
            for session_id, states in title_states_by_session.items()
            if TitleState.PUBLISHED.value in states
            and all(state in {TitleState.PUBLISHED.value, TitleState.SKIPPED.value} for state in states)
        }
        return [
            {
                "id": r.id,
                "drive_device": r.drive_device,
                "disc_title": movie_titles.get(r.id) or _display_disc_title(r.disc_title, r.volume_label),
                "volume_id": r.volume_id,
                "poster_url": r.poster_url,
                "state": "published" if r.id in published_sessions else r.state,
                "can_abort": r.state not in {"complete", "published", "rip_complete", "failed"},
                "created_at": r.created_at.isoformat() if r.created_at is not None else None,
                "elapsed_seconds": max(
                    0,
                    int(((r.updated_at if r.state in {"complete", "published", "rip_complete", "failed"} and r.updated_at else datetime.now()) - r.created_at).total_seconds())
                ) if r.created_at is not None else 0,
            }
            for r in rows
        ]


@app.get("/api/sessions/{session_id}")
async def api_session_detail(session_id: str) -> dict[str, Any]:
    async with async_session() as db:
        result = await db.execute(
            select(DiscSessionRow).where(DiscSessionRow.id == session_id)
        )
        session = result.scalar_one_or_none()
        if not session:
            return {"error": "not found"}

        titles_q = await db.execute(
            select(TitleRow).where(TitleRow.session_id == session_id)
        )
        titles = titles_q.scalars().all()
        title_states = [title.state for title in titles]
        display_state = (
            "published"
            if TitleState.PUBLISHED.value in title_states
            and all(state in {TitleState.PUBLISHED.value, TitleState.SKIPPED.value} for state in title_states)
            else session.state
        )

        metadata_q = await db.execute(
            select(MetadataMatchRow)
            .join(TitleRow, MetadataMatchRow.title_id == TitleRow.id)
            .where(
                TitleRow.session_id == session_id,
                MetadataMatchRow.tmdb_id.is_not(None),
            )
            .order_by(MetadataMatchRow.created_at.asc())
        )
        metadata = metadata_q.scalars().first()
        tmdb_id = session.tmdb_id or (metadata.tmdb_id if metadata else None)
        tmdb_type = session.media_type or ("tv" if metadata and metadata.show_name else "movie")
        if not tmdb_id and session.poster_url and session.disc_title:
            poster_match = await asyncio.to_thread(
                get_coordinator().metadata.identify_disc,
                session.disc_title,
            )
            if poster_match.tmdb_id:
                tmdb_id = poster_match.tmdb_id
                tmdb_type = "tv" if poster_match.show_name else "movie"
                session.tmdb_id = tmdb_id
                session.media_type = tmdb_type
                await db.commit()
        tmdb_url = (
            f"https://www.themoviedb.org/{tmdb_type}/{tmdb_id}"
            if tmdb_id
            else None
        )
        display_title = _canonical_movie_title(
            metadata.movie_title if metadata and metadata.movie_title else None,
            metadata.year if metadata and metadata.movie_title else None,
        ) or _display_disc_title(session.disc_title, session.volume_label)

        events_q = await db.execute(
            select(EventRow).where(EventRow.session_id == session_id).order_by(EventRow.created_at.desc()).limit(50)
        )
        events = events_q.scalars().all()

        return {
            "id": session.id,
            "drive_device": session.drive_device,
            "disc_title": display_title,
            "volume_id": session.volume_id,
            "poster_url": session.poster_url,
            "tmdb_id": tmdb_id,
            "season": session.season,
            "tmdb_url": tmdb_url,
            "tmdb_configured": bool(get_settings().tmdb_api_key.strip()),
            "llm_enabled": get_settings().llm.enabled,
            "media_type": tmdb_type if tmdb_id else session.media_type,
            "state": display_state,
            "can_abort": display_state not in {"complete", "published", "rip_complete", "failed"},
            "can_rip": session.state in {"detected", "scanning", "scanned", "ripping"},
            "created_at": session.created_at.isoformat() if session.created_at is not None else None,
            "titles": [
                {
                    "id": t.id,
                    "name": t.name,
                    "source_title_id": t.source_title_id,
                    "chapters": t.chapters,
                    "playlist": t.playlist,
                    "segment_count": t.segment_count,
                    "segments": t.segments,
                    "duration_text": t.duration_text,
                    "size_text": t.size_text,
                    "content_role": t.content_role,
                    "content_role_confidence": t.content_role_confidence,
                    "content_role_evidence": t.content_role_evidence,
                    "state": t.state,
                    "filename": t.filename,
                    "error": t.error,
                    "rip_attempts": t.rip_attempts,
                    "progress": get_coordinator().get_title_progress(t.id),
                }
                for t in titles
            ],
            "events": [
                {
                    "event_type": e.event_type,
                    "message": e.message,
                    "details": e.details,
                    "created_at": e.created_at.isoformat() if e.created_at is not None else None,
                }
                for e in events
            ],
        }


@app.get("/api/tmdb/search")
async def api_tmdb_search(query: str) -> list[dict[str, object]]:
    return await asyncio.to_thread(get_coordinator().metadata.search_titles, query)


@app.get("/api/tmdb/tv/{tmdb_id}/seasons")
async def api_tmdb_seasons(tmdb_id: int) -> list[dict[str, Any]]:
    return await asyncio.to_thread(get_coordinator().metadata.get_tv_seasons, tmdb_id)


@app.post("/api/sessions/{session_id}/reassign-tmdb")
async def api_reassign_session_tmdb(
    session_id: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    try:
        tmdb_id = int(body["tmdb_id"])
        media_type = str(body["media_type"])
        title = str(body["title"])
        season_value = body.get("season")
        season = int(season_value) if season_value not in (None, "") else None
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "error": "Invalid TMDB selection"}

    try:
        reassigned = await get_coordinator().reassign_session_tmdb(
            session_id,
            tmdb_id,
            media_type,
            title,
            season,
        )
    except Exception as exc:
        logger.exception("TMDB reassignment failed for session %s", session_id)
        return {"ok": False, "error": str(exc)}
    return {"ok": reassigned, "error": None if reassigned else "Session not found"}


@app.get("/api/sessions/{session_id}/metadata-ranking")
async def api_metadata_ranking(session_id: str) -> dict[str, Any]:
    """Return deterministic metadata candidates and the latest LLM recommendation."""
    async with async_session() as db:
        session_result = await db.execute(
            select(DiscSessionRow).where(DiscSessionRow.id == session_id)
        )
        session = session_result.scalar_one_or_none()
        title_result = await db.execute(
            select(TitleRow).where(TitleRow.session_id == session_id)
        )
        titles = list(title_result.scalars())
        recommendation_result = await db.execute(
            select(LLMRecommendationRow)
            .where(
                LLMRecommendationRow.session_id == session_id,
                LLMRecommendationRow.rec_type == PromptCategory.METADATA_RANKING.value,
            )
            .order_by(LLMRecommendationRow.created_at.desc())
            .limit(1)
        )
        recommendation = recommendation_result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    disc_title = session.source_disc_title or session.disc_title or session.volume_label or ""
    candidates = await asyncio.to_thread(
        MetadataService().rank_disc_candidates,
        disc_title,
        volume_label=session.volume_label or "",
        title_names=[title.name for title in titles if title.name],
        title_durations=[title.duration_seconds for title in titles if title.duration_seconds],
    )
    result: dict[str, Any] = {
        "session_id": session_id,
        "disc_title": _display_disc_title(session.disc_title, session.volume_label),
        "llm_enabled": get_settings().llm.enabled,
        "candidates": candidates[:12],
        "recommendation": None,
    }
    if recommendation:
        try:
            payload = json.loads(recommendation.payload or "{}")
        except json.JSONDecodeError:
            payload = {}
        result["recommendation"] = {
            "id": recommendation.id,
            "confidence": recommendation.confidence,
            "reasoning": recommendation.reasoning,
            "accepted": recommendation.accepted,
            "rankings": payload.get("rankings", []),
            "created_at": recommendation.created_at.isoformat() if recommendation.created_at else None,
        }
    return result


@app.post("/api/sessions/{session_id}/metadata-ranking")
async def api_run_metadata_ranking(session_id: str) -> dict[str, Any]:
    """Re-run ranking using the same deterministic candidate set used by identification."""
    ranked = await api_metadata_ranking(session_id)
    candidates = ranked["candidates"]
    if get_settings().llm.enabled and len(candidates) >= 2:
        advisory = get_coordinator().advisory
        payload = [
            {
                "id": candidate.get("tmdb_id"),
                "media_type": candidate.get("media_type"),
                "title": candidate.get("title"),
                "year": candidate.get("year"),
                "evidence_score": candidate.get("score"),
                "matched_evidence": candidate.get("matched_evidence"),
            }
            for candidate in candidates
        ]
        try:
            recommendation = await advisory.advise(
                PromptCategory.METADATA_RANKING,
                untrusted={
                    "title": str(ranked["disc_title"] or ""),
                    "candidates": json.dumps(payload),
                },
                user_kwargs={
                    "title": str(ranked["disc_title"] or ""),
                    "candidates_json": json.dumps(payload),
                },
                session_id=session_id,
            )
            ranked["recommendation"] = recommendation
        except AdvisoryRequestError as exc:
            ranked["llm_error"] = str(exc)
    return ranked


@app.post("/api/sessions/{session_id}/metadata-ranking/accept")
async def api_accept_metadata_ranking(session_id: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        tmdb_id = int(body["tmdb_id"])
        media_type = str(body["media_type"])
        title = str(body["title"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="tmdb_id, media_type, and title are required")
    if media_type not in {"tv", "movie"}:
        raise HTTPException(status_code=400, detail="media_type must be tv or movie")

    ranked = await api_metadata_ranking(session_id)
    allowed = any(
        str(candidate.get("tmdb_id")) == str(tmdb_id)
        and str(candidate.get("media_type")) == media_type
        for candidate in ranked.get("candidates", [])
    )
    if not allowed:
        raise HTTPException(status_code=400, detail="Selection is not one of the supplied candidates")

    async with async_session() as db:
        recommendation_result = await db.execute(
            select(LLMRecommendationRow)
            .where(
                LLMRecommendationRow.session_id == session_id,
                LLMRecommendationRow.rec_type == PromptCategory.METADATA_RANKING.value,
            )
            .order_by(LLMRecommendationRow.created_at.desc())
            .limit(1)
        )
        recommendation = recommendation_result.scalar_one_or_none()
        if recommendation:
            try:
                rankings = json.loads(recommendation.payload or "{}").get("rankings", [])
            except json.JSONDecodeError:
                rankings = []
            recommendation.accepted = any(
                isinstance(item, dict)
                and str(item.get("id")) == str(tmdb_id)
                and str(item.get("media_type")) == media_type
                for item in rankings
            )
            await db.commit()

    reassigned = await get_coordinator().reassign_session_tmdb(
        session_id, tmdb_id, media_type, title
    )
    if not reassigned:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True, "accepted_recommendation": bool(recommendation and recommendation.accepted)}


@app.get("/api/titles/{session_id}/{title_id}")
async def api_title_detail(session_id: str, title_id: int) -> dict[str, Any]:
    async with async_session() as db:
        result = await db.execute(
            select(TitleRow).where(
                TitleRow.session_id == session_id,
                TitleRow.id == title_id,
            )
        )
        title = result.scalar_one_or_none()
        if not title:
            return {"error": "not found"}

        media_q = await db.execute(
            select(MediaFileRow).where(MediaFileRow.title_id == title_id)
        )
        media = media_q.scalar_one_or_none()

        meta_q = await db.execute(
            select(MetadataMatchRow).where(MetadataMatchRow.title_id == title_id)
        )
        meta = meta_q.scalar_one_or_none()

        transcode_q = await db.execute(
            select(TranscodeJobRow).where(TranscodeJobRow.title_id == title_id)
        )
        transcode = transcode_q.scalar_one_or_none()
        subtitle_streams = await asyncio.to_thread(
            _subtitle_streams,
            title.output_file or title.filename,
        )

        return {
            "title": {
                "id": title.id,
                "session_id": title.session_id,
                "name": title.name,
                "source_title_id": title.source_title_id,
                "chapters": title.chapters,
                "playlist": title.playlist,
                "segment_count": title.segment_count,
                "segments": title.segments,
                "duration_text": title.duration_text,
                "duration_seconds": title.duration_seconds,
                "size_text": title.size_text,
                "size_bytes": title.size_bytes,
                "content_role": title.content_role,
                "content_role_confidence": title.content_role_confidence,
                "content_role_evidence": title.content_role_evidence,
                "state": title.state,
                "filename": title.filename,
                "output_file": title.output_file,
                "error": title.error,
                "rip_attempts": title.rip_attempts,
                "subtitle_streams": subtitle_streams,
            },
            "media": {
                "container_format": media.container_format if media else None,
                "video_codec": media.video_codec if media else None,
                "video_profile": media.video_profile if media else None,
                "video_width": media.video_width if media else None,
                "video_height": media.video_height if media else None,
                "video_bitrate": media.video_bitrate if media else None,
                "video_scan_type": media.video_scan_type if media else None,
                "audio_codec": media.audio_codec if media else None,
                "audio_channels": media.audio_channels if media else None,
                "audio_bitrate": media.audio_bitrate if media else None,
                "duration_seconds": media.duration_seconds if media else None,
                "frame_count": media.frame_count if media else None,
                "md5_hash": media.md5_hash if media else None,
            } if media else None,
            "metadata": {
                "show_name": meta.show_name if meta else None,
                "movie_title": meta.movie_title if meta else None,
                "year": meta.year if meta else None,
                "season": meta.season if meta else None,
                "episode": meta.episode if meta else None,
                "episode_end": meta.episode_end if meta else None,
                "tmdb_id": meta.tmdb_id if meta else None,
                "confidence": meta.confidence if meta else None,
                "confirmed": meta.confirmed if meta else False,
                "evidence": (
                    json.loads(meta.evidence_json)
                    if meta and meta.evidence_json
                    else {}
                ),
            } if meta else None,
            "transcode": {
                "state": transcode.state if transcode else None,
                "input_file": transcode.input_file if transcode else None,
                "output_file": transcode.output_file if transcode else None,
                "elapsed_seconds": transcode.elapsed_seconds if transcode else None,
                "error": transcode.error if transcode else None,
            } if transcode else None,
        }


@app.get("/api/sessions/{session_id}/titles/{title_id}/preview")
async def api_title_preview(request: Request, session_id: str, title_id: int) -> StreamingResponse:
    async with async_session() as db:
        result = await db.execute(
            select(TitleRow).where(
                TitleRow.session_id == session_id,
                TitleRow.id == title_id,
            )
        )
        title = result.scalar_one_or_none()

    if not title or title.state not in {"transcoded", "publishing"} or not title.output_file:
        raise HTTPException(status_code=404, detail="Preview is only available after transcoding")

    media_path = Path(title.output_file)
    try:
        media_path = media_path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Preview file is no longer available") from exc
    if not media_path.is_file():
        raise HTTPException(status_code=404, detail="Preview file is no longer available")

    file_size = media_path.stat().st_size
    range_header = request.headers.get("range")
    start = 0
    end = file_size - 1
    status_code = 200
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'inline; filename="{media_path.name}"',
        "Content-Type": "video/x-matroska" if media_path.suffix.lower() == ".mkv" else "video/mp4",
    }
    if range_header:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match or file_size == 0:
            raise HTTPException(
                status_code=416,
                detail="Invalid byte range",
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        requested_start, requested_end = match.groups()
        if requested_start:
            start = int(requested_start)
            end = int(requested_end) if requested_end else file_size - 1
        else:
            suffix_length = int(requested_end)
            if suffix_length <= 0:
                raise HTTPException(
                    status_code=416,
                    detail="Invalid byte range",
                    headers={"Content-Range": f"bytes */{file_size}"},
                )
            start = max(file_size - suffix_length, 0)
        if start >= file_size or start > end:
            raise HTTPException(
                status_code=416,
                detail="Invalid byte range",
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        end = min(end, file_size - 1)
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    content_length = end - start + 1
    headers["Content-Length"] = str(content_length)

    def stream_file():
        with media_path.open("rb") as media_file:
            media_file.seek(start)
            remaining = content_length
            while remaining:
                chunk = media_file.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(stream_file(), status_code=status_code, headers=headers)


@app.get("/api/queue")
async def api_queue() -> dict[str, Any]:
    coord = get_coordinator()
    status = await coord.get_queue_status()
    return status.model_dump()


@app.get("/api/events")
async def api_events(limit: int = 100) -> list[dict[str, Any]]:
    async with async_session() as db:
        result = await db.execute(
            select(EventRow).order_by(EventRow.created_at.desc()).limit(limit)
        )
        rows = result.scalars().all()
        return [
            {
                "id": e.id,
                "event_type": e.event_type,
                "message": e.message,
                "session_id": e.session_id,
                "title_id": e.title_id,
                "created_at": e.created_at.isoformat() if e.created_at is not None else None,
                "details": _parse_event_details(e.details),
            }
            for e in rows
        ]


@app.get("/api/identification/review-queue")
async def api_identification_review_queue(limit: int = 50) -> list[dict[str, Any]]:
    """Return sessions whose latest identification needs human review."""
    limit = max(1, min(limit, 200))
    threshold = get_settings().metadata_auto_accept_threshold
    async with async_session() as db:
        session_result = await db.execute(
            select(DiscSessionRow)
            .where(DiscSessionRow.state.not_in(["detected", "scanning", "ripping"]))
            .order_by(DiscSessionRow.updated_at.desc())
        )
        sessions = list(session_result.scalars())
        queue: list[dict[str, Any]] = []
        for session in sessions:
            event_result = await db.execute(
                select(EventRow)
                .where(
                    EventRow.session_id == session.id,
                    EventRow.event_type == "identification_outcome",
                )
                .order_by(EventRow.created_at.desc())
                .limit(1)
            )
            event = event_result.scalars().first()
            details = _parse_event_details(event.details) if event else None
            if isinstance(details, dict):
                status = str(details.get("status") or "unknown")
                confidence = float(details.get("confidence") or 0.0)
                needs_review = status != "identified" or confidence < threshold
            else:
                status = "unidentified" if not session.tmdb_id else "unknown"
                confidence = 0.0
                needs_review = not session.tmdb_id
            if not needs_review:
                continue
            reason_detail = None
            if not isinstance(details, dict):
                recent_events_result = await db.execute(
                    select(EventRow)
                    .where(
                        EventRow.session_id == session.id,
                        EventRow.event_type.in_(["scan", "identify", "session"]),
                    )
                    .order_by(EventRow.created_at.desc())
                    .limit(20)
                )
                recent_events = list(recent_events_result.scalars())
                failure_event = next(
                    (
                        candidate
                        for candidate in recent_events
                        if any(
                            marker in (candidate.message or "").casefold()
                            for marker in ("failed", "failure", "error", "unidentified")
                        )
                    ),
                    recent_events[0] if recent_events else None,
                )
                reason, reason_detail = _review_reason_from_event(failure_event)
            else:
                reason = details.get("reason")
            queue.append({
                "session_id": session.id,
                "disc_title": _display_disc_title(session.disc_title, session.volume_label),
                "state": session.state,
                "media_type": session.media_type,
                "confidence": confidence,
                "status": status,
                "reason": reason,
                "reason_detail": reason_detail,
                "candidates": details.get("candidates", []) if isinstance(details, dict) else [],
                "updated_at": session.updated_at.isoformat() if session.updated_at else None,
                "session_url": f"/sessions/{session.id}",
            })
            if len(queue) >= limit:
                break
        return queue


@app.get("/api/identification/stats")
async def api_identification_stats() -> dict[str, Any]:
    """Return aggregate identification outcomes and failure reasons."""
    async with async_session() as db:
        result = await db.execute(
            select(EventRow)
            .where(EventRow.event_type == "identification_outcome")
            .order_by(EventRow.created_at.desc())
        )
        rows = list(result.scalars())

    statuses: dict[str, int] = {}
    phases: dict[str, int] = {}
    reasons: dict[str, int] = {}
    confidences: list[float] = []
    for row in rows:
        details = _parse_event_details(row.details)
        if not isinstance(details, dict):
            continue
        status = str(details.get("status") or "unknown")
        phase = str(details.get("phase") or "unknown")
        reason = details.get("reason")
        statuses[status] = statuses.get(status, 0) + 1
        phases[phase] = phases.get(phase, 0) + 1
        if reason:
            reason_key = str(reason)
            reasons[reason_key] = reasons.get(reason_key, 0) + 1
        confidence = details.get("confidence")
        if isinstance(confidence, (int, float)):
            confidences.append(float(confidence))

    completed = sum(statuses.get(status, 0) for status in ("identified", "unidentified", "failure"))
    identified = statuses.get("identified", 0)
    return {
        "attempts": len(rows),
        "completed": completed,
        "identified": identified,
        "success_rate": identified / completed if completed else 0.0,
        "average_confidence": sum(confidences) / len(confidences) if confidences else 0.0,
        "by_status": statuses,
        "by_phase": phases,
        "by_reason": reasons,
        "recent": [
            {
                "session_id": row.session_id,
                "title_id": row.title_id,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "details": _parse_event_details(row.details),
            }
            for row in rows[:20]
        ],
    }


@app.get("/api/stats")
async def api_stats() -> dict[str, Any]:
    async with async_session() as db:
        total_sessions = await db.execute(select(func.count()).select_from(DiscSessionRow))
        ripped_titles = await db.execute(
            select(func.count(func.distinct(RipAttemptRow.title_id))).where(
                RipAttemptRow.returncode == 0
            )
        )
        completed_sessions = await db.execute(
            select(func.count()).select_from(DiscSessionRow).where(
                DiscSessionRow.state.in_(["rip_complete", "complete", "published"])
            )
        )
        failed_sessions = await db.execute(
            select(func.count()).select_from(DiscSessionRow).where(
                DiscSessionRow.state == "failed"
            )
        )
        total_media = await db.execute(
            select(func.count()).select_from(TitleRow).where(
                TitleRow.output_file.is_not(None),
                TitleRow.state.in_(["transcoded", "published"]),
            )
        )

        return {
            "total_sessions": total_sessions.scalar() or 0,
            "total_titles": ripped_titles.scalar() or 0,
            "completed_titles": completed_sessions.scalar() or 0,
            "failed_titles": failed_sessions.scalar() or 0,
            "total_media_files": total_media.scalar() or 0,
        }


@app.post("/api/settings/reset-history")
async def api_reset_history(body: dict[str, Any]) -> dict[str, Any]:
    if body.get("confirmation") != "RESET":
        raise HTTPException(status_code=400, detail="Confirmation must be RESET")

    async with async_session() as db:
        active = await db.execute(
            select(func.count())
            .select_from(DiscSessionRow)
            .where(
                DiscSessionRow.state.in_([
                    "scanning", "ripping", "verifying", "identifying",
                    "transcoding", "publishing",
                ])
            )
        )
        if active.scalar() or 0:
            raise HTTPException(
                status_code=409,
                detail="Cannot reset history while a session is active",
            )

    await clear_database_history()

    logger.warning("Database history reset through the settings UI")
    return {"ok": True}


@app.get("/api/sessions/{session_id}/episode-options")
async def api_episode_options(session_id: str) -> dict[str, object]:
    return await get_coordinator().get_episode_review_options(session_id)


@app.post("/api/sessions/{session_id}/episode-review")
async def api_episode_review(
    session_id: str,
    body: dict[str, Any],
) -> dict[str, object]:
    assignments = body.get("assignments")
    if not isinstance(assignments, list):
        return {"ok": False, "error": "assignments must be a list"}
    excluded_title_ids = body.get("excluded_title_ids", [])
    if not isinstance(excluded_title_ids, list):
        return {"ok": False, "error": "excluded_title_ids must be a list"}
    override_detection = body.get("override_detection", False)
    if not isinstance(override_detection, bool):
        return {"ok": False, "error": "override_detection must be a boolean"}
    try:
        ok, message = await get_coordinator().apply_episode_review(
            session_id,
            assignments,
            excluded_title_ids,
            override_detection,
        )
        return {"ok": ok, "message": message} if ok else {"ok": False, "error": message}
    except Exception as exc:
        logger.exception("Episode review failed for session %s", session_id)
        return {"ok": False, "error": f"Unable to apply episode assignments: {exc}"}


# ─── LLM Advisory API ───────────────────────────────────────────────

@app.get("/api/llm/health")
async def api_llm_health() -> dict[str, Any]:
    coord = get_coordinator()
    svc = coord.advisory
    if not svc.enabled:
        return LLMHealthResponse(enabled=False, status="disabled").model_dump()
    health = await svc.health()
    return LLMHealthResponse(
        enabled=True,
        status=health.status.value,
        latency_ms=health.latency_ms,
        models_available=health.models_available,
        error=health.error,
    ).model_dump()


@app.post("/api/llm/advise")
async def api_llm_advise(body: LLMAdvisoryRequest) -> dict[str, Any]:
    coord = get_coordinator()
    svc = coord.advisory
    if not svc.enabled:
        return {"error": "LLM integration is disabled"}

    try:
        category = PromptCategory(body.category)
    except ValueError:
        valid = [c.value for c in PromptCategory]
        return {"error": f"Unknown category '{body.category}'. Valid: {valid}"}

    try:
        result = await svc.advise(
            category=category,
            untrusted=body.untrusted,
            trusted=body.trusted,
            user_kwargs=body.untrusted,
            session_id=body.session_id,
            title_id=body.title_id,
            profile_name=body.profile_name,
        )
        return {"ok": True, "result": result}
    except AdvisoryRequestError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        logger.exception("LLM advisory endpoint error")
        return {"ok": False, "error": str(exc)}


@app.post("/api/llm/chat")
async def api_llm_chat(body: dict[str, Any]) -> dict[str, Any]:
    """Answer a read-only question using a bounded snapshot of DiscFoundry state."""
    coord = get_coordinator()
    svc = coord.advisory
    if not svc.enabled:
        return {"ok": False, "error": "LLM integration is disabled"}

    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        return {"ok": False, "error": "question is required"}
    question = question.strip()[:4000]

    history = body.get("history", [])
    if not isinstance(history, list):
        history = []
    history_lines = []
    for item in history[-8:]:
        if isinstance(item, dict):
            role = item.get("role")
            content = item.get("content")
            if role in {"user", "assistant"} and isinstance(content, str):
                history_lines.append(f"{role}: {content[:1000]}")
    conversation = "\n".join([*history_lines, f"user: {question}"])

    async with async_session() as db:
        session_result = await db.execute(
            select(DiscSessionRow).order_by(DiscSessionRow.created_at.desc()).limit(20)
        )
        session_rows = list(session_result.scalars())
        session_ids = [session.id for session in session_rows]
        title_result = await db.execute(
            select(TitleRow).where(TitleRow.session_id.in_(session_ids))
        )
        titles_by_session: dict[str, list[dict[str, Any]]] = {}
        for title in title_result.scalars():
            progress = coord.get_title_progress(title.id)
            titles_by_session.setdefault(title.session_id, []).append(
                {
                    "id": title.id,
                    "name": title.name,
                    "state": title.state,
                    "progress": progress,
                }
            )
        sessions = [
            {
                "id": session.id,
                "disc": session.disc_title or session.volume_label,
                "drive": session.drive_device,
                "state": session.state,
                "created_at": session.created_at.isoformat() if session.created_at else None,
                "titles": titles_by_session.get(session.id, []),
            }
            for session in session_rows
        ]
        event_result = await db.execute(
            select(EventRow).order_by(EventRow.created_at.desc()).limit(20)
        )
        events = [
            {
                "type": event.event_type,
                "message": event.message[:500],
                "session_id": event.session_id,
                "created_at": event.created_at.isoformat() if event.created_at else None,
            }
            for event in event_result.scalars()
        ]

    settings = get_settings()
    safe_settings = {
        "database_backend": settings.database_backend,
        "data_dir": str(settings.data_dir),
        "makemkv_minlength": settings.makemkv_minlength,
        "makemkv_scan_timeout_minutes": settings.makemkv_scan_timeout_minutes,
         "makemkv_title_timeout_minutes": settings.makemkv_title_timeout_minutes,
         "makemkv_rip_retries": settings.makemkv_rip_retries,
         "verification_auto": settings.verification_auto,
         "verification_hash": settings.verification_hash,
        "title_selection_policy": settings.title_selection_policy,
        "dedupe_enabled": settings.dedupe_enabled,
        "handbrake_preset": settings.handbrake_preset,
        "handbrake_quality": settings.handbrake_quality,
        "handbrake_encoder": settings.handbrake_encoder,
        "handbrake_preserve_chapters": settings.handbrake_preserve_chapters,
        "handbrake_subtitle_mode": settings.handbrake_subtitle_mode,
        "handbrake_subtitle_default": settings.handbrake_subtitle_default,
        "handbrake_subtitle_languages": settings.handbrake_subtitle_languages,
        "jellyfin_configured": bool(settings.jellyfin_url),
        "llm_enabled": settings.llm.enabled,
        "llm_provider_url": settings.llm.provider.base_url,
        "llm_assistant_model": settings.llm.profiles.get("assistant_chat", LLMProfileSettings()).model,
    }
    context = {
        "drives": [drive.model_dump() for drive in coord.drive_manager.get_all_drives()],
        "sessions": sessions,
        "recent_events": events,
        "settings": safe_settings,
    }

    try:
        result = await svc.advise(
            category=PromptCategory.ASSISTANT_QUESTION,
            untrusted={
                "live_discfoundry_context": json.dumps(context, default=str),
                "conversation": conversation,
            },
            trusted={
                "runtime_settings": json.dumps(safe_settings, default=str),
            },
            user_kwargs={"question": conversation},
            profile_name="assistant_chat",
        )
        answer = result.get("answer") if isinstance(result, dict) else None
        if not isinstance(answer, str) or not answer.strip():
            return {"ok": False, "error": "The assistant returned an empty response"}
        return {"ok": True, "answer": answer.strip()}
    except AdvisoryRequestError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        logger.exception("LLM chat endpoint error")
        return {"ok": False, "error": str(exc)}


@app.get("/api/llm/requests")
async def api_llm_requests(limit: int = 50) -> list[dict[str, Any]]:
    async with async_session() as db:
        result = await db.execute(
            select(LLMRequestRow).order_by(LLMRequestRow.created_at.desc()).limit(limit)
        )
        rows = result.scalars().all()
        return [
            {
                "id": r.id,
                "request_type": r.request_type,
                "state": r.state,
                "model_name": r.model_name,
                "tokens_in": r.tokens_in,
                "tokens_out": r.tokens_out,
                "latency_ms": r.latency_ms,
                "error": r.error,
                "session_id": r.session_id,
                "title_id": r.title_id,
                "created_at": r.created_at.isoformat() if r.created_at is not None else None,
                "completed_at": r.completed_at.isoformat() if r.completed_at is not None else None,
            }
            for r in rows
        ]


@app.get("/api/llm/categories")
async def api_llm_categories() -> list[dict[str, str]]:
    return [{"value": c.value, "name": c.name} for c in PromptCategory]


# ─── Phase 2: Error Explanations, Summaries, Why Waiting ──────────────

@app.post("/api/llm/explain-error")
async def api_llm_explain_error(body: dict[str, Any]) -> dict[str, Any]:
    """Get an LLM explanation for a pipeline error."""
    coord = get_coordinator()
    svc = coord.advisory
    if not svc.enabled:
        return {"error": "LLM integration is disabled"}

    req = body.get("request", body)
    error_msg = req.get("error_message", "")
    error_context = req.get("error_context", {})
    if not isinstance(error_context, dict):
        error_context = {"provided_context": str(error_context)}
    session_id = req.get("session_id") or error_context.get("session_id")
    title_id = req.get("title_id") or error_context.get("title_id")
    try:
        title_id = int(title_id) if title_id is not None else None
    except (TypeError, ValueError):
        title_id = None
    session_id = str(session_id) if session_id is not None else None

    diagnostics: dict[str, Any] = {}
    async with async_session() as db:
        if title_id is not None:
            title_result = await db.execute(
                select(TitleRow).where(TitleRow.id == int(title_id))
            )
            title = title_result.scalar_one_or_none()
            if title:
                diagnostics["title"] = {
                    "id": title.id,
                    "name": title.name,
                    "source_title_id": title.source_title_id,
                    "playlist": title.playlist,
                    "duration_seconds": title.duration_seconds,
                    "size_bytes": title.size_bytes,
                    "state": title.state,
                    "rip_attempts": title.rip_attempts,
                }
                session_id = session_id or title.session_id
        if session_id:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == str(session_id))
            )
            session = session_result.scalar_one_or_none()
            if session:
                diagnostics["session"] = {
                    "id": session.id,
                    "drive_device": session.drive_device,
                    "volume_label": session.volume_label,
                    "disc_title": session.disc_title,
                    "source_disc_title": session.source_disc_title,
                    "state": session.state,
                }
                if session.drive_device:
                    drive_result = await db.execute(
                        select(DriveRow).where(DriveRow.device == session.drive_device)
                    )
                    drive = drive_result.scalar_one_or_none()
                    if drive:
                        diagnostics["drive"] = {
                            "device": drive.device,
                            "name": drive.name,
                            "state": drive.state,
                            "disc_label": drive.disc_label,
                            "updated_at": drive.updated_at.isoformat() if drive.updated_at else None,
                        }
        if title_id is not None or session_id:
            attempt_query = select(RipAttemptRow).order_by(RipAttemptRow.created_at.desc()).limit(5)
            if title_id is not None:
                attempt_query = attempt_query.where(RipAttemptRow.title_id == int(title_id))
            elif session_id:
                attempt_query = attempt_query.where(RipAttemptRow.title_session_id == str(session_id))
            attempts = await db.execute(attempt_query)
            diagnostics["rip_attempts"] = [
                {
                    "title_id": attempt.title_id,
                    "title_name": attempt.title_name,
                    "returncode": attempt.returncode,
                    "elapsed_seconds": attempt.elapsed_seconds,
                    "error": attempt.error,
                    "makemkv_output": (
                        attempt.output_log[-6000:]
                        if attempt.output_log
                        else None
                    ),
                    "created_at": attempt.created_at.isoformat() if attempt.created_at else None,
                }
                for attempt in attempts.scalars()
            ]
            event_query = (
                select(EventRow)
                .where(EventRow.event_type == "rip")
                .order_by(EventRow.created_at.desc())
                .limit(12)
            )
            if title_id is not None:
                event_query = event_query.where(EventRow.title_id == int(title_id))
            elif session_id:
                event_query = event_query.where(EventRow.session_id == str(session_id))
            events = await db.execute(event_query)
            diagnostics["recent_rip_events"] = [
                {
                    "message": event.message,
                    "details": event.details,
                    "created_at": event.created_at.isoformat() if event.created_at else None,
                }
                for event in events.scalars()
            ]

    log_categories = _read_log_entries()
    diagnostics["application_logs"] = {
        category: lines[-20:]
        for category in ("makemkv", "drive_manager", "coordinator")
        if (lines := log_categories.get(category))
    }
    error_context = {**error_context, "diagnostics": diagnostics}
    context_text = json.dumps(error_context, default=str)
    # Local models commonly expose a 4096-token context window. Keep enough
    # room for the system prompt and an actual explanation response.
    if len(context_text) > 2500:
        context_text = context_text[:2500] + "\n[diagnostic context truncated]"

    try:
        try:
            result = await svc.advise(
                category=PromptCategory.ERROR_EXPLANATION,
                untrusted={"error": error_msg, "context": context_text},
                trusted={},
                user_kwargs={"error": error_msg, "context": context_text},
                session_id=session_id,
                title_id=title_id,
                profile_name="reasoning_advisor",
            )
        except AdvisoryRequestError as exc:
            logger.warning("LLM error explanation unavailable: %s", exc)
            result = {}
        explanation = result.get("explanation") or result.get("raw")
        if not explanation:
            try:
                fallback = await svc.advise(
                    category=PromptCategory.ASSISTANT_QUESTION,
                    untrusted={"error": error_msg, "diagnostics": context_text},
                    trusted={},
                    user_kwargs={
                        "question": (
                            "Explain this specific DiscFoundry rip failure using the captured "
                            f"technical evidence. Do not give a generic explanation.\n"
                            f"Error: {error_msg}\nDiagnostics: {context_text}"
                        ),
                    },
                    session_id=session_id,
                    title_id=title_id,
                    profile_name="assistant_chat",
                )
            except AdvisoryRequestError as exc:
                logger.warning("LLM error explanation fallback unavailable: %s", exc)
                fallback = {}
            explanation = fallback.get("answer")
        if not explanation:
            logger.warning(
                "LLM returned an empty error explanation for session=%s title=%s",
                session_id,
                title_id,
            )
            evidence: list[str] = [
                "The configured LLM returned no explanation, so this report is based on captured DiscFoundry diagnostics.",
                f"Reported error: {error_msg or 'No error message was provided.'}",
            ]
            if diagnostics.get("title"):
                title = diagnostics["title"]
                evidence.append(
                    "Title: "
                    f"{title.get('name') or 'Unknown'} "
                    f"(state={title.get('state') or 'unknown'}, "
                    f"attempts={title.get('rip_attempts', 0)})"
                )
            attempts = diagnostics.get("rip_attempts") or []
            if attempts:
                attempt = attempts[0]
                evidence.append(
                    "Latest rip attempt: "
                    f"return code={attempt.get('returncode')}, "
                    f"error={attempt.get('error') or 'none'}"
                )
                if attempt.get("makemkv_output"):
                    evidence.append(f"MakeMKV output:\n{attempt['makemkv_output']}")
            for category, lines in diagnostics.get("application_logs", {}).items():
                if lines:
                    evidence.append(f"Recent {category} log entries:\n" + "\n".join(lines[-5:]))
            return {"ok": True, "explanation": "\n\n".join(evidence), "fallback": True}
        return {"ok": True, "explanation": explanation}
    except Exception as exc:
        logger.exception("LLM error explanation failed")
        return {"ok": False, "error": str(exc)}


@app.post("/api/llm/summarize-session")
async def api_llm_summarize_session(body: dict[str, Any]) -> dict[str, Any]:
    """Get an LLM summary of a completed session."""
    coord = get_coordinator()
    svc = coord.advisory
    if not svc.enabled:
        return {"error": "LLM integration is disabled"}

    req = body.get("request", body)
    session_id = req.get("session_id", "")
    disc_label = req.get("disc_label", "Unknown")
    titles_completed = req.get("titles_completed", 0)
    titles_failed = req.get("titles_failed", 0)
    total_size_gb = req.get("total_size_gb", 0.0)
    elapsed_minutes = req.get("elapsed_minutes", 0.0)
    events = req.get("events", [])

    try:
        result = await svc.advise(
            category=PromptCategory.COMPLETION_SUMMARY,
            untrusted={
                "session_id": session_id,
                "disc_label": disc_label,
                "titles_completed": str(titles_completed),
                "titles_failed": str(titles_failed),
                "total_size_gb": str(total_size_gb),
                "elapsed_minutes": str(elapsed_minutes),
                "events_json": str(events),
            },
            trusted={},
            user_kwargs={
                "session_id": session_id,
                "disc_label": disc_label,
                "titles_completed": str(titles_completed),
                "titles_failed": str(titles_failed),
                "total_size_gb": str(total_size_gb),
                "elapsed_minutes": str(elapsed_minutes),
                "events_json": str(events),
            },
            session_id=session_id,
            profile_name="assistant_chat",
        )
        summary = result.get("summary") or result.get("raw") or str(result)
        return {"ok": True, "summary": summary}
    except Exception as exc:
        logger.exception("LLM session summary failed")
        return {"ok": False, "error": str(exc)}


@app.post("/api/llm/why-waiting")
async def api_llm_why_waiting(body: dict[str, Any]) -> dict[str, Any]:
    """Get an LLM explanation of why an item is waiting."""
    coord = get_coordinator()
    svc = coord.advisory
    req = body.get("request", body)
    item_name = req.get("item_name") or req.get("session_id", "Unknown")
    current_state = req.get("current_state") or req.get("reason", "unknown")
    queue_position = req.get("queue_position", 0)
    active_operations = req.get("active_operations", 0)
    queue_details = req.get("queue_details", "")
    drive_device = req.get("drive_device", "")
    titles = req.get("titles", [])

    title_states = ", ".join(f"{t.get('name', 'Unknown')} ({t.get('state', 'unknown')})" for t in titles) if titles else "none"

    def fallback_explanation() -> str:
        counts: dict[str, int] = {}
        for title in titles:
            state = title.get("state", "unknown")
            counts[state] = counts.get(state, 0) + 1
        state_summary = ", ".join(f"{count} {state}" for state, count in counts.items()) or "no titles"
        if current_state == "ripping":
            return f"Automatic ripping is in progress on {drive_device or 'the optical drive'}. Title status: {state_summary}."
        if current_state == "scanned":
            return f"The scan is complete and the automatic rip selection is being prepared. Title status: {state_summary}."
        if current_state == "failed":
            return "This session has failed. Check the session event log for the operation and error details."
        return f"The session is currently {current_state}. Title status: {state_summary}."

    if not svc.enabled:
        return {"ok": True, "explanation": fallback_explanation() + " LLM explanations are disabled."}

    try:
        result = await svc.advise(
            category=PromptCategory.WHY_WAITING,
            untrusted={
                "item_name": item_name,
                "current_state": current_state,
                "queue_position": str(queue_position),
                "active_operations": str(active_operations),
                "queue_details": str(queue_details),
                "drive_device": drive_device,
                "title_states": title_states,
            },
            trusted={},
            user_kwargs={
                "item_name": item_name,
                "current_state": current_state,
                "queue_position": str(queue_position),
                "active_operations": str(active_operations),
                "queue_details": str(queue_details),
                "drive_device": drive_device,
                "title_states": title_states,
            },
            profile_name="reasoning_advisor",
        )
        explanation = (
            result.get("explanation")
            or result.get("reason")
            or result.get("raw")
            or fallback_explanation()
        )
        return {"ok": True, "explanation": explanation}
    except Exception as exc:
        logger.warning("LLM why-waiting unavailable; using deterministic explanation: %s", exc)
        return {
            "ok": True,
            "explanation": fallback_explanation() + " LLM explanation unavailable.",
        }


# ─── Settings API ────────────────────────────────────────────────────

@app.api_route("/api/llm/models", methods=["GET", "POST"])
async def api_llm_models(body: dict[str, Any] | None = None) -> dict[str, Any]:
    settings = get_settings()
    try:
        provider_settings = settings.llm.provider
        if body is not None:
            provider_settings = LLMProviderSettings(
                base_url=str(body.get("base_url", provider_settings.base_url)).strip(),
                api_key=str(body.get("api_key", provider_settings.api_key)),
                timeout_seconds=provider_settings.timeout_seconds,
                max_retries=0,
            )
        provider = OpenAICompatibleProvider(provider_settings)
        models = await provider.list_models()
        version = await provider.server_version()
        owner_names = {model.owned_by.casefold() for model in models if model.owned_by}
        base_url = provider_settings.base_url.strip()
        provider_name = (
            "Lemonade"
            if "lemonade" in owner_names
            else "Ollama"
            if urlsplit(base_url).port == 11434
            else "LLM provider"
        )
        return {
            "models": [
                {
                    "id": model.id,
                    "owned_by": model.owned_by,
                    "capabilities": model.capabilities,
                }
                for model in models
            ],
            "provider_name": provider_name,
            "version": version,
        }
    except Exception as exc:
        logger.warning("Unable to list LLM models: %s", exc)
        return {"models": [], "error": str(exc)}


@app.post("/api/llm/test-connection")
async def api_llm_test_connection(body: dict[str, Any]) -> dict[str, Any]:
    """Test an unsaved provider URL without changing the active configuration."""
    settings = get_settings()
    base_url = str(body.get("base_url", "")).strip()
    if not base_url:
        return {"models": [], "error": "Provider base URL is required"}
    provider_settings = LLMProviderSettings(
        base_url=base_url,
        api_key=str(body.get("api_key", settings.llm.provider.api_key)),
        timeout_seconds=settings.llm.provider.timeout_seconds,
        max_retries=0,
    )
    try:
        provider = OpenAICompatibleProvider(provider_settings)
        models = await provider.list_models()
        version = await provider.server_version()
        owner_names = {model.owned_by.casefold() for model in models if model.owned_by}
        provider_name = (
            "Lemonade"
            if "lemonade" in owner_names
            else "Ollama"
            if urlsplit(base_url).port == 11434
            else "LLM provider"
        )
        return {
            "models": [{"id": model.id, "owned_by": model.owned_by} for model in models],
            "provider_name": provider_name,
            "version": version,
        }
    except Exception as exc:
        logger.warning("Unable to test LLM provider URL %s: %s", base_url, exc)
        return {"models": [], "error": str(exc)}

@app.get("/api/settings")
async def api_get_settings() -> dict[str, Any]:
    settings = get_settings()
    theme = {"dark": "valenforge-dark", "light": "valenforge-light"}.get(settings.ui_theme, settings.ui_theme)
    llm = settings.llm
    makemkv_key = await asyncio.to_thread(get_makemkv_key)
    if not makemkv_key:
        try:
            makemkv_key = await asyncio.to_thread(fetch_latest_beta_key)
            await asyncio.to_thread(set_makemkv_key, makemkv_key)
            await asyncio.to_thread(clear_makemkv_key_manual)
        except Exception as exc:
            logger.info("MakeMKV beta key could not be fetched: %s", exc)
    response: dict[str, Any] = {
        "makemkv_minlength": settings.makemkv_minlength,
        "makemkv_scan_timeout_minutes": settings.makemkv_scan_timeout_minutes,
        "makemkv_title_timeout_minutes": settings.makemkv_title_timeout_minutes,
        "makemkv_rip_retries": settings.makemkv_rip_retries,
        "verification_auto": settings.verification_auto,
        "verification_hash": settings.verification_hash,
        "title_selection_policy": settings.title_selection_policy,
        "dedupe_enabled": settings.dedupe_enabled,
        "makemkv_key": makemkv_key,
        "makemkv_keydb_updated_at": get_makemkv_keydb_updated_at(),
         "handbrake_preset": settings.handbrake_preset,
         "handbrake_quality": settings.handbrake_quality,
         "handbrake_encoder": settings.handbrake_encoder,
         "handbrake_cpu_cores": settings.handbrake_cpu_cores,
         "transcode_max_concurrent": settings.transcode_max_concurrent,
        "handbrake_preserve_chapters": settings.handbrake_preserve_chapters,
        "handbrake_subtitle_mode": settings.handbrake_subtitle_mode,
        "handbrake_subtitle_default": settings.handbrake_subtitle_default,
        "handbrake_subtitle_languages": settings.handbrake_subtitle_languages,
        "handbrake_cpu_max_cores": os.cpu_count() or 1,
        "tmdb_api_key": settings.tmdb_api_key,
        "tvdb_api_key": settings.tvdb_api_key,
         "tvdb_pin": settings.tvdb_pin,
         "omdb_api_key": settings.omdb_api_key,
         "opensubtitles_api_token": settings.opensubtitles_api_token,
        "jellyfin_url": settings.jellyfin_url,
        "jellyfin_api_key": settings.jellyfin_api_key,
        "jellyfin_media_path": settings.jellyfin_media_path,
        "jellyfin_movies_path": settings.jellyfin_movies_path,
        "jellyfin_shows_path": settings.jellyfin_shows_path,
        "dedupe_threshold": settings.dedupe_threshold,
        "metadata_auto_accept_threshold": settings.metadata_auto_accept_threshold,
        "episode_auto_accept_threshold": settings.episode_auto_accept_threshold,
        "llm_recommendation_threshold": settings.llm_recommendation_threshold,
        "identification_aggressiveness": settings.identification_aggressiveness,
        "web_host": settings.web_host,
        "web_port": settings.web_port,
        "ui_theme": theme,
        "notifications_enabled": settings.notifications_enabled,
        "notifications_session": settings.notifications_session,
        "notifications_session_start": settings.notifications_session_start,
        "notifications_session_complete": settings.notifications_session_complete,
        "notifications_ripping": settings.notifications_ripping,
        "notifications_ripping_start": settings.notifications_ripping_start,
        "notifications_ripping_complete": settings.notifications_ripping_complete,
        "notifications_transcoding": settings.notifications_transcoding,
        "notifications_transcoding_start": settings.notifications_transcoding_start,
        "notifications_transcoding_complete": settings.notifications_transcoding_complete,
        "notifications_publishing": settings.notifications_publishing,
        "notifications_publishing_start": settings.notifications_publishing_start,
        "notifications_publishing_complete": settings.notifications_publishing_complete,
        "database_backend": settings.database_backend,
        "postgres_host": settings.postgres_host,
        "postgres_port": settings.postgres_port,
        "postgres_database": settings.postgres_database,
        "postgres_username": settings.postgres_username,
        "llm_enabled": llm.enabled,
        "llm_base_url": llm.provider.base_url,
        "llm_api_key": llm.provider.api_key,
        "llm_timeout_seconds": llm.provider.timeout_seconds,
        "llm_max_retries": llm.provider.max_retries,
        "llm_max_concurrent": llm.concurrency.max_concurrent_requests,
        "llm_request_queue_size": llm.concurrency.request_queue_size,
        "llm_max_context_tokens": llm.policies.max_context_tokens,
        "llm_sanitize_untrusted": llm.policies.sanitize_untrusted_text,
        "llm_allow_network_fetch": llm.policies.allow_network_fetch,
        "llm_profile_reasoning_advisor": llm.profiles.get("reasoning_advisor", LLMProfileSettings()).model,
        "llm_profile_assistant_chat": llm.profiles.get("assistant_chat", LLMProfileSettings()).model,
        "llm_profile_vision_ocr": llm.profiles.get("vision_ocr", LLMProfileSettings()).model,
        "llm_profile_embedding_model": llm.profiles.get("embedding_model", LLMProfileSettings()).model,
    }
    for profile in HANDBRAKE_PROFILES:
        for option in HANDBRAKE_PROFILE_OPTIONS:
            response[f"handbrake_{profile}_{option}"] = getattr(settings, f"handbrake_{profile}_{option}")
        response[f"handbrake_{profile}_cpu_max_cores"] = os.cpu_count() or 1
    return response


@app.put("/api/settings")
async def api_update_settings(body: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    allowed_fields = {
         "makemkv_minlength", "makemkv_scan_timeout_minutes", "makemkv_title_timeout_minutes", "makemkv_rip_retries",
         "verification_auto", "verification_hash",
         "handbrake_preset", "handbrake_quality", "handbrake_encoder", "handbrake_cpu_cores",
         "transcode_max_concurrent",
        "handbrake_preserve_chapters", "handbrake_subtitle_mode", "handbrake_subtitle_default", "handbrake_subtitle_languages",
         "tmdb_api_key", "tvdb_api_key", "tvdb_pin", "omdb_api_key", "opensubtitles_api_token", "jellyfin_url", "jellyfin_api_key", "jellyfin_media_path",
        "jellyfin_movies_path", "jellyfin_shows_path",
        "dedupe_threshold", "dedupe_enabled", "title_selection_policy", "metadata_auto_accept_threshold", "episode_auto_accept_threshold",
         "llm_recommendation_threshold", "identification_aggressiveness", "web_host", "web_port", "ui_theme", "notifications_enabled",
        "notifications_session", "notifications_ripping", "notifications_transcoding",
        "notifications_publishing", "notifications_session_start", "notifications_session_complete",
        "notifications_ripping_start", "notifications_ripping_complete",
        "notifications_transcoding_start", "notifications_transcoding_complete",
        "notifications_publishing_start", "notifications_publishing_complete",
    }
    allowed_fields.update(
        f"handbrake_{profile}_{option}"
        for profile in HANDBRAKE_PROFILES
        for option in HANDBRAKE_PROFILE_OPTIONS
    )
    llm_fields = {
        "llm_enabled", "llm_base_url", "llm_api_key", "llm_timeout_seconds",
        "llm_max_retries", "llm_max_concurrent", "llm_request_queue_size",
        "llm_max_context_tokens", "llm_sanitize_untrusted", "llm_allow_network_fetch",
        "llm_profile_reasoning_advisor",
        "llm_profile_assistant_chat", "llm_profile_vision_ocr", "llm_profile_embedding_model",
    }
    updated: list[str] = []

    if is_containerized():
        body = {key: value for key, value in body.items() if key not in {"web_host", "web_port"}}

    if "makemkv_key" in body:
        key = str(body["makemkv_key"]).strip()
        if key:
            await asyncio.to_thread(set_makemkv_key, key)
            await asyncio.to_thread(mark_makemkv_key_manual)
            updated.append("makemkv_key")

    # Update standard fields
    for key, value in body.items():
        if key not in allowed_fields:
            continue
        old_val = getattr(settings, key, None)
        if old_val is None:
            continue
        if key == "ui_theme":
            available_themes = _available_themes()
            if value not in available_themes and value not in {"dark", "light", "system"}:
                continue
        try:
            if key.startswith("notifications_"):
                coerced = value if isinstance(value, bool) else str(value).lower() == "true"
            elif key.endswith("_preserve_chapters") or key.endswith("_fail_on_missing_chapters") or key in {"verification_auto", "verification_hash"}:
                coerced = value if isinstance(value, bool) else str(value).lower() == "true"
            elif key.endswith("_subtitle_mode") and value not in {"all", "forced", "none"}:
                continue
            elif key.endswith("_subtitle_default") and value not in {"none", "first"}:
                continue
            elif key == "title_selection_policy" and value not in {"all", "main"}:
                continue
            elif key == "identification_aggressiveness" and value not in {"conservative", "balanced", "aggressive"}:
                continue
            else:
                coerced = type(old_val)(value)
        except (ValueError, TypeError):
            continue
        setattr(settings, key, coerced)
        updated.append(key)

    # Update LLM fields
    llm = settings.llm
    for key, value in body.items():
        if key not in llm_fields:
            continue
        try:
            if key == "llm_enabled":
                llm.enabled = bool(value)
            elif key == "llm_base_url":
                llm.provider.base_url = str(value).strip()
            elif key == "llm_api_key":
                llm.provider.api_key = str(value)
            elif key == "llm_timeout_seconds":
                llm.provider.timeout_seconds = int(value)
            elif key == "llm_max_retries":
                llm.provider.max_retries = int(value)
            elif key == "llm_max_concurrent":
                llm.concurrency.max_concurrent_requests = int(value)
            elif key == "llm_request_queue_size":
                llm.concurrency.request_queue_size = int(value)
            elif key == "llm_max_context_tokens":
                llm.policies.max_context_tokens = int(value)
            elif key == "llm_sanitize_untrusted":
                llm.policies.sanitize_untrusted_text = bool(value)
            elif key == "llm_allow_network_fetch":
                llm.policies.allow_network_fetch = bool(value)
            elif key.startswith("llm_profile_"):
                profile_name = key.replace("llm_profile_", "")
                if profile_name not in llm.profiles:
                    llm.profiles[profile_name] = LLMProfileSettings()
                llm.profiles[profile_name].model = str(value)
            updated.append(key)
        except (ValueError, TypeError):
            continue

    if updated:
        await save_database_settings()
        if "transcode_max_concurrent" in updated:
            get_coordinator().set_transcode_concurrency(settings.transcode_max_concurrent)
        if any(key in llm_fields for key in updated):
            get_coordinator().advisory.reset_runtime()
    return {"updated": updated}


@app.post("/api/settings/postgres")
async def api_setup_postgres(body: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    try:
        settings.postgres_host = str(body.get("host", "")).strip()
        settings.postgres_port = int(body.get("port", 5432))
        settings.postgres_database = str(body.get("database", "discfoundry")).strip()
        settings.postgres_username = str(body.get("username", "")).strip()
        settings.postgres_password = str(body.get("password", ""))
        result = await setup_postgres(migrate_sqlite=bool(body.get("migrate_sqlite", True)))
        save_settings_to_env()
        await init_db()
        return {"ok": True, **result}
    except Exception as exc:
        logger.exception("PostgreSQL setup failed")
        raise HTTPException(
            status_code=400,
            detail="PostgreSQL setup failed. Check the DiscFoundry server log for details.",
        ) from exc


@app.post("/api/settings/sqlite")
async def api_use_sqlite() -> dict[str, Any]:
    try:
        result = await switch_to_sqlite(migrate_postgres=True)
        save_settings_to_env()
        await init_db()
        return {"ok": True, "backend": "sqlite", **result}
    except Exception as exc:
        logger.exception("SQLite switch failed")
        raise HTTPException(
            status_code=400,
            detail="SQLite switch failed. Check the DiscFoundry server log for details.",
        ) from exc


@app.post("/api/makemkv/refresh-key")
async def api_refresh_makemkv_key() -> dict[str, Any]:
    try:
        key = await asyncio.to_thread(fetch_latest_beta_key)
        await asyncio.to_thread(set_makemkv_key, key)
        await asyncio.to_thread(clear_makemkv_key_manual)
        return {"ok": True, "key": key}
    except Exception as exc:
        logger.warning("MakeMKV beta key refresh failed: %s", exc)
        return {"ok": False, "error": str(exc)}


@app.post("/api/makemkv/refresh-keydb")
async def api_refresh_makemkv_keydb() -> dict[str, Any]:
    try:
        path = await asyncio.to_thread(download_latest_keydb)
        return {
            "ok": True,
            "path": str(path),
            "updated_at": await asyncio.to_thread(get_makemkv_keydb_updated_at),
        }
    except Exception as exc:
        logger.warning("MakeMKV KEYDB refresh failed: %s", exc)
        return {"ok": False, "error": str(exc)}


@app.post("/api/jellyfin/health")
async def api_jellyfin_health() -> dict[str, Any]:
    return await asyncio.to_thread(PublishingService().jellyfin_health)


@app.post("/api/metadata/test-connections")
async def api_test_metadata_connections(body: dict[str, Any] | None = None) -> dict[str, object]:
    values = body or {}
    def optional(result: dict[str, object], configured: bool) -> dict[str, object]:
        return result if configured else {"ok": True, "skipped": True, "message": "Not configured"}

    tmdb_key = str(values.get("tmdb_api_key") or "").strip()
    tvdb_key = str(values.get("tvdb_api_key") or "").strip()
    omdb_key = str(values.get("omdb_api_key") or "").strip()
    opensubtitles_token = str(values.get("opensubtitles_api_token") or "").strip()
    tmdb = optional(await asyncio.to_thread(MetadataService().test_connection, tmdb_key), bool(tmdb_key))
    tvdb = optional(
        await asyncio.to_thread(TVDBService().test_connection, tvdb_key, str(values.get("tvdb_pin") or "")),
        bool(tvdb_key),
    )
    omdb = optional(await asyncio.to_thread(OMDbService().test_connection, omdb_key), bool(omdb_key))
    opensubtitles = await asyncio.to_thread(OpenSubtitlesService(opensubtitles_token).test_connection)
    services = {"tmdb": tmdb, "tvdb": tvdb, "omdb": omdb, "opensubtitles": opensubtitles}
    return {"ok": all(result.get("ok") for result in services.values()), "services": services}


@app.get("/api/filesystem/directories")
async def api_filesystem_directories(path: str = "") -> dict[str, object]:
    requested = Path(path).expanduser() if path else Path.home()
    try:
        directory = requested.resolve()
        while not directory.is_dir() and directory != directory.parent:
            directory = directory.parent
        entries = sorted(
            (
                {"name": entry.name, "path": str(entry)}
                for entry in directory.iterdir()
                if entry.is_dir()
            ),
            key=lambda item: str(item["name"]).casefold(),
        )
        return {
            "ok": True,
            "path": str(directory),
            "parent": str(directory.parent) if directory != directory.parent else None,
            "entries": entries,
        }
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}


# ─── Actions ─────────────────────────────────────────────────────────

@app.post("/api/sessions")
async def api_create_session() -> dict[str, Any]:
    coord = get_coordinator()
    drives = coord.drive_manager.get_all_drives()
    idle_drives = [d for d in drives if d.state.value == "idle"]

    if not idle_drives:
        return {"error": "no idle drives available"}

    drive = idle_drives[0]
    session_id = uuid.uuid4().hex

    # Reserve the drive before starting the asynchronous scan. Otherwise the
    # polling thread can detect the same disc and create a second session.
    worker = coord.drive_manager.get_worker(drive.device)
    if worker is not None:
        worker.set_state(DriveState.SCANNING)
        worker.current_session_id = session_id

    async with async_session() as db:
        drive_result = await db.execute(
            select(DriveRow).where(DriveRow.device == drive.device)
        )
        drive_row = drive_result.scalar_one_or_none()
        if drive_row is None:
            db.add(DriveRow(
                device=drive.device,
                name=drive.name,
                state=DriveState.SCANNING.value,
                disc_label=drive.disc_label,
                current_session_id=session_id,
            ))
        else:
            drive_row.name = drive.name
            drive_row.state = DriveState.SCANNING.value
            drive_row.disc_label = drive.disc_label
            drive_row.current_session_id = session_id
        await db.flush()
        session = DiscSessionRow(
            id=session_id,
            drive_device=drive.device,
            state="detected",
        )
        db.add(session)
        await db.commit()

    asyncio.create_task(coord.scan_disc(session_id))

    return {"session_id": session_id, "drive_device": drive.device}


@app.post("/api/sessions/{session_id}/rip/{title_id}")
async def api_rip_title(session_id: str, title_id: int) -> dict[str, str]:
    coord = get_coordinator()
    asyncio.create_task(coord.rip_title(session_id, title_id))
    return {"status": "queued"}


@app.post("/api/sessions/{session_id}/abort")
async def api_abort_session(session_id: str) -> dict[str, Any]:
    aborted = await get_coordinator().abort_session(session_id)
    if not aborted:
        return {"ok": False, "error": "session not found"}
    return {"ok": True}


@app.delete("/api/sessions/{session_id}")
async def api_delete_session(session_id: str) -> dict[str, Any]:
    # Stop active work before removing the rows it may still be using.
    await get_coordinator().abort_session(session_id)

    async with async_session() as db:
        session_result = await db.execute(
            select(DiscSessionRow).where(DiscSessionRow.id == session_id)
        )
        session = session_result.scalar_one_or_none()
        if session is None:
            return {"ok": False, "error": "session not found"}

        title_result = await db.execute(
            select(TitleRow.id).where(TitleRow.session_id == session_id)
        )
        title_ids = list(title_result.scalars())

        # Remove rows that reference titles before deleting the titles.
        for model in (
            MediaFileRow,
            TranscodeJobRow,
            PublishJobRow,
            MetadataMatchRow,
            EpisodeAssignmentRow,
        ):
            await db.execute(delete(model).where(model.title_id.in_(title_ids)))

        await db.execute(delete(LLMRecommendationRow).where(
            or_(
                LLMRecommendationRow.session_id == session_id,
                LLMRecommendationRow.title_id.in_(title_ids),
            )
        ))
        await db.execute(delete(LLMRequestRow).where(
            or_(
                LLMRequestRow.session_id == session_id,
                LLMRequestRow.title_id.in_(title_ids),
            )
        ))
        await db.execute(delete(RipAttemptRow).where(
            or_(
                RipAttemptRow.title_session_id == session_id,
                RipAttemptRow.title_id.in_(title_ids),
            )
        ))
        await db.execute(delete(MediaFingerprintRow).where(
            or_(
                MediaFingerprintRow.session_id == session_id,
                MediaFingerprintRow.title_id.in_(title_ids),
            )
        ))
        await db.execute(delete(EventRow).where(EventRow.session_id == session_id))
        await db.execute(delete(TitleRow).where(TitleRow.session_id == session_id))

        if session.drive_device:
            drive_result = await db.execute(
                select(DriveRow).where(DriveRow.device == session.drive_device)
            )
            drive = drive_result.scalar_one_or_none()
            if drive and drive.current_session_id == session_id:
                drive.current_session_id = None
                drive.state = DriveState.IDLE.value

        await db.execute(delete(DiscSessionRow).where(DiscSessionRow.id == session_id))
        await db.commit()

    return {"ok": True}


@app.post("/api/sessions/{session_id}/verify/{title_id}")
async def api_verify_title(session_id: str, title_id: int) -> dict[str, str]:
    coord = get_coordinator()
    asyncio.create_task(coord.verify_title(session_id, title_id))
    return {"status": "started"}


@app.post("/api/sessions/{session_id}/identify/{title_id}")
async def api_identify_title(session_id: str, title_id: int) -> dict[str, str]:
    coord = get_coordinator()
    asyncio.create_task(coord.identify_title(session_id, title_id))
    return {"status": "started"}


@app.post("/api/titles/{title_id}/transcode")
async def api_transcode_title(title_id: int) -> dict[str, str]:
    coord = get_coordinator()
    coord.queue_transcode(title_id)
    return {"status": "queued"}


@app.post("/api/titles/{title_id}/publish")
async def api_publish_title(title_id: int) -> dict[str, str]:
    coord = get_coordinator()
    asyncio.create_task(coord.publish_title(title_id))
    return {"status": "started"}


@app.delete("/api/titles/{title_id}/transcode")
async def api_delete_transcode(title_id: int) -> dict[str, object]:
    deleted, message = await get_coordinator().delete_unpublished_transcode(title_id)
    if not deleted:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message}


# ─── WebSocket ───────────────────────────────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    _connections.append(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            if msg.get("type") == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        _connections.remove(websocket)
    except Exception:
        if websocket in _connections:
            _connections.remove(websocket)


def create_app() -> FastAPI:
    return app

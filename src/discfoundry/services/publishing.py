from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from xml.sax.saxutils import escape

import requests

from discfoundry.config import get_settings

logger = logging.getLogger("discfoundry.publishing")


class PublishingService:
    def __init__(self) -> None:
        self.settings = get_settings()

    def is_configured(self) -> bool:
        return bool(self.settings.jellyfin_url and self.settings.jellyfin_api_key)

    def jellyfin_health(self) -> dict[str, object]:
        """Check Jellyfin connectivity, visible libraries, and publish paths."""
        settings = self.settings
        checks: list[dict[str, object]] = []

        if not settings.jellyfin_url or not settings.jellyfin_api_key:
            return {
                "ok": False,
                "status": "error",
                "checks": [{
                    "name": "configuration",
                    "status": "error",
                    "message": "Jellyfin URL and API key are required",
                }],
            }

        headers = {"X-Emby-Token": settings.jellyfin_api_key}
        base_url = settings.jellyfin_url.rstrip("/")
        try:
            response = requests.get(
                f"{base_url}/System/Info",
                headers=headers,
                timeout=10,
            )
            response.raise_for_status()
            info = response.json()
            checks.append({
                "name": "connection",
                "status": "ok",
                "message": f"{info.get('ServerName') or 'Jellyfin'} v{info.get('Version') or 'unknown'}",
            })
        except (requests.RequestException, TypeError, ValueError) as exc:
            logger.info("Jellyfin health connection check failed: %s", exc)
            checks.append({
                "name": "connection",
                "status": "error",
                "message": str(exc) or "Unable to retrieve server information",
            })
            return {"ok": False, "status": "error", "checks": checks}

        libraries: list[dict[str, object]] = []
        try:
            response = requests.get(
                f"{base_url}/Library/VirtualFolders",
                headers=headers,
                timeout=10,
            )
            response.raise_for_status()
            raw_libraries = response.json()
            if isinstance(raw_libraries, list):
                libraries = [item for item in raw_libraries if isinstance(item, dict)]
            checks.append({
                "name": "libraries",
                "status": "ok" if libraries else "warning",
                "message": f"{len(libraries)} {'library' if len(libraries) == 1 else 'libraries'} visible",
            })
        except (requests.RequestException, TypeError, ValueError) as exc:
            logger.info("Jellyfin health library check failed: %s", exc)
            checks.append({
                "name": "libraries",
                "status": "error",
                "message": str(exc) or "Unable to list Jellyfin libraries",
            })

        configured_paths = {
            "movies_path": settings.jellyfin_movies_path,
            "shows_path": settings.jellyfin_shows_path,
        }
        if settings.jellyfin_media_path and not any(configured_paths.values()):
            configured_paths = {"media_path": settings.jellyfin_media_path}

        for name, raw_path in configured_paths.items():
            path = Path(raw_path) if raw_path else None
            if path is None:
                checks.append({
                    "name": name,
                    "status": "warning",
                    "message": "No local publish path configured",
                })
            elif not path.exists():
                checks.append({"name": name, "status": "error", "message": f"Path does not exist: {path}"})
            elif not path.is_dir():
                checks.append({"name": name, "status": "error", "message": f"Path is not a directory: {path}"})
            elif not os.access(path, os.R_OK | os.W_OK):
                checks.append({"name": name, "status": "error", "message": f"Path is not readable and writable: {path}"})
            else:
                checks.append({"name": name, "status": "ok", "message": f"Readable and writable: {path}"})

        status = "error" if any(check["status"] == "error" for check in checks) else (
            "warning" if any(check["status"] == "warning" for check in checks) else "ok"
        )
        return {"ok": status == "ok", "status": status, "checks": checks}

    def _media_root(self, library_name: str = "") -> Path:
        settings = self.settings
        if library_name == "Movies" and settings.jellyfin_movies_path:
            return Path(settings.jellyfin_movies_path)
        if library_name == "TV Shows" and settings.jellyfin_shows_path:
            return Path(settings.jellyfin_shows_path)
        if settings.jellyfin_media_path:
            return Path(settings.jellyfin_media_path) / library_name
        return settings.publish_dir / library_name

    def publish_file(
        self,
        source_file: str,
        library_name: str = "Movies",
        *,
        target_filename: str = "",
        target_subdirectory: str = "",
        nfo_content: str = "",
        nfo_directory: Path | None = None,
        trigger_refresh: bool = True,
    ) -> dict[str, object]:
        target_dir = self._media_root(library_name)
        if target_subdirectory:
            target_dir /= target_subdirectory
        target_dir.mkdir(parents=True, exist_ok=True)

        if not target_filename:
            target_filename = Path(source_file).name

        target_path = target_dir / target_filename

        try:
            shutil.copy2(source_file, str(target_path))
            if nfo_content:
                nfo_path = (nfo_directory or target_dir) / f"{target_path.stem}.nfo"
                nfo_path.write_text(nfo_content, encoding="utf-8")
            logger.info("Published: %s -> %s", source_file, target_path)

            if trigger_refresh and self.is_configured():
                self._trigger_jellyfin_scan(library_name)

            return {
                "status": "complete",
                "target_path": str(target_path),
                "library": library_name,
            }

        except Exception as e:
            logger.exception("Publish failed for %s", source_file)
            return {
                "status": "failed",
                "error": str(e),
            }

    def publish_for_title(
        self,
        title_name: str,
        source_file: str,
        *,
        show_name: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        episode_end: int | None = None,
        library: str = "",
        tmdb_id: int | None = None,
        imdb_id: str | None = None,
        year: int | None = None,
        trigger_refresh: bool = True,
    ) -> dict[str, object]:

        if not library:
            if show_name:
                library = "TV Shows"
            else:
                library = "Movies"

        if show_name and season is not None and episode is not None:
            safe_show = _safe_filename(show_name)
            suffix = (
                f"S{season:02d}E{episode:02d}-E{episode_end:02d}"
                if episode_end and episode_end != episode
                else f"S{season:02d}E{episode:02d}"
            )
            target_filename = f"{safe_show} - {suffix}.mkv"
        else:
            target_filename = _safe_filename(title_name) + ".mkv"

        target_subdirectory = ""
        nfo_directory: Path | None = None
        nfo_content = ""
        show_nfo_path: Path | None = None
        if show_name:
            target_subdirectory = _safe_filename(show_name) or "unidentified"
            if season is not None:
                target_subdirectory = f"{target_subdirectory}/Season {season}"
            show_directory = self._media_root(library) / (_safe_filename(show_name) or "unidentified")
            show_nfo_path = show_directory / f"{_safe_filename(show_name) or 'unidentified'}.nfo"
            nfo_content = _episode_nfo(
                show_name,
                season,
                episode,
                title_name,
                tmdb_id,
                imdb_id,
            )
        elif tmdb_id or imdb_id:
            nfo_content = _movie_nfo(title_name, year, tmdb_id, imdb_id)

        result = self.publish_file(
            source_file,
            library_name=library,
            target_filename=target_filename,
            target_subdirectory=target_subdirectory,
            nfo_content=nfo_content,
            nfo_directory=nfo_directory,
            trigger_refresh=trigger_refresh,
        )
        if show_nfo_path and result.get("status") == "complete" and (tmdb_id or imdb_id):
            show_nfo_path.parent.mkdir(parents=True, exist_ok=True)
            show_nfo_path.write_text(_show_nfo(show_name or "", tmdb_id, imdb_id), encoding="utf-8")
        return result

    def _trigger_jellyfin_scan(self, library_name: str) -> bool:
        settings = self.settings
        try:
            resp = requests.post(
                f"{settings.jellyfin_url}/Library/Refresh",
                headers={
                    "X-Emby-Token": settings.jellyfin_api_key,
                    "Content-Type": "application/json",
                },
                timeout=30,
            )
            resp.raise_for_status()
            logger.info("Jellyfin scan triggered for %s (status: %d)", library_name, resp.status_code)
            return True

        except Exception:
            logger.warning("Failed to trigger Jellyfin scan for %s", library_name, exc_info=True)
            return False

    def refresh_library(self, library_name: str) -> bool:
        """Trigger one explicit library refresh after a publish batch."""
        if not self.is_configured():
            return False
        return self._trigger_jellyfin_scan(library_name)

    def get_library_path(self, library_name: str) -> Path:
        return self._media_root(library_name)

    def list_published(self, library_name: str = "") -> list[dict[str, object]]:
        settings = self.settings
        results = []

        if library_name:
            libraries = [library_name]
        else:
            if settings.jellyfin_movies_path or settings.jellyfin_shows_path:
                libraries = ["Movies", "TV Shows"]
            else:
                libraries = []
                media_root = self._media_root()
                if media_root.exists():
                    for d in media_root.iterdir():
                        if d.is_dir():
                            libraries.append(d.name)

        for lib in libraries:
            lib_path = self._media_root(lib)
            if not lib_path.exists():
                continue
            for f in lib_path.rglob("*"):
                if f.is_file() and f.suffix in (".mkv", ".mp4", ".avi"):
                    results.append({
                        "library": lib,
                        "filename": f.name,
                        "filepath": str(f),
                        "size_bytes": f.stat().st_size,
                    })

        return results


def _safe_filename(name: str) -> str:
    import re
    return re.sub(r"[^A-Za-z0-9_.\- ]+", "", name).strip()


def _unique_ids(tmdb_id: int | None, imdb_id: str | None) -> str:
    values: list[str] = []
    if tmdb_id:
        values.append(f'  <uniqueid type="tmdb">{tmdb_id}</uniqueid>')
    if imdb_id:
        values.append(f'  <uniqueid type="imdb">{escape(imdb_id)}</uniqueid>')
    return "\n".join(values)


def _movie_nfo(
    title: str,
    year: int | None,
    tmdb_id: int | None,
    imdb_id: str | None,
) -> str:
    year_xml = f"  <year>{year}</year>\n" if year else ""
    ids = _unique_ids(tmdb_id, imdb_id)
    return f"<movie>\n  <title>{escape(title)}</title>\n{year_xml}{ids}\n</movie>\n"


def _episode_nfo(
    show_name: str,
    season: int | None,
    episode: int | None,
    title: str = "",
    tmdb_id: int | None = None,
    imdb_id: str | None = None,
) -> str:
    season_xml = f"  <season>{season}</season>\n" if season is not None else ""
    episode_xml = f"  <episode>{episode}</episode>\n" if episode is not None else ""
    title_xml = f"  <title>{escape(title)}</title>\n" if title else ""
    ids = _unique_ids(tmdb_id, imdb_id)
    return (
        f"<episodedetails>\n  <showtitle>{escape(show_name)}</showtitle>\n"
        f"{title_xml}{season_xml}{episode_xml}{ids}\n</episodedetails>\n"
    )


def _show_nfo(show_name: str, tmdb_id: int | None, imdb_id: str | None) -> str:
    ids = _unique_ids(tmdb_id, imdb_id)
    return f"<tvshow>\n  <title>{escape(show_name)}</title>\n{ids}\n</tvshow>\n"

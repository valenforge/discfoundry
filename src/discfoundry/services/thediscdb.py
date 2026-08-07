from __future__ import annotations

from pathlib import Path
import logging
import re
from typing import Any

import requests

logger = logging.getLogger("discfoundry.thediscdb")


class TheDiscDbService:
    """Read-only integration with TheDiscDb's public GraphQL API."""

    BASE_URL = "https://thediscdb.com/graphql/"
    _QUERY = """
    query($tmdb: String!) {
      mediaItems(where: { externalids: { tmdb: { eq: $tmdb } } }) {
        edges {
          node {
            title
            type
            slug
            releases {
              title
              year
              regionCode
              locale
              discs {
                id
                index
                name
                format
                slug
                titles {
                  index
                  sourceFile
                  duration
                  item { title season episode type }
                  size
                }
              }
            }
          }
        }
      }
    }
    """

    def __init__(self) -> None:
        self._cache: dict[int, list[dict[str, Any]]] = {}

    def _lookup(self, tmdb_id: int) -> list[dict[str, Any]]:
        if tmdb_id in self._cache:
            return self._cache[tmdb_id]
        try:
            response = requests.post(
                self.BASE_URL,
                json={"query": self._QUERY, "variables": {"tmdb": str(tmdb_id)}},
                timeout=15,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("errors"):
                raise RuntimeError(str(payload["errors"]))
            nodes = payload.get("data", {}).get("mediaItems", {}).get("edges", [])
            result = [edge["node"] for edge in nodes if isinstance(edge.get("node"), dict)]
            self._cache[tmdb_id] = result
            return result
        except Exception:
            logger.info("TheDiscDb lookup failed for TMDB ID %s", tmdb_id, exc_info=True)
            return []

    def match_main_title(self, tmdb_id: int, titles: list[Any]) -> dict[str, Any] | None:
        """Match a scanned MakeMKV title to a contributed main-feature playlist."""
        candidates: list[tuple[float, dict[str, Any], Any]] = []
        for media_item in self._lookup(tmdb_id):
            for release in media_item.get("releases", []):
                for disc in release.get("discs", []):
                    for disc_title in disc.get("titles", []):
                        source_file = disc_title.get("sourceFile")
                        if not source_file:
                            continue
                        for title in titles:
                            if _playlist_name(title.playlist) != _playlist_name(source_file):
                                continue
                            score = 0.75
                            remote_duration = _duration_seconds(disc_title.get("duration"))
                            if remote_duration and title.duration_seconds:
                                delta = abs(remote_duration - title.duration_seconds)
                                if delta <= 5:
                                    score += 0.20
                                elif delta <= 60:
                                    score += 0.10
                            remote_size = _integer(disc_title.get("size"))
                            if remote_size and title.size_bytes:
                                if abs(remote_size - title.size_bytes) / max(remote_size, title.size_bytes) <= 0.05:
                                    score += 0.05
                            if score < 0.85:
                                continue
                            candidates.append((score, {
                                "source": "thediscdb",
                                "score": round(score, 3),
                                "media_title": media_item.get("title"),
                                "release_title": release.get("title"),
                                "release_year": release.get("year"),
                                "region_code": release.get("regionCode"),
                                "locale": release.get("locale"),
                                "disc_id": disc.get("id"),
                                "disc_index": disc.get("index"),
                                "disc_name": disc.get("name"),
                                "disc_format": disc.get("format"),
                                "source_file": source_file,
                                "title": disc_title.get("item"),
                            }, title))
        if not candidates:
            return None
        _, evidence, title = max(candidates, key=lambda item: item[0])
        evidence["title_id"] = title.id
        return evidence

    def match_episode_titles(self, tmdb_id: int, titles: list[Any]) -> dict[int, dict[str, Any]] | None:
        """Match every scanned episode title to a contributed playlist assignment."""
        matches: dict[int, dict[str, Any]] = {}
        used_episodes: set[tuple[int, int]] = set()
        for title in titles:
            candidates: list[tuple[float, dict[str, Any]]] = []
            for media_item in self._lookup(tmdb_id):
                for release in media_item.get("releases", []):
                    for disc in release.get("discs", []):
                        for disc_title in disc.get("titles", []):
                            item = disc_title.get("item") or {}
                            season = _integer(item.get("season"))
                            episode = _integer(item.get("episode"))
                            source_file = disc_title.get("sourceFile")
                            if (
                                season is None
                                or episode is None
                                or not source_file
                                or _playlist_name(title.playlist) != _playlist_name(source_file)
                            ):
                                continue
                            score = _match_score(title, disc_title)
                            if score < 0.85 or (season, episode) in used_episodes:
                                continue
                            candidates.append((score, {
                                "source": "thediscdb",
                                "score": round(score, 3),
                                "media_title": media_item.get("title"),
                                "release_title": release.get("title"),
                                "release_year": release.get("year"),
                                "region_code": release.get("regionCode"),
                                "locale": release.get("locale"),
                                "disc_id": disc.get("id"),
                                "disc_index": disc.get("index"),
                                "disc_name": disc.get("name"),
                                "disc_format": disc.get("format"),
                                "source_file": source_file,
                                "season": season,
                                "episode": episode,
                                "title": item,
                            }))
            if not candidates:
                return None
            _, evidence = max(candidates, key=lambda candidate: candidate[0])
            matches[title.id] = evidence
            used_episodes.add((evidence["season"], evidence["episode"]))
        return matches


def _playlist_name(value: object) -> str:
    return Path(str(value or "")).stem.casefold()


def _integer(value: object) -> int | None:
    try:
        return int(str(value).replace(",", "")) if value else None
    except ValueError:
        return None


def _duration_seconds(value: object) -> int | None:
    if not value:
        return None
    match = re.fullmatch(r"(\d+):(\d{2}):(\d{2})", str(value))
    if not match:
        return None
    hours, minutes, seconds = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _match_score(title: Any, disc_title: dict[str, Any]) -> float:
    score = 0.75
    remote_duration = _duration_seconds(disc_title.get("duration"))
    if remote_duration and title.duration_seconds:
        delta = abs(remote_duration - title.duration_seconds)
        if delta <= 5:
            score += 0.20
        elif delta <= 60:
            score += 0.10
    remote_size = _integer(disc_title.get("size"))
    if remote_size and title.size_bytes:
        if abs(remote_size - title.size_bytes) / max(remote_size, title.size_bytes) <= 0.05:
            score += 0.05
    return score

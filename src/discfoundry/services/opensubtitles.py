from __future__ import annotations

from difflib import SequenceMatcher
import io
import logging
import re
import time
import zipfile

import requests

logger = logging.getLogger("discfoundry.opensubtitles")


class OpenSubtitlesService:
    BASE_URL = "https://api.opensubtitles.com/api/v1"
    USER_AGENT = "DiscFoundry v0.1"
    MIN_REQUEST_INTERVAL = 0.25

    def __init__(self, api_token: str = "") -> None:
        self.api_token = api_token.strip()
        self._episode_cache: dict[tuple[str, int, int, str], str | None] = {}
        self._last_request_at = 0.0

    def is_configured(self) -> bool:
        return bool(self.api_token)

    def test_connection(self) -> dict[str, object]:
        if not self.is_configured():
            return {"ok": True, "skipped": True, "message": "Not configured"}
        try:
            response = requests.get(
                f"{self.BASE_URL}/infos/formats",
                headers={"Api-Key": self.api_token, "User-Agent": self.USER_AGENT},
                timeout=15,
            )
            response.raise_for_status()
            return {"ok": True}
        except requests.RequestException as exc:
            logger.info("OpenSubtitles connection test failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    def fetch_episode_text(
        self,
        show_name: str,
        season: int,
        episode: int,
        *,
        language: str = "en",
    ) -> str | None:
        if not self.is_configured() or not show_name.strip():
            return None
        cache_key = (show_name.strip().casefold(), season, episode, language.casefold())
        if cache_key in self._episode_cache:
            return self._episode_cache[cache_key]
        headers = {"Api-Key": self.api_token, "User-Agent": self.USER_AGENT}
        try:
            self._wait_for_request_slot()
            response = requests.get(
                f"{self.BASE_URL}/subtitles",
                headers=headers,
                params={
                    "query": show_name,
                    "season_number": season,
                    "episode_number": episode,
                    "languages": language,
                    "order_by": "download_count",
                    "order_direction": "desc",
                    "type": "episode",
                },
                timeout=20,
            )
            response.raise_for_status()
            results = response.json().get("data", [])
            if not results:
                return None
            file_id = self._file_id(results[0])
            if file_id is None:
                self._episode_cache[cache_key] = None
                return None
            self._wait_for_request_slot()
            download = requests.post(
                f"{self.BASE_URL}/download",
                headers=headers,
                json={"file_id": file_id},
                timeout=20,
            )
            download.raise_for_status()
            link = download.json().get("link")
            if not link:
                self._episode_cache[cache_key] = None
                return None
            self._wait_for_request_slot()
            subtitle = requests.get(link, timeout=30)
            subtitle.raise_for_status()
            text = self._decode_subtitle(subtitle.content)
            self._episode_cache[cache_key] = text
            return text
        except (requests.RequestException, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
            logger.info("OpenSubtitles lookup failed for %s S%02dE%02d: %s", show_name, season, episode, exc)
            self._episode_cache[cache_key] = None
            return None

    def _wait_for_request_slot(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.MIN_REQUEST_INTERVAL:
            time.sleep(self.MIN_REQUEST_INTERVAL - elapsed)
        self._last_request_at = time.monotonic()

    def score_episode(self, samples: str, subtitle_text: str) -> float:
        sample_lines = self._lines(samples)
        candidate_lines = self._lines(subtitle_text)
        if not sample_lines or not candidate_lines:
            return 0.0
        best = 0.0
        for sample in sample_lines:
            if len(sample.split()) < 4:
                continue
            for candidate in candidate_lines:
                if sample in candidate or candidate in sample:
                    best = max(best, 1.0)
                else:
                    best = max(best, SequenceMatcher(None, sample, candidate).ratio())
        return best

    @staticmethod
    def _file_id(item: object) -> int | None:
        if not isinstance(item, dict):
            return None
        files = item.get("attributes", {}).get("files", [])
        if not isinstance(files, list) or not files:
            return None
        file_id = files[0].get("file_id") if isinstance(files[0], dict) else None
        return int(file_id) if file_id is not None else None

    @classmethod
    def _decode_subtitle(cls, content: bytes) -> str:
        if zipfile.is_zipfile(io.BytesIO(content)):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = [name for name in archive.namelist() if name.lower().endswith((".srt", ".vtt", ".ass", ".ssa"))]
                if not names:
                    return ""
                content = archive.read(names[0])
        return content.decode("utf-8-sig", errors="replace")

    @staticmethod
    def _lines(text: str) -> list[str]:
        lines: list[str] = []
        for line in text.splitlines():
            line = re.sub(r"<[^>]+>|\{[^}]+\}", " ", line)
            line = re.sub(r"^\s*(?:\d{1,2}:)?\d{2}:\d{2}[,.]\d{3}\s*-->.*$", "", line)
            line = re.sub(r"^\s*\d+\s*$", "", line)
            line = re.sub(r"\s+", " ", line).strip().casefold()
            if line and len(line.split()) >= 3:
                lines.append(line)
        return lines

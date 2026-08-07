from __future__ import annotations

import logging
from typing import Any

import requests

from discfoundry.config import get_settings

logger = logging.getLogger("discfoundry.omdb")


class OMDbService:
    BASE_URL = "https://www.omdbapi.com/"

    def __init__(self) -> None:
        self.settings = get_settings()

    def is_configured(self) -> bool:
        return bool(self.settings.omdb_api_key.strip())

    def search(
        self,
        query: str,
        *,
        year: int | None = None,
        media_type: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        if not self.is_configured() or not query.strip():
            return []
        params: dict[str, str | int] = {
            "apikey": self.settings.omdb_api_key.strip(),
            "s": query.strip(),
            "r": "json",
        }
        if year:
            params["y"] = year
        if media_type in {"movie", "series", "episode"}:
            params["type"] = media_type
        try:
            response = requests.get(self.BASE_URL, params=params, timeout=15)
            response.raise_for_status()
            payload = response.json()
            if payload.get("Response") != "True":
                return []
            results = payload.get("Search", [])
            return [item for item in results if isinstance(item, dict)][:limit]
        except Exception:
            logger.exception("OMDb search failed for %s", query)
            return []

    def get_title(self, title: str, *, year: int | None = None) -> dict[str, Any] | None:
        if not self.is_configured() or not title.strip():
            return None
        params: dict[str, str | int] = {
            "apikey": self.settings.omdb_api_key.strip(),
            "t": title.strip(),
            "r": "json",
        }
        if year:
            params["y"] = year
        try:
            response = requests.get(self.BASE_URL, params=params, timeout=15)
            response.raise_for_status()
            payload = response.json()
            return payload if payload.get("Response") == "True" else None
        except Exception:
            logger.exception("OMDb title lookup failed for %s", title)
            return None

    def test_connection(self, api_key: str = "") -> dict[str, object]:
        api_key = api_key.strip() or self.settings.omdb_api_key.strip()
        if not api_key:
            return {"ok": False, "error": "OMDb API key is required"}
        try:
            response = requests.get(
                self.BASE_URL,
                params={"apikey": api_key, "t": "The Matrix", "y": 1999, "r": "json"},
                timeout=15,
            )
            response.raise_for_status()
            result = response.json()
        except Exception as exc:
            logger.info("OMDb connection test failed: %s", exc)
            return {"ok": False, "error": str(exc)}
        if result.get("Response") != "True":
            return {"ok": False, "error": str(result.get("Error") or "OMDb rejected the API key")}
        return {
            "ok": True,
            "title": result.get("Title") or "The Matrix",
            "version": result.get("Year") or "1999",
        }


def parse_year(value: object) -> int | None:
    if not value:
        return None
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return None

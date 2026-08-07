from __future__ import annotations

from difflib import SequenceMatcher
import logging
import threading
import time
from typing import Any

import requests

from discfoundry.config import get_settings

logger = logging.getLogger("discfoundry.tvdb")


class TVDBService:
    BASE_URL = "https://api4.thetvdb.com/v4"

    def __init__(self) -> None:
        self.settings = get_settings()
        self._token = ""
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()

    def is_configured(self) -> bool:
        return bool(self.settings.tvdb_api_key.strip())

    def test_connection(self, api_key: str = "", pin: str = "") -> dict[str, object]:
        api_key = api_key.strip() or self.settings.tvdb_api_key.strip()
        pin = pin.strip() or self.settings.tvdb_pin.strip()
        if not api_key:
            return {"ok": False, "error": "TVDB API key is required"}
        try:
            response = requests.post(
                f"{self.BASE_URL}/login",
                json={"apikey": api_key, **({"pin": pin} if pin else {})},
                timeout=15,
            )
            response.raise_for_status()
            token = response.json().get("data", {}).get("token")
            if not token:
                return {"ok": False, "error": "TVDB authentication returned no token"}
            return {"ok": True, "service": "TVDB"}
        except Exception as exc:
            logger.info("TVDB connection test failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    def _get_token(self) -> str | None:
        if not self.is_configured():
            return None
        with self._token_lock:
            if self._token and time.time() < self._token_expires_at:
                return self._token
            response = None
            try:
                response = requests.post(
                    f"{self.BASE_URL}/login",
                    json={
                        "apikey": self.settings.tvdb_api_key.strip(),
                        **({"pin": self.settings.tvdb_pin.strip()} if self.settings.tvdb_pin.strip() else {}),
                    },
                    timeout=15,
                )
                response.raise_for_status()
                token = response.json().get("data", {}).get("token")
                if not token:
                    logger.error("TVDB authentication returned no bearer token")
                    return None
                self._token = str(token)
                self._token_expires_at = time.time() + 29 * 24 * 60 * 60
                return self._token
            except requests.HTTPError as exc:
                detail = response.text[:500].replace("\n", " ") if response is not None else str(exc)
                logger.error(
                    "TVDB authentication failed (HTTP %s): %s",
                    response.status_code if response is not None else "unknown",
                    detail or str(exc),
                )
                self._token = ""
                self._token_expires_at = 0.0
                return None
            except Exception:
                logger.exception("TVDB authentication failed")
                self._token = ""
                self._token_expires_at = 0.0
                return None

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        token = self._get_token()
        if not token:
            return {}
        headers = dict(kwargs.pop("headers", {}))
        headers["Authorization"] = f"Bearer {token}"
        response = requests.request(
            method,
            f"{self.BASE_URL}{path}",
            headers=headers,
            timeout=15,
            **kwargs,
        )
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def search_series(self, query: str) -> list[dict[str, Any]]:
        if not query.strip():
            return []
        try:
            payload = self._request("GET", "/search", params={"query": query, "type": "series"})
            return [item for item in payload.get("data", []) if isinstance(item, dict)]
        except Exception:
            logger.exception("TVDB series search failed for %s", query)
            return []

    def identify_show(self, title: str, year: int | None = None) -> dict[str, Any] | None:
        candidates = self.search_series(title)
        if not candidates:
            return None
        ranked: list[tuple[float, dict[str, Any]]] = []
        for candidate in candidates:
            name = str(candidate.get("name") or candidate.get("seriesName") or "")
            if not name:
                continue
            score = SequenceMatcher(None, _normalize(name), _normalize(title)).ratio()
            candidate_year = _parse_year(candidate.get("year") or candidate.get("firstAired"))
            if year and candidate_year == year:
                score += 0.15
            ranked.append((min(score, 0.99), candidate))
        if not ranked:
            return None
        score, candidate = max(ranked, key=lambda item: item[0])
        return {
            "tvdb_id": candidate.get("tvdb_id") or candidate.get("id"),
            "title": candidate.get("name") or candidate.get("seriesName") or title,
            "year": _parse_year(candidate.get("year") or candidate.get("firstAired")),
            "confidence": score,
        }

    def get_series_episodes(self, tvdb_id: int) -> list[dict[str, Any]]:
        episodes: list[dict[str, Any]] = []
        page = 0
        try:
            while True:
                page += 1
                payload = self._request(
                    "GET",
                    f"/series/{tvdb_id}/episodes/default",
                    params={"page": page},
                )
                batch = [item for item in payload.get("data", []) if isinstance(item, dict)]
                episodes.extend(batch)
                links = payload.get("links") or {}
                if not batch or not links.get("next"):
                    break
        except Exception:
            logger.exception("TVDB episode lookup failed for %d", tvdb_id)
        return episodes


def _normalize(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _parse_year(value: object) -> int | None:
    if not value:
        return None
    try:
        return int(str(value)[:4])
    except (ValueError, TypeError):
        return None

from __future__ import annotations

from difflib import SequenceMatcher
import logging
import re
from typing import Any

import requests

from discfoundry.config import get_settings
from discfoundry.models import MetadataMatch
from discfoundry.services.evidence import confidence_from_rank, score_evidence
from discfoundry.services.omdb import OMDbService, parse_year

logger = logging.getLogger("discfoundry.metadata")


class MetadataService:
    BASE_URL = "https://api.themoviedb.org/3"

    def __init__(self) -> None:
        self.settings = get_settings()
        self.omdb = OMDbService()
        self._runtime_cache: dict[tuple[str, int], int | None] = {}

    @property
    def _api_key(self) -> str:
        return self.settings.tmdb_api_key

    @property
    def _headers(self) -> dict[str, str]:
        # TMDB v3 keys are sent as api_key; v4 read access tokens use Bearer.
        if self._api_key.startswith("eyJ"):
            return {"Authorization": f"Bearer {self._api_key}"}
        return {}

    @property
    def _auth_params(self) -> dict[str, str]:
        if self._api_key.startswith("eyJ"):
            return {}
        return {"api_key": self._api_key}

    def is_configured(self) -> bool:
        return bool(self._api_key)

    def test_connection(self, api_key: str = "") -> dict[str, object]:
        key = api_key.strip() or self._api_key
        if not key:
            return {"ok": False, "error": "TMDB API key is required"}
        headers = {"Authorization": f"Bearer {key}"} if key.startswith("eyJ") else {}
        params = {} if key.startswith("eyJ") else {"api_key": key}
        try:
            response = requests.get(
                f"{self.BASE_URL}/configuration",
                headers=headers,
                params=params,
                timeout=15,
            )
            response.raise_for_status()
            return {"ok": True, "service": "TMDB"}
        except Exception as exc:
            logger.info("TMDB connection test failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    def search_show(self, name: str) -> MetadataMatch | None:
        if not self.is_configured():
            return self._search_via_omdb(name, "series")

        try:
            resp = requests.get(
                f"{self.BASE_URL}/search/tv",
                headers=self._headers,
                params={"query": name, "language": "en-US", **self._auth_params},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()

            results = data.get("results", [])
            if not results:
                return self._search_via_omdb(name, "series")

            best = _best_tmdb_result(results, name, title_key="name", date_key="first_air_date")
            return MetadataMatch(
                show_name=best.get("name", name),
                year=_parse_year(best.get("first_air_date")),
                tmdb_id=best.get("id"),
                confidence=0.8,
            )

        except Exception:
            logger.exception("TMDB search failed for show: %s", name)
            return self._search_via_omdb(name, "series")

    def search_movie(self, title: str) -> MetadataMatch | None:
        if not self.is_configured():
            return self._search_via_omdb(title, "movie")

        try:
            resp = requests.get(
                f"{self.BASE_URL}/search/movie",
                headers=self._headers,
                params={"query": title, "language": "en-US", **self._auth_params},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()

            results = data.get("results", [])
            if not results:
                return self._search_via_omdb(title, "movie")

            best = _best_tmdb_result(results, title, title_key="title", date_key="release_date")
            return MetadataMatch(
                movie_title=best.get("title", title),
                year=_parse_year(best.get("release_date")),
                tmdb_id=best.get("id"),
                confidence=0.8,
            )

        except Exception:
            logger.exception("TMDB search failed for movie: %s", title)
            return self._search_via_omdb(title, "movie")

    def _search_via_omdb(self, query: str, media_type: str) -> MetadataMatch | None:
        """Use OMDb for title evidence, resolving through TMDB when available."""
        if not self.omdb.is_configured():
            return None
        omdb_results = self.omdb.search(query, media_type=media_type, limit=1)
        if not omdb_results:
            return None
        candidate = omdb_results[0]
        title = str(candidate.get("Title") or query)
        year = parse_year(candidate.get("Year"))
        imdb_id = str(candidate.get("imdbID")) if candidate.get("imdbID") else None
        if not self.is_configured():
            if media_type == "series":
                return MetadataMatch(
                    show_name=title,
                    year=year,
                    imdb_id=imdb_id,
                    confidence=0.65,
                    evidence=[title],
                    evidence_details={"source": "omdb_search", "imdb_id": imdb_id},
                )
            return MetadataMatch(
                movie_title=title,
                year=year,
                imdb_id=imdb_id,
                confidence=0.65,
                evidence=[title],
                evidence_details={"source": "omdb_search", "imdb_id": imdb_id},
            )
        endpoint = "search/tv" if media_type == "series" else "search/movie"
        title_key = "name" if media_type == "series" else "title"
        date_key = "first_air_date" if media_type == "series" else "release_date"
        try:
            response = requests.get(
                f"{self.BASE_URL}/{endpoint}",
                headers=self._headers,
                params={"query": title, "language": "en-US", **self._auth_params},
                timeout=15,
            )
            response.raise_for_status()
            results = response.json().get("results", [])
            if not results:
                return None
            best = _best_tmdb_result(results, title, title_key=title_key, date_key=date_key, year=year)
            details: dict[str, object] = {
                "source": "omdb_tmdb_fallback",
                "imdb_id": candidate.get("imdbID"),
            }
            if media_type == "series":
                return MetadataMatch(
                    show_name=best.get(title_key, title),
                    year=parse_year(best.get(date_key)) or year,
                    tmdb_id=best.get("id"),
                    imdb_id=imdb_id,
                    confidence=0.72,
                    evidence=[title],
                    evidence_details=details,
                )
            return MetadataMatch(
                movie_title=best.get(title_key, title),
                year=parse_year(best.get(date_key)) or year,
                tmdb_id=best.get("id"),
                imdb_id=imdb_id,
                confidence=0.72,
                evidence=[title],
                evidence_details=details,
            )
        except Exception:
            logger.exception("OMDb/TMDB fallback failed for %s", query)
            return None

    def search_titles(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        """Return selectable TV and movie candidates for manual correction."""
        if not self.is_configured() or not query.strip():
            return []
        results: list[dict[str, Any]] = []
        for media_type, endpoint, title_key, date_key in (
            ("tv", "search/tv", "name", "first_air_date"),
            ("movie", "search/movie", "title", "release_date"),
        ):
            try:
                response = requests.get(
                    f"{self.BASE_URL}/{endpoint}",
                    headers=self._headers,
                    params={"query": query, "language": "en-US", **self._auth_params},
                    timeout=15,
                )
                response.raise_for_status()
                for item in response.json().get("results", [])[:limit]:
                    results.append({
                        "tmdb_id": item.get("id"),
                        "media_type": media_type,
                        "title": item.get(title_key, ""),
                        "year": _parse_year(item.get(date_key)),
                        "overview": item.get("overview", ""),
                        "poster_path": item.get("poster_path"),
                    })
            except Exception:
                logger.exception("TMDB title search failed for %s", media_type)
        return results

    def get_tv_seasons(self, tmdb_id: int) -> list[dict[str, Any]]:
        """Return selectable seasons for a TV show."""
        if not self.is_configured():
            return []
        try:
            response = requests.get(
                f"{self.BASE_URL}/tv/{tmdb_id}",
                headers=self._headers,
                params={"language": "en-US", **self._auth_params},
                timeout=15,
            )
            response.raise_for_status()
            return [
                {
                    "season_number": season.get("season_number"),
                    "name": season.get("name", ""),
                    "episode_count": season.get("episode_count", 0),
                }
                for season in response.json().get("seasons", [])
                if season.get("season_number") is not None
            ]
        except Exception:
            logger.exception("TMDB season lookup failed for %s", tmdb_id)
            return []

    def identify_disc_with_context(
        self,
        disc_title: str,
        *,
        volume_label: str = "",
        title_names: list[str] | None = None,
        title_durations: list[int] | None = None,
    ) -> MetadataMatch:
        """Rank TMDB candidates using disc and MakeMKV metadata evidence."""
        cleaned_disc_title = _clean_disc_title(disc_title)
        # The label often contains release metadata (for example
        # ``24_SEASON5_D1``), so search the title with those tokens removed.
        evidence = [
            cleaned_disc_title,
            disc_title,
            volume_label,
            *(title_names or []),
        ]
        normalized_evidence = [_normalize_title(value) for value in evidence if value]
        if not normalized_evidence:
            return self.identify_disc(disc_title)

        # Compact optical-disc labels can produce an unrelated fuzzy result.
        # Search each available title signal so an exact MakeMKV title is not
        # lost just because it was absent from the disc-label result page.
        candidates = self._rank_context_candidates(evidence, title_durations=title_durations)
        if not candidates:
            return self.identify_disc(disc_title)
        best = candidates[0]
        score = float(best["score"])
        runner_up = float(candidates[1]["score"]) if len(candidates) > 1 else None
        if score < 0.45:
            return self.identify_disc(disc_title)

        if best.get("media_type") == "tv":
            return MetadataMatch(
                show_name=str(best.get("title", disc_title)),
                year=best.get("year"),  # type: ignore[arg-type]
                tmdb_id=best.get("tmdb_id"),  # type: ignore[arg-type]
                imdb_id=str(best["imdb_id"]) if best.get("imdb_id") else None,
                confidence=confidence_from_rank(score, runner_up),
                evidence=[str(best["matched_evidence"])],
                evidence_details={
                    "matched_signal": str(best["matched_evidence"]),
                    "candidate_score": round(score, 4),
                    "runner_up_score": round(runner_up, 4) if runner_up is not None else None,
                    "signals": best.get("evidence_scores", {}),
                    **_omdb_details(best),
                    "candidate_count": len(candidates),
                    "source": "tmdb_context_search",
                },
                candidate_count=len(candidates),
            )
        return MetadataMatch(
            movie_title=str(best.get("title", disc_title)),
            year=best.get("year"),  # type: ignore[arg-type]
            tmdb_id=best.get("tmdb_id"),  # type: ignore[arg-type]
            imdb_id=str(best["imdb_id"]) if best.get("imdb_id") else None,
            confidence=confidence_from_rank(score, runner_up),
            evidence=[str(best["matched_evidence"])],
            evidence_details={
                "matched_signal": str(best["matched_evidence"]),
                "candidate_score": round(score, 4),
                "runner_up_score": round(runner_up, 4) if runner_up is not None else None,
                "signals": best.get("evidence_scores", {}),
                **_omdb_details(best),
                "candidate_count": len(candidates),
                "source": "tmdb_context_search",
            },
            candidate_count=len(candidates),
        )

    def rank_disc_candidates(
        self,
        disc_title: str,
        *,
        volume_label: str = "",
        title_names: list[str] | None = None,
        title_durations: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Return TMDB candidates ranked with the evidence used for matching."""
        evidence = [
            _clean_disc_title(disc_title),
            disc_title,
            volume_label,
            *(title_names or []),
        ]
        return self._rank_context_candidates(evidence, title_durations=title_durations)

    def _rank_context_candidates(
        self,
        evidence: list[str],
        *,
        title_durations: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        normalized_evidence = [
            (value, _normalize_title(value))
            for value in evidence
            if value and _normalize_title(value) and not _is_generic_title(value)
        ]
        candidates_by_key: dict[tuple[object, object], dict[str, Any]] = {}
        for query in dict.fromkeys(value.strip() for value in evidence if value.strip()):
            for candidate in self.search_titles(query, limit=8):
                key = (candidate.get("media_type"), candidate.get("tmdb_id"))
                if key[1] is not None:
                    candidates_by_key[key] = candidate

        # OMDb is optional corroboration. TMDB remains the source of the
        # canonical ID, while an IMDb-backed title match can raise confidence.
        omdb_candidates = self._search_omdb_evidence(evidence)
        runtime_candidates = {
            (candidate.get("media_type"), candidate.get("tmdb_id"))
            for candidate in sorted(
                candidates_by_key.values(),
                key=lambda item: _title_similarity(
                    _normalize_title(str(item.get("title", ""))),
                    max(
                        (_normalize_title(value) for value, _ in normalized_evidence),
                        key=lambda value: _title_similarity(
                            _normalize_title(str(item.get("title", ""))), value
                        ),
                        default="",
                    ),
                ),
                reverse=True,
            )[:12]
        }
        ranked: list[dict[str, Any]] = []
        for candidate in candidates_by_key.values():
            candidate_title = _normalize_title(str(candidate.get("title", "")))
            if not candidate_title:
                continue
            evidence_scores = [
                (_title_similarity(candidate_title, normalized), original)
                for original, normalized in normalized_evidence
            ]
            title_score, matched_evidence = max(evidence_scores, key=lambda item: (
                item[0], bool(re.search(r"\s", item[1])), len(item[1]),
            ))
            # Multiple independent disc/title signals agreeing is stronger
            # than one excellent fuzzy match.  Keep this separate so the UI
            # can explain why a candidate won.
            agreeing_signals = sum(score >= 0.82 for score, _ in evidence_scores)
            exact = 1.0 if any(score == 1.0 for score, _ in evidence_scores) else 0.0
            agreement = min(1.0, agreeing_signals / 3.0)
            signals: dict[str, float] = {
                "title_similarity": title_score,
                "exact_title": exact,
            }
            if agreeing_signals > 1:
                signals["context_agreement"] = agreement
            if title_durations:
                episode_like = sum(900 <= duration <= 4200 for duration in title_durations)
                episode_ratio = episode_like / len(title_durations)
                signals["media_structure"] = (
                    episode_ratio if candidate.get("media_type") == "tv" else 1.0 - episode_ratio
                )
                candidate_key = (candidate.get("media_type"), candidate.get("tmdb_id"))
                expected_runtime = candidate.get("runtime_seconds")
                if expected_runtime is None and candidate_key in runtime_candidates:
                    expected_runtime = self._get_tmdb_runtime(
                        int(candidate["tmdb_id"]),
                        str(candidate.get("media_type")),
                    )
                source_runtime = _source_runtime_seconds(
                    title_durations,
                    str(candidate.get("media_type")),
                )
                if expected_runtime and source_runtime:
                    signals["runtime_match"] = _runtime_similarity(
                        source_runtime,
                        float(expected_runtime),
                    )
                    candidate["runtime_seconds"] = int(expected_runtime)
            omdb_match = self._best_omdb_match(candidate, omdb_candidates)
            if omdb_match:
                signals["provider_agreement"] = omdb_match["score"]
            scored = score_evidence(
                signals,
                weights={
                    "title_similarity": 0.35,
                    "exact_title": 0.20,
                    "provider_agreement": 0.15,
                    "context_agreement": 0.15,
                    "media_structure": 0.10,
                    "runtime_match": 0.15,
                },
                normalize_missing=False,
            )
            ranked.append({
                **candidate,
                "score": scored.score,
                "matched_evidence": matched_evidence,
                "evidence_scores": scored.signals,
                **({
                    "omdb_title": omdb_match["title"],
                    "imdb_id": omdb_match["imdb_id"],
                    "omdb_score": round(float(omdb_match["score"]), 4),
                } if omdb_match else {}),
            })
        ranked.sort(key=lambda candidate: float(candidate["score"]), reverse=True)
        logger.info(
            "Metadata candidates for %s: %s",
            [value for value in evidence if value],
            [
                {
                    "title": candidate.get("title"),
                    "type": candidate.get("media_type"),
                    "tmdb_id": candidate.get("tmdb_id"),
                    "score": round(float(candidate["score"]), 4),
                    "matched": candidate.get("matched_evidence"),
                    "signals": candidate.get("evidence_scores", {}),
                    "omdb_title": candidate.get("omdb_title"),
                    "omdb_score": candidate.get("omdb_score"),
                }
                for candidate in ranked[:8]
            ],
        )
        return ranked

    def _search_omdb_evidence(self, evidence: list[str]) -> list[dict[str, Any]]:
        """Search OMDb once per disc/title signal for independent evidence."""
        if not self.omdb.is_configured():
            return []
        results: list[dict[str, Any]] = []
        for query in dict.fromkeys(value.strip() for value in evidence if value.strip()):
            results.extend(self.omdb.search(query, limit=10))
        return results

    def _get_tmdb_runtime(self, tmdb_id: int, media_type: str) -> int | None:
        """Fetch and cache the canonical movie or typical TV episode runtime."""
        key = (media_type, tmdb_id)
        if key in self._runtime_cache:
            return self._runtime_cache[key]
        if not self.is_configured() or media_type not in {"tv", "movie"}:
            return None
        try:
            response = requests.get(
                f"{self.BASE_URL}/{media_type}/{tmdb_id}",
                headers=self._headers,
                params={"language": "en-US", **self._auth_params},
                timeout=15,
            )
            response.raise_for_status()
            data = response.json()
            if media_type == "movie":
                runtime = data.get("runtime")
            else:
                runtimes = [
                    int(value)
                    for value in data.get("episode_run_time", [])
                    if isinstance(value, (int, float)) and value > 0
                ]
                runtime = sum(runtimes) / len(runtimes) if runtimes else None
            value = int(runtime * 60) if runtime else None
        except Exception:
            logger.info("TMDB runtime lookup failed for %s/%d", media_type, tmdb_id)
            value = None
        self._runtime_cache[key] = value
        return value

    def _best_omdb_match(
        self,
        candidate: dict[str, Any],
        omdb_candidates: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        candidate_title = _normalize_title(str(candidate.get("title", "")))
        if not candidate_title:
            return None
        candidate_type = "series" if candidate.get("media_type") == "tv" else "movie"
        matches: list[dict[str, Any]] = []
        for item in omdb_candidates:
            if item.get("Type") not in {None, candidate_type}:
                continue
            title = str(item.get("Title") or "")
            score = _title_similarity(candidate_title, _normalize_title(title))
            if score >= 0.82 and item.get("imdbID"):
                matches.append({
                    "title": title,
                    "imdb_id": str(item["imdbID"]),
                    "score": score,
                })
        return max(matches, key=lambda item: float(item["score"])) if matches else None

    def identify_disc(self, disc_title: str) -> MetadataMatch:
        clean_title = _clean_disc_title(disc_title)
        search_titles = [disc_title]
        if clean_title.casefold() != disc_title.casefold():
            search_titles.insert(0, clean_title)
        show_matches = [self.search_show(title) for title in search_titles]
        movie_matches = [self.search_movie(title) for title in search_titles]
        show_match = next((match for match in show_matches if match), None)
        movie_match = next((match for match in movie_matches if match), None)
        candidates = [match for match in (show_match, movie_match) if match and match.tmdb_id]
        if candidates:
            normalized_query = _normalize_title(clean_title)
            candidates.sort(
                key=lambda match: _title_similarity(
                    normalized_query,
                    _normalize_title(match.show_name or match.movie_title or ""),
                ),
                reverse=True,
            )
            best = candidates[0]
            similarity = _title_similarity(
                normalized_query,
                _normalize_title(best.show_name or best.movie_title or ""),
            )
            best.confidence = (
                0.95
                if similarity == 1.0
                else min(0.80, max(0.30, similarity * 0.80))
            )
            best.evidence_details = {
                "matched_signal": clean_title,
                "candidate_score": round(similarity, 4),
                "candidate_count": len(candidates),
                "source": "tmdb_exact_search",
            }
            return best

        if clean_title != disc_title:
            show_match = self.search_show(clean_title)
            if show_match:
                show_match.confidence = 0.7
                show_match.evidence_details = {
                    "matched_signal": clean_title,
                    "candidate_score": 0.4,
                    "candidate_count": 1,
                    "source": "tmdb_cleaned_search",
                }
                return show_match

            movie_match = self.search_movie(clean_title)
            if movie_match:
                movie_match.confidence = 0.65
                movie_match.evidence_details = {
                    "matched_signal": clean_title,
                    "candidate_score": 0.3,
                    "candidate_count": 1,
                    "source": "tmdb_cleaned_search",
                }
                return movie_match

        return MetadataMatch(show_name=disc_title, confidence=0.0)

    def get_show_season_info(self, tmdb_id: int, season: int) -> dict[str, object]:
        if not self.is_configured():
            return {}

        try:
            resp = requests.get(
                f"{self.BASE_URL}/tv/{tmdb_id}/season/{season}",
                headers=self._headers,
                params={"language": "en-US", **self._auth_params},
                timeout=15,
            )
            resp.raise_for_status()
            return resp.json()
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                logger.debug("TMDB season %d does not exist for show %d", season, tmdb_id)
                return {}
            logger.exception("TMDB season info failed")
            return {}
        except Exception:
            logger.exception("TMDB season info failed")
            return {}

    def get_show_season_count(self, tmdb_id: int) -> int | None:
        """Return TMDB's season count so long-running shows are not truncated."""
        if not self.is_configured():
            return None
        try:
            resp = requests.get(
                f"{self.BASE_URL}/tv/{tmdb_id}",
                headers=self._headers,
                params={"language": "en-US", **self._auth_params},
                timeout=15,
            )
            resp.raise_for_status()
            count = resp.json().get("number_of_seasons")
            return int(count) if count is not None else None
        except Exception:
            logger.exception("TMDB show details failed for %d", tmdb_id)
            return None

    def get_poster_url(self, title: str) -> str | None:
        match = self.identify_disc(title)
        return self.get_poster_url_for_match(match)

    def get_poster_url_for_match(self, match: MetadataMatch) -> str | None:
        if not match.tmdb_id:
            return None
        endpoint = "tv" if match.show_name else "movie"
        try:
            resp = requests.get(
                f"{self.BASE_URL}/{endpoint}/{match.tmdb_id}",
                headers=self._headers,
                params={"language": "en-US", **self._auth_params},
                timeout=15,
            )
            resp.raise_for_status()
            poster_path = resp.json().get("poster_path")
            return f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None
        except Exception:
            logger.exception(
                "TMDB poster lookup failed for match: %s",
                match.show_name or match.movie_title or match.tmdb_id,
            )
            return None

    def identify_title(
        self,
        show_name: str,
        tmdb_id: int | None = None,
        season: int | None = None,
        episode: int | None = None,
    ) -> MetadataMatch:
        return MetadataMatch(
            show_name=show_name,
            season=season,
            episode=episode,
            tmdb_id=tmdb_id,
            confidence=0.5 if season and episode else 0.3,
        )


def _parse_year(date_str: str | None) -> int | None:
    if not date_str:
        return None
    try:
        return int(date_str[:4])
    except (ValueError, IndexError):
        return None


def _clean_disc_title(title: str) -> str:
    cleaned = re.sub(r"[_]+", " ", title).strip()
    # Remove suffixes repeatedly because labels commonly end in e.g.
    # ``..._S6_D1_BD`` rather than using a consistent ordering.
    suffix_patterns = [
        r"\s*(?:DVD|BD|BLU[- ]?RAY|UHD|4K|1080P|720P|HEVC|AVC)\s*$",
        r"\s*(?:D(?:ISC)?\s*\d+)\s*$",
        r"\s*[-–]?\s*(?:S(?:EASON)?\s*\d{1,2})\s*$",
        r"\s*[-–]\s*DISC\s*\d+\s*$",
    ]
    changed = True
    while changed:
        changed = False
        for pattern in suffix_patterns:
            updated = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)
            if updated != cleaned:
                cleaned = updated.strip()
                changed = True
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.casefold())


def _is_generic_title(value: str) -> bool:
    return bool(re.fullmatch(r"(?:title|track|chapter)\s*\d+", value.strip(), re.IGNORECASE))


def _best_tmdb_result(
    results: list[dict[str, Any]],
    query: str,
    *,
    title_key: str,
    date_key: str,
    year: int | None = None,
) -> dict[str, Any]:
    """Rank the provider page instead of trusting its popularity ordering."""
    query_title = _normalize_title(query)
    requested_year = year or _query_year(query)

    def ranking(item: dict[str, Any]) -> tuple[float, int, int, float]:
        title_score = _title_similarity(
            query_title,
            _normalize_title(str(item.get(title_key) or "")),
        )
        item_year = _parse_year(item.get(date_key))
        year_score = 1 if requested_year and item_year == requested_year else 0
        year_distance = abs(item_year - requested_year) if item_year and requested_year else 9999
        popularity = float(item.get("popularity") or 0.0)
        return title_score, year_score, -year_distance, popularity

    return max(results, key=ranking)


def _query_year(value: str) -> int | None:
    match = re.search(r"(?:19|20)\d{2}", value)
    return int(match.group(0)) if match else None


def _title_similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _source_runtime_seconds(durations: list[int] | None, media_type: str) -> float | None:
    if not durations:
        return None
    episode_durations = [duration for duration in durations if 900 <= duration <= 4200]
    values = episode_durations if media_type == "tv" else durations
    if media_type == "movie":
        return float(max(values))
    return sum(values) / len(values)


def _runtime_similarity(source_seconds: float, expected_seconds: float) -> float:
    tolerance = max(60.0, expected_seconds * 0.30)
    return max(0.0, min(1.0, 1.0 - abs(source_seconds - expected_seconds) / tolerance))


def _omdb_details(candidate: dict[str, Any]) -> dict[str, object]:
    if not candidate.get("imdb_id"):
        return {}
    return {
        "omdb_title": candidate.get("omdb_title"),
        "imdb_id": candidate.get("imdb_id"),
        "omdb_score": candidate.get("omdb_score"),
    }

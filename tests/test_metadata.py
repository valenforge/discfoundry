from __future__ import annotations

from unittest.mock import Mock, patch
from typing import cast

from discfoundry.models import MetadataMatch
from discfoundry.services.metadata import MetadataService, _clean_disc_title


def test_v3_tmdb_key_is_sent_as_query_parameter() -> None:
    response = Mock()
    response.json.return_value = {
        "results": [{"id": 123, "name": "The Office", "first_air_date": "2005-03-24"}]
    }
    response.raise_for_status.return_value = None
    service = MetadataService()

    with patch("discfoundry.services.metadata.requests.get", return_value=response) as get:
        service.settings.tmdb_api_key = "v3-key"
        match = service.search_show("Office")

    assert match is not None
    assert match.tmdb_id == 123
    assert get.call_args.kwargs["params"]["api_key"] == "v3-key"
    assert "Authorization" not in get.call_args.kwargs["headers"]


def test_v4_tmdb_token_uses_bearer_header() -> None:
    response = Mock()
    response.json.return_value = {"results": []}
    response.raise_for_status.return_value = None
    service = MetadataService()
    service.settings.tmdb_api_key = "eyJtoken"

    with patch("discfoundry.services.metadata.requests.get", return_value=response) as get:
        service.search_movie("Example")

    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer eyJtoken"
    assert "api_key" not in get.call_args.kwargs["params"]


def test_search_show_ranks_exact_title_above_popular_result() -> None:
    response = Mock()
    response.json.return_value = {
        "results": [
            {"id": 1, "name": "Office", "first_air_date": "2000-01-01", "popularity": 1000},
            {"id": 2, "name": "The Office", "first_air_date": "2005-03-24", "popularity": 1},
        ]
    }
    response.raise_for_status.return_value = None
    service = MetadataService()
    service.settings.tmdb_api_key = "v3-key"

    with patch("discfoundry.services.metadata.requests.get", return_value=response):
        match = service.search_show("The Office")

    assert match is not None
    assert match.tmdb_id == 2


def test_omdb_can_identify_without_tmdb() -> None:
    service = MetadataService()
    service.settings.tmdb_api_key = ""
    service.settings.omdb_api_key = "omdb-key"
    response = Mock()
    response.json.return_value = {
        "Response": "True",
        "Search": [{"Title": "The Matrix", "Year": "1999", "imdbID": "tt0133093"}],
    }
    response.raise_for_status.return_value = None

    with patch("discfoundry.services.metadata.requests.get", return_value=response):
        match = service.search_movie("Matrix")

    assert match is not None
    assert match.movie_title == "The Matrix"
    assert match.tmdb_id is None
    assert match.imdb_id == "tt0133093"


def test_movie_search_uses_omdb_then_resolves_through_tmdb() -> None:
    service = MetadataService()
    service.settings.tmdb_api_key = "tmdb-key"
    service.settings.omdb_api_key = "omdb-key"
    empty_tmdb = Mock()
    empty_tmdb.json.return_value = {"results": []}
    empty_tmdb.raise_for_status.return_value = None
    omdb = Mock()
    omdb.json.return_value = {
        "Response": "True",
        "Search": [{"Title": "The Matrix", "Year": "1999", "imdbID": "tt0133093"}],
    }
    omdb.raise_for_status.return_value = None
    resolved_tmdb = Mock()
    resolved_tmdb.json.return_value = {
        "results": [{"id": 603, "title": "The Matrix", "release_date": "1999-03-30"}],
    }
    resolved_tmdb.raise_for_status.return_value = None

    with patch(
        "discfoundry.services.metadata.requests.get",
        side_effect=[empty_tmdb, omdb, resolved_tmdb],
    ):
        match = service.search_movie("Matrix")

    assert match is not None
    assert match.tmdb_id == 603
    assert match.movie_title == "The Matrix"
    assert match.evidence_details["source"] == "omdb_tmdb_fallback"


def test_show_season_count_uses_tmdb_details() -> None:
    response = Mock()
    response.json.return_value = {"number_of_seasons": 14}
    response.raise_for_status.return_value = None
    service = MetadataService()
    service.settings.tmdb_api_key = "v3-key"

    with patch("discfoundry.services.metadata.requests.get", return_value=response) as get:
        season_count = service.get_show_season_count(123)

    assert season_count == 14
    assert get.call_args.args[0].endswith("/tv/123")


def test_identify_disc_prefers_exact_movie_over_fuzzy_tv(monkeypatch) -> None:
    service = MetadataService()
    monkeypatch.setattr(
        service,
        "search_show",
        lambda title: MetadataMatch(show_name="Tom Clancy's Jack Ryan", tmdb_id=73375),
    )
    monkeypatch.setattr(
        service,
        "search_movie",
        lambda title: MetadataMatch(movie_title="Jack Reacher: Never Go Back", tmdb_id=343611),
    )

    result = service.identify_disc("JackReacherNeverGoBack")

    assert result.movie_title == "Jack Reacher: Never Go Back"
    assert result.tmdb_id == 343611


def test_context_matching_uses_makemkv_title_names(monkeypatch) -> None:
    service = MetadataService()
    monkeypatch.setattr(
        service,
        "search_titles",
        lambda query, limit=8: [
            {"media_type": "tv", "title": "Tom Clancy's Jack Ryan", "tmdb_id": 73375, "year": 2018},
            {"media_type": "movie", "title": "Jack Reacher: Never Go Back", "tmdb_id": 343611, "year": 2016},
        ],
    )

    result = service.identify_disc_with_context(
        "JackReacherNeverGoBack",
        title_names=["Jack Reacher Never Go Back"],
    )

    assert result.movie_title == "Jack Reacher: Never Go Back"
    assert result.tmdb_id == 343611
    assert result.evidence == ["Jack Reacher Never Go Back"]
    assert result.evidence_details["source"] == "tmdb_context_search"
    assert result.evidence_details["matched_signal"] == "Jack Reacher Never Go Back"
    assert result.candidate_count == 2


def test_context_matching_uses_runtime_evidence(monkeypatch) -> None:
    service = MetadataService()
    monkeypatch.setattr(
        service,
        "search_titles",
        lambda query, limit=8: [{
            "media_type": "movie",
            "title": "The Matrix",
            "tmdb_id": 603,
            "year": 1999,
            "runtime_seconds": 8160,
        }],
    )

    result = service.identify_disc_with_context(
        "The Matrix",
        title_durations=[8100],
    )

    signals = cast(dict[str, object], result.evidence_details["signals"])
    assert cast(float, signals["runtime_match"]) > 0.9


def test_context_matching_searches_title_names_when_disc_label_is_fuzzy(monkeypatch) -> None:
    service = MetadataService()

    def search_titles(query: str, limit: int = 8) -> list[dict[str, object]]:
        if query == "JackReacherNeverGoBack":
            return [{
                "media_type": "tv",
                "title": "Tom Clancy's Jack Ryan",
                "tmdb_id": 73375,
                "year": 2018,
            }]
        return [{
            "media_type": "movie",
            "title": "Jack Reacher: Never Go Back",
            "tmdb_id": 343611,
            "year": 2016,
        }]

    monkeypatch.setattr(service, "search_titles", search_titles)

    result = service.identify_disc_with_context(
        "JackReacherNeverGoBack",
        title_names=["Jack Reacher Never Go Back"],
    )

    assert result.movie_title == "Jack Reacher: Never Go Back"
    assert result.tmdb_id == 343611


def test_context_matching_uses_omdb_as_independent_confirmation(monkeypatch) -> None:
    service = MetadataService()
    service.settings.omdb_api_key = "omdb-key"
    monkeypatch.setattr(
        service,
        "search_titles",
        lambda query, limit=8: [{
            "media_type": "movie",
            "title": "The Matrix",
            "tmdb_id": 603,
            "year": 1999,
        }],
    )
    monkeypatch.setattr(
        service.omdb,
        "search",
        lambda query, **kwargs: [{
            "Title": "The Matrix",
            "Type": "movie",
            "imdbID": "tt0133093",
        }],
    )

    result = service.identify_disc_with_context("The Matrix")

    assert result.tmdb_id == 603
    signals = cast(dict[str, object], result.evidence_details["signals"])
    assert signals["provider_agreement"] == 1.0
    assert result.evidence_details["omdb_title"] == "The Matrix"
    assert result.evidence_details["imdb_id"] == "tt0133093"


def test_clean_disc_title_normalizes_makemkv_label() -> None:
    assert _clean_disc_title("WALKING_DEAD_S6_D1_BD") == "WALKING DEAD"


def test_clean_disc_title_extracts_compact_season_disc_suffix() -> None:
    assert _clean_disc_title("24_SEASON5_D1") == "24"


def test_identify_disc_searches_clean_title_before_release_label(monkeypatch) -> None:
    service = MetadataService()
    searched: list[str] = []

    def search_show(title: str) -> MetadataMatch | None:
        searched.append(title)
        if title == "24":
            return MetadataMatch(show_name="24", tmdb_id=1242)
        return None

    monkeypatch.setattr(service, "search_show", search_show)
    monkeypatch.setattr(service, "search_movie", lambda title: None)

    result = service.identify_disc("24_SEASON5_D1")

    assert result.show_name == "24"
    assert result.tmdb_id == 1242
    assert searched[0] == "24"
    assert result.evidence_details["source"] == "tmdb_exact_search"

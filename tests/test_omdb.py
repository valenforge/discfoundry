from __future__ import annotations

from unittest.mock import Mock, patch

from discfoundry.services.omdb import OMDbService


def test_omdb_search_sends_api_key_and_query() -> None:
    service = OMDbService()
    service.settings.omdb_api_key = "omdb-key"
    response = Mock()
    response.json.return_value = {
        "Response": "True",
        "Search": [{"Title": "The Matrix", "Year": "1999", "imdbID": "tt0133093"}],
    }
    response.raise_for_status.return_value = None

    with patch("discfoundry.services.omdb.requests.get", return_value=response) as get:
        results = service.search("Matrix", year=1999, media_type="movie")

    assert results[0]["imdbID"] == "tt0133093"
    assert get.call_args.kwargs["params"] == {
        "apikey": "omdb-key",
        "s": "Matrix",
        "r": "json",
        "y": 1999,
        "type": "movie",
    }


def test_omdb_connection_test_requires_valid_result() -> None:
    service = OMDbService()
    service.settings.omdb_api_key = "omdb-key"
    response = Mock()
    response.json.return_value = {"Response": "True", "Title": "The Matrix", "Year": "1999"}
    response.raise_for_status.return_value = None

    with patch("discfoundry.services.omdb.requests.get", return_value=response):
        result = service.test_connection()

    assert result == {"ok": True, "title": "The Matrix", "version": "1999"}


def test_omdb_connection_test_uses_supplied_unsaved_key() -> None:
    service = OMDbService()
    service.settings.omdb_api_key = ""
    response = Mock()
    response.json.return_value = {"Response": "True", "Title": "The Matrix", "Year": "1999"}
    response.raise_for_status.return_value = None

    with patch("discfoundry.services.omdb.requests.get", return_value=response) as get:
        result = service.test_connection("form-key")

    assert result["ok"] is True
    assert get.call_args.kwargs["params"]["apikey"] == "form-key"

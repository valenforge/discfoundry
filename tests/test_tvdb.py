from __future__ import annotations

from unittest.mock import Mock, patch

from discfoundry.services.tvdb import TVDBService


def test_tvdb_login_uses_api_key_and_returns_series_match() -> None:
    login = Mock()
    login.json.return_value = {"data": {"token": "jwt-token"}}
    login.raise_for_status.return_value = None
    search = Mock()
    search.json.return_value = {
        "data": [{"id": 123, "name": "Example Show", "firstAired": "2020-01-01"}]
    }
    search.raise_for_status.return_value = None
    service = TVDBService()
    service.settings.tvdb_api_key = "api-key"
    service.settings.tvdb_pin = ""

    with patch("discfoundry.services.tvdb.requests.post", return_value=login) as post:
        with patch("discfoundry.services.tvdb.requests.request", return_value=search) as request:
            result = service.identify_show("Example Show", 2020)

    assert result is not None
    assert result["tvdb_id"] == 123
    assert result["confidence"] == 0.99
    assert post.call_args.kwargs["json"] == {"apikey": "api-key"}
    assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer jwt-token"

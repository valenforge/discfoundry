from __future__ import annotations

from unittest.mock import Mock, patch

from discfoundry.services.publishing import PublishingService


def test_movie_publish_uses_movie_library_and_filename(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path
    service.settings.jellyfin_media_path = ""
    service.settings.jellyfin_movies_path = ""
    service.settings.jellyfin_shows_path = ""
    source = tmp_path / "source.mkv"
    source.write_bytes(b"movie")

    result = service.publish_for_title(
        "The Example Movie",
        str(source),
    )

    assert result["status"] == "complete"
    assert (tmp_path / "publish" / "Movies" / "The Example Movie.mkv").exists()


def test_show_publish_uses_season_episode_path(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path
    service.settings.jellyfin_media_path = ""
    service.settings.jellyfin_movies_path = ""
    service.settings.jellyfin_shows_path = ""
    source = tmp_path / "source.mkv"
    source.write_bytes(b"episode")

    result = service.publish_for_title(
        "Example Show S01E02",
        str(source),
        show_name="Example Show",
        season=1,
        episode=2,
        tmdb_id=1399,
        imdb_id="tt0386676",
    )

    assert result["status"] == "complete"
    assert (tmp_path / "publish" / "TV Shows" / "Example Show" / "Season 1" / "Example Show - S01E02.mkv").exists()
    assert (tmp_path / "publish" / "TV Shows" / "Example Show" / "Season 1" / "Example Show - S01E02.nfo").exists()
    show_nfo = (tmp_path / "publish" / "TV Shows" / "Example Show" / "Example Show.nfo").read_text()
    assert '<uniqueid type="tmdb">1399</uniqueid>' in show_nfo
    assert source.exists()


def test_special_publish_uses_season_zero_and_special_nfo(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path
    service.settings.jellyfin_media_path = ""
    service.settings.jellyfin_movies_path = ""
    service.settings.jellyfin_shows_path = ""
    source = tmp_path / "special.mkv"
    source.write_bytes(b"special")

    result = service.publish_for_title(
        "Behind the Scenes",
        str(source),
        show_name="Example Show",
        season=0,
        episode=1,
        tmdb_id=1399,
        imdb_id="tt0386676",
    )

    assert result["status"] == "complete"
    target = tmp_path / "publish" / "TV Shows" / "Example Show" / "Season 0" / "Example Show - S00E01.mkv"
    assert target.exists()
    nfo = target.with_suffix(".nfo").read_text()
    assert "<title>Behind the Scenes</title>" in nfo
    assert "<season>0</season>" in nfo
    assert "<episode>1</episode>" in nfo
    assert '<uniqueid type="tmdb">1399</uniqueid>' in nfo


def test_publish_writes_provider_ids_to_nfo_sidecars(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path
    service.settings.jellyfin_media_path = ""
    service.settings.jellyfin_movies_path = ""
    service.settings.jellyfin_shows_path = ""
    source = tmp_path / "source.mkv"
    source.write_bytes(b"movie")

    result = service.publish_for_title(
        "The Matrix",
        str(source),
        tmdb_id=603,
        imdb_id="tt0133093",
        year=1999,
    )

    assert result["status"] == "complete"
    nfo = (tmp_path / "publish" / "Movies" / "The Matrix.nfo").read_text()
    assert '<uniqueid type="tmdb">603</uniqueid>' in nfo
    assert '<uniqueid type="imdb">tt0133093</uniqueid>' in nfo


def test_publish_reports_missing_source(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path

    result = service.publish_file(str(tmp_path / "missing.mkv"))

    assert result["status"] == "failed"
    assert "missing.mkv" in str(result["error"])


def test_publish_triggers_jellyfin_scan_when_configured(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path
    service.settings.jellyfin_url = "http://jellyfin"
    service.settings.jellyfin_api_key = "secret"
    source = tmp_path / "source.mkv"
    source.write_bytes(b"movie")

    with patch("discfoundry.services.publishing.requests.post") as post:
        result = service.publish_file(str(source))

    assert result["status"] == "complete"
    post.assert_called_once()


def test_publish_can_defer_jellyfin_scan(tmp_path) -> None:
    service = PublishingService()
    service.settings.data_dir = tmp_path
    service.settings.jellyfin_url = "http://jellyfin"
    service.settings.jellyfin_api_key = "secret"
    source = tmp_path / "source.mkv"
    source.write_bytes(b"movie")

    with patch("discfoundry.services.publishing.requests.post") as post:
        result = service.publish_file(str(source), trigger_refresh=False)

    assert result["status"] == "complete"
    post.assert_not_called()


def test_jellyfin_health_checks_libraries_and_publish_paths(tmp_path) -> None:
    service = PublishingService()
    original_url = service.settings.jellyfin_url
    original_key = service.settings.jellyfin_api_key
    original_movies_path = service.settings.jellyfin_movies_path
    original_shows_path = service.settings.jellyfin_shows_path
    movies = tmp_path / "Movies"
    shows = tmp_path / "TV Shows"
    movies.mkdir()
    shows.mkdir()
    service.settings.jellyfin_url = "http://jellyfin"
    service.settings.jellyfin_api_key = "secret"
    service.settings.jellyfin_movies_path = str(movies)
    service.settings.jellyfin_shows_path = str(shows)
    system_response = Mock()
    system_response.json.return_value = {"ServerName": "Home", "Version": "10.10.7"}
    libraries_response = Mock()
    libraries_response.json.return_value = [
        {"Name": "Movies", "Locations": [str(movies)]},
        {"Name": "TV Shows", "Locations": [str(shows)]},
    ]

    try:
        with patch(
            "discfoundry.services.publishing.requests.get",
            side_effect=[system_response, libraries_response],
        ):
            result = service.jellyfin_health()
    finally:
        service.settings.jellyfin_url = original_url
        service.settings.jellyfin_api_key = original_key
        service.settings.jellyfin_movies_path = original_movies_path
        service.settings.jellyfin_shows_path = original_shows_path

    assert result["ok"] is True
    assert result["status"] == "ok"
    checks = result.get("checks")
    assert isinstance(checks, list)
    assert all(isinstance(check, dict) and check["status"] == "ok" for check in checks)


def test_jellyfin_health_reports_missing_publish_path(tmp_path) -> None:
    service = PublishingService()
    original_url = service.settings.jellyfin_url
    original_key = service.settings.jellyfin_api_key
    original_movies_path = service.settings.jellyfin_movies_path
    original_shows_path = service.settings.jellyfin_shows_path
    service.settings.jellyfin_url = "http://jellyfin"
    service.settings.jellyfin_api_key = "secret"
    service.settings.jellyfin_movies_path = str(tmp_path / "missing")
    service.settings.jellyfin_shows_path = ""
    system_response = Mock()
    system_response.json.return_value = {"ServerName": "Home", "Version": "10.10.7"}
    libraries_response = Mock()
    libraries_response.json.return_value = []

    try:
        with patch(
            "discfoundry.services.publishing.requests.get",
            side_effect=[system_response, libraries_response],
        ):
            result = service.jellyfin_health()
    finally:
        service.settings.jellyfin_url = original_url
        service.settings.jellyfin_api_key = original_key
        service.settings.jellyfin_movies_path = original_movies_path
        service.settings.jellyfin_shows_path = original_shows_path

    assert result["ok"] is False
    assert result["status"] == "error"
    checks = result.get("checks")
    assert isinstance(checks, list)
    assert any(
        isinstance(check, dict)
        and check["name"] == "movies_path"
        and check["status"] == "error"
        for check in checks
    )

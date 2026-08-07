from __future__ import annotations

import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

from discfoundry.services.makemkv import MakeMKVService
from discfoundry.services.metadata import MetadataService


FIXTURES = Path(__file__).parent / "fixtures"


def test_makemkv_disc_fixtures_preserve_disc_and_title_metadata() -> None:
    service = MakeMKVService()
    disc1 = (FIXTURES / "makemkv" / "heroes_disc1.txt").read_text()
    disc2 = (FIXTURES / "makemkv" / "heroes_disc2.txt").read_text()

    first = service._parse_text_scan(
        subprocess.CompletedProcess([], 0, disc1, ""),
        "Unknown",
        "unknown",
        device="/dev/sr0",
    )
    second = service._parse_text_scan(
        subprocess.CompletedProcess([], 0, disc2, ""),
        "Unknown",
        "unknown",
        device="/dev/sr0",
    )

    assert first.disc_title == "HEROES_S01_D1"
    assert second.disc_title == "HEROES_S01_D2"
    assert [title.id for title in first.titles] == [7, 8]
    assert [title.id for title in second.titles] == [9, 10]
    assert all(title.duration_seconds == 2530 or title.duration_seconds == 2525 for title in first.titles)


def test_tmdb_fixture_resolves_remake_ambiguity(monkeypatch) -> None:
    responses = json.loads((FIXTURES / "tmdb" / "jack_reacher_candidates.json").read_text())
    service = MetadataService()
    service.settings.tmdb_api_key = "test-key"

    def get(url: str, **kwargs: object) -> Mock:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = responses["tv" if url.endswith("/search/tv") else "movie"]
        return response

    monkeypatch.setattr("discfoundry.services.metadata.requests.get", get)
    result = service.identify_disc_with_context(
        "JackReacherNeverGoBack",
        title_names=["Jack Reacher Never Go Back"],
    )

    assert result.movie_title == "Jack Reacher: Never Go Back"
    assert result.tmdb_id == 343611
    assert result.candidate_count == 2


def test_tmdb_fixture_handles_regional_title_candidates(monkeypatch) -> None:
    responses = json.loads((FIXTURES / "tmdb" / "regional_show_candidates.json").read_text())
    service = MetadataService()
    service.settings.tmdb_api_key = "test-key"

    def get(url: str, **kwargs: object) -> Mock:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = responses["tv" if url.endswith("/search/tv") else "movie"]
        return response

    monkeypatch.setattr("discfoundry.services.metadata.requests.get", get)
    result = service.identify_disc_with_context(
        "TATORT",
        volume_label="TATORT_S12_D1",
        title_names=["Tatort"],
    )

    assert result.show_name == "Tatort"
    assert result.tmdb_id == 12345

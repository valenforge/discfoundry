from __future__ import annotations

from unittest.mock import patch

from discfoundry.services.opensubtitles import OpenSubtitlesService


def test_opensubtitles_scores_matching_dialogue() -> None:
    service = OpenSubtitlesService("key")

    score = service.score_episode(
        "Identity theft is not a joke, Jim!",
        "00:01:00,000 --> 00:01:04,000\nIdentity theft is not a joke, Jim!",
    )

    assert score == 1.0


def test_opensubtitles_downloads_plain_subtitle_text() -> None:
    service = OpenSubtitlesService("key")
    search = {"data": [{"attributes": {"files": [{"file_id": 42}]}}]}
    download = {"link": "https://cdn.example/subtitle.srt"}

    with patch("discfoundry.services.opensubtitles.requests.get") as get, patch(
        "discfoundry.services.opensubtitles.requests.post"
    ) as post:
        get.side_effect = [
            _Response(search),
            _Response({}, content=b"1\n00:00:01,000 --> 00:00:02,000\nHello there"),
        ]
        post.return_value = _Response(download)

        text = service.fetch_episode_text("The Office", 2, 9)

    assert text is not None
    assert "Hello there" in text


def test_opensubtitles_caches_episode_downloads() -> None:
    service = OpenSubtitlesService("key")
    search = {"data": [{"attributes": {"files": [{"file_id": 42}]}}]}
    download = {"link": "https://cdn.example/subtitle.srt"}

    with patch("discfoundry.services.opensubtitles.requests.get") as get, patch(
        "discfoundry.services.opensubtitles.requests.post"
    ) as post:
        get.side_effect = [
            _Response(search),
            _Response({}, content=b"subtitle"),
        ]
        post.return_value = _Response(download)

        first = service.fetch_episode_text("The Office", 2, 9)
        second = service.fetch_episode_text("the office", 2, 9)

    assert first == second == "subtitle"
    assert get.call_count == 2
    assert post.call_count == 1


class _Response:
    def __init__(self, payload: object, *, content: bytes = b"") -> None:
        self.payload = payload
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self.payload

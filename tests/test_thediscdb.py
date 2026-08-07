from __future__ import annotations

from types import SimpleNamespace

from discfoundry.services import thediscdb


def test_match_main_title_uses_playlist_duration_and_size(monkeypatch) -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "data": {
                    "mediaItems": {
                        "edges": [{
                            "node": {
                                "title": "Example Movie",
                                "releases": [{
                                    "title": "Example Blu-ray",
                                    "discs": [{
                                        "id": 7,
                                        "index": 1,
                                        "titles": [{
                                            "sourceFile": "00800.mpls",
                                            "duration": "2:00:00",
                                            "size": "1000",
                                            "item": {"title": "Example Movie", "type": "MainMovie"},
                                        }],
                                    }],
                                }],
                            },
                        }],
                    },
                },
            }

    monkeypatch.setattr(thediscdb.requests, "post", lambda *args, **kwargs: Response())
    title = SimpleNamespace(
        id=42,
        playlist="00800",
        duration_seconds=7200,
        size_bytes=1000,
    )

    result = thediscdb.TheDiscDbService().match_main_title(120, [title])

    assert result is not None
    assert result["title_id"] == 42
    assert result["source_file"] == "00800.mpls"
    assert result["score"] == 1.0


def test_match_main_title_returns_none_for_unmatched_playlist(monkeypatch) -> None:
    monkeypatch.setattr(thediscdb.requests, "post", lambda *args, **kwargs: type(
        "Response", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: {"data": {"mediaItems": {"edges": []}}},
        }
    )())

    result = thediscdb.TheDiscDbService().match_main_title(120, [])

    assert result is None


def test_match_episode_titles_requires_complete_unique_assignments(monkeypatch) -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "data": {
                    "mediaItems": {
                        "edges": [{
                            "node": {
                                "title": "Example Show",
                                "releases": [{
                                    "discs": [{
                                        "id": 8,
                                        "index": 1,
                                        "titles": [
                                            {"sourceFile": "00001.mpls", "duration": "0:42:00", "size": "1000", "item": {"season": 1, "episode": 1}},
                                            {"sourceFile": "00002.mpls", "duration": "0:43:00", "size": "1100", "item": {"season": 1, "episode": 2}},
                                        ],
                                    }],
                                }],
                            },
                        }],
                    },
                },
            }

    monkeypatch.setattr(thediscdb.requests, "post", lambda *args, **kwargs: Response())
    titles = [
        SimpleNamespace(id=1, playlist="00001", duration_seconds=2520, size_bytes=1000),
        SimpleNamespace(id=2, playlist="00002", duration_seconds=2580, size_bytes=1100),
    ]

    result = thediscdb.TheDiscDbService().match_episode_titles(1399, titles)

    assert result is not None
    assert result[1]["season"] == 1
    assert result[1]["episode"] == 1
    assert result[2]["episode"] == 2

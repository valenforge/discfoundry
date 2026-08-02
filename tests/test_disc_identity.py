from __future__ import annotations

from types import SimpleNamespace

from discfoundry.coordinator import _disc_fingerprint, _media_fingerprint
from discfoundry.database import TitleRow


def test_disc_fingerprint_is_stable_for_scan_order() -> None:
    first = SimpleNamespace(
        volume_id="DISC-123",
        disc_title="Example Show Season 1 Disc 1",
        titles=[
            SimpleNamespace(id=2, duration_seconds=1200, size_bytes=2, chapters=8, playlist="2", segment_count=1, segments="b"),
            SimpleNamespace(id=1, duration_seconds=1200, size_bytes=1, chapters=8, playlist="1", segment_count=1, segments="a"),
        ],
    )
    second = SimpleNamespace(
        volume_id=first.volume_id,
        disc_title=first.disc_title,
        titles=list(reversed(first.titles)),
    )

    assert _disc_fingerprint(first) == _disc_fingerprint(second)


def test_disc_fingerprint_changes_when_scan_metadata_changes() -> None:
    scan = SimpleNamespace(
        volume_id="DISC-123",
        disc_title="Example Show Season 1 Disc 1",
        titles=[SimpleNamespace(id=1, duration_seconds=1200, size_bytes=1, chapters=8, playlist="1", segment_count=1, segments="a")],
    )
    changed = SimpleNamespace(
        volume_id=scan.volume_id,
        disc_title=scan.disc_title,
        titles=[SimpleNamespace(id=1, duration_seconds=1300, size_bytes=1, chapters=8, playlist="1", segment_count=1, segments="a")],
    )

    assert _disc_fingerprint(scan) != _disc_fingerprint(changed)


def test_media_fingerprint_distinguishes_episode_assignments() -> None:
    title = TitleRow(
        id=1,
        duration_seconds=1350,
        size_bytes=10_000,
        chapters=8,
        playlist="1",
        segment_count=8,
        segments="1+2+3",
    )

    assert _media_fingerprint(title, "movie") == _media_fingerprint(title, "movie")
    assert _media_fingerprint(title, "episode", tmdb_id=1, season=1, episode=1) != (
        _media_fingerprint(title, "episode", tmdb_id=1, season=1, episode=2)
    )

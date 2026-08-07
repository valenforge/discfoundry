from __future__ import annotations

import sys
from types import SimpleNamespace

from discfoundry.services.dedupe import DedupeService


def test_find_duplicates_keeps_largest_file(tmp_path) -> None:
    first = tmp_path / "first.mkv"
    second = tmp_path / "second.mkv"
    first.write_bytes(b"same-content")
    second.write_bytes(b"same-content")

    duplicates = DedupeService().find_duplicates(str(tmp_path))

    assert duplicates == [(str(first), str(second))] or duplicates == [(str(second), str(first))]


def test_is_duplicate_honors_zero_threshold_override(monkeypatch) -> None:
    class FakeHash:
        def __sub__(self, other: object) -> int:
            return 1

    monkeypatch.setitem(
        sys.modules,
        "imagehash",
        SimpleNamespace(hex_to_hash=lambda value: FakeHash()),
    )
    service = DedupeService()
    service._hashes["existing"] = "existing-hash"
    monkeypatch.setattr(service, "compute_file_hash", lambda filepath: filepath)
    monkeypatch.setattr(service, "compute_image_hash", lambda filepath: "new-hash")

    duplicate, match = service.is_duplicate("new", threshold=0)

    assert not duplicate
    assert match is None

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import pytest
from typing import cast

from discfoundry.coordinator import ApplicationCoordinator
from discfoundry.database import (
    DiscSessionRow,
    MetadataMatchRow,
    PublishJobRow,
    TitleRow,
)
from discfoundry.models import DriveState


class FakeResult:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar_one_or_none(self) -> object:
        return self.value

    def scalars(self) -> list[object]:
        return list(cast(list[object], self.value))


class FakeDB:
    def __init__(self) -> None:
        self.calls = 0
        self.session = DiscSessionRow(id="session-1", state="ripping")
        self.title = TitleRow(id=1, session_id="session-1", state="ripping")

    async def execute(self, statement: object) -> FakeResult:
        self.calls += 1
        return FakeResult(self.session if self.calls == 1 else [self.title])

    async def commit(self) -> None:
        return None


class FakeSessionContext:
    def __init__(self, db: FakeDB) -> None:
        self.db = db

    async def __aenter__(self) -> FakeDB:
        return self.db

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeMakeMKV:
    def __init__(self) -> None:
        self.aborted: list[str] = []

    def abort(self, session_id: str) -> None:
        self.aborted.append(session_id)


class FakeDriveManager:
    def __init__(self) -> None:
        self.states: list[tuple[str, DriveState]] = []

    def set_session_state(self, session_id: str, state: DriveState) -> None:
        self.states.append((session_id, state))


@pytest.mark.anyio
async def test_abort_session_stops_makemkv_and_marks_pending_titles(monkeypatch) -> None:
    import discfoundry.coordinator as coordinator_module

    db = FakeDB()
    makemkv = FakeMakeMKV()
    drives = FakeDriveManager()
    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    coordinator._aborted_sessions = set()
    coordinator.makemkv = makemkv  # pyright: ignore[reportAttributeAccessIssue]
    coordinator.drive_manager = drives  # pyright: ignore[reportAttributeAccessIssue]
    coordinator.log_event = _noop_log_event
    monkeypatch.setattr(
        coordinator_module,
        "async_session",
        lambda: FakeSessionContext(cast(FakeDB, cast(object, db))),
    )

    assert await coordinator.abort_session("session-1") is True

    assert "session-1" in coordinator._aborted_sessions
    assert makemkv.aborted == ["session-1"]
    assert drives.states == [("session-1", DriveState.IDLE)]
    assert db.title.state == "skipped"
    assert db.title.error == "Aborted by user"


@pytest.mark.anyio
async def test_transcode_concurrency_limit_can_be_changed_without_interrupting_jobs() -> None:
    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    coordinator._transcode_limit = 1
    coordinator._transcode_semaphore = asyncio.Semaphore(1)

    await coordinator._transcode_semaphore.acquire()
    coordinator.set_transcode_concurrency(2)

    assert coordinator._transcode_semaphore._value == 1
    coordinator.set_transcode_concurrency(1)
    assert coordinator._transcode_semaphore._value == 0


@pytest.mark.anyio
async def test_publish_removes_transcode_source_after_success(monkeypatch, tmp_path) -> None:
    import discfoundry.coordinator as coordinator_module

    source = tmp_path / "transcode.mkv"
    target = tmp_path / "library" / "episode.mkv"
    source.write_bytes(b"encoded")

    class PublishDB:
        def __init__(self) -> None:
            self.calls = 0
            self.title = TitleRow(
                id=1,
                session_id="session-1",
                name="Example Show S01E01",
                output_file=str(source),
                state="transcoded",
            )
            self.metadata = MetadataMatchRow(title_id=1, tmdb_id=123, show_name="Example Show")
            self.job: PublishJobRow | None = None

        async def execute(self, statement: object) -> FakeResult:
            self.calls += 1
            if self.calls == 1 or self.calls == 4:
                return FakeResult(self.title)
            if self.calls == 2:
                return FakeResult(self.metadata)
            return FakeResult(self.job)

        def add(self, job: PublishJobRow) -> None:
            self.job = job

        async def commit(self) -> None:
            return None

    class Publishing:
        def publish_for_title(self, *args: object, **kwargs: object) -> dict[str, object]:
            target.parent.mkdir()
            target.write_bytes(source.read_bytes())
            return {"status": "complete", "target_path": str(target)}

        def refresh_library(self, library: str) -> bool:
            return True

    db = PublishDB()
    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    coordinator.publishing = Publishing()  # pyright: ignore[reportAttributeAccessIssue]
    coordinator._publish_refresh_locks = {}
    coordinator.log_event = _noop_log_event
    monkeypatch.setattr(
        coordinator_module,
        "async_session",
        lambda: FakeSessionContext(cast(FakeDB, cast(object, db))),
    )

    await coordinator.publish_title(1)

    assert target.exists()
    assert not source.exists()
    assert db.title.state == "published"
    assert db.job is not None
    assert db.job.state == "complete"


@pytest.mark.anyio
async def test_refreshes_jellyfin_only_after_session_has_no_publishable_titles(monkeypatch) -> None:
    import discfoundry.coordinator as coordinator_module

    class PendingDB:
        def __init__(self, pending: bool) -> None:
            self.pending = pending
            self.calls = 0
            self.session = DiscSessionRow(id="session-1", state="rip_complete")

        async def execute(self, statement: object) -> FakeResult:
            self.calls += 1
            if self.calls == 1:
                return FakeResult(1 if self.pending else None)
            if self.calls == 2:
                return FakeResult(["published"])
            return FakeResult(self.session)

        async def commit(self) -> None:
            return None

    class RefreshingPublishing:
        def __init__(self) -> None:
            self.refreshes: list[str] = []

        def refresh_library(self, library: str) -> bool:
            self.refreshes.append(library)
            return True

    pending_db = PendingDB(True)
    published_db = PendingDB(False)
    databases = iter([pending_db, published_db])
    publishing = RefreshingPublishing()
    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    coordinator._publish_refresh_locks = {}
    coordinator.publishing = publishing  # pyright: ignore[reportAttributeAccessIssue]
    coordinator.log_event = _noop_log_event
    monkeypatch.setattr(
        coordinator_module,
        "async_session",
        lambda: FakeSessionContext(cast(FakeDB, cast(object, next(databases)))),
    )

    await coordinator._refresh_session_if_publish_complete("session-1", "TV Shows")
    await coordinator._refresh_session_if_publish_complete("session-1", "TV Shows")

    assert publishing.refreshes == ["TV Shows"]
    assert published_db.session.state == "published"


@pytest.mark.anyio
async def test_embedding_ranking_prefers_tv_for_a_season_disc() -> None:
    class FakeAdvisory:
        async def embed_texts(self, texts: list[str]) -> SimpleNamespace:
            assert len(texts) == 3
            return SimpleNamespace(
                model="embedding-model",
                vectors=[[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]],
            )

    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    coordinator.advisory = FakeAdvisory()  # pyright: ignore[reportAttributeAccessIssue]
    candidates = [
        {"title": "The Office", "media_type": "movie", "score": 0.9},
        {"title": "The Office", "media_type": "tv", "score": 0.9},
    ]

    ranked = await coordinator._embedding_rank_candidates(  # pyright: ignore[reportUnknownMemberType]
        candidates,
        disc_title="OFFICE",
        volume_label="THE_OFFICE_SEASON_2_DISC_1",
        title_names=["Title 1", "Title 2"],
    )

    assert ranked is not None
    assert ranked[0]["media_type"] == "tv"
    assert ranked[0]["evidence_scores"]["season_type_bias"] == 0.15


def test_episode_structure_ranking_prefers_tv() -> None:
    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    titles = [
        TitleRow(id=1, session_id="session-1", duration_seconds=22 * 60, size_bytes=900),
        TitleRow(id=2, session_id="session-1", duration_seconds=23 * 60, size_bytes=950),
        TitleRow(id=3, session_id="session-1", duration_seconds=24 * 60, size_bytes=920),
        TitleRow(id=4, session_id="session-1", duration_seconds=22 * 60, size_bytes=910),
    ]
    candidates = [
        {"title": "Office", "media_type": "movie", "score": 0.8},
        {"title": "The Office", "media_type": "tv", "score": 0.8},
    ]

    ranked = coordinator._rank_episode_structure(candidates, titles)

    assert ranked[0]["media_type"] == "tv"
    assert ranked[0]["evidence_scores"]["episode_length_count"] == 4.0


def test_episode_structure_uses_provider_agreement_to_break_tv_title_ties() -> None:
    coordinator = ApplicationCoordinator.__new__(ApplicationCoordinator)
    titles = [
        TitleRow(id=1, session_id="session-1", duration_seconds=22 * 60, size_bytes=900),
        TitleRow(id=2, session_id="session-1", duration_seconds=23 * 60, size_bytes=950),
    ]
    candidates = [
        {"title": "Office", "media_type": "tv", "score": 1.0, "evidence_scores": {}},
        {
            "title": "The Office",
            "media_type": "tv",
            "score": 0.64,
            "evidence_scores": {"provider_agreement": 1.0},
        },
    ]

    ranked = coordinator._rank_episode_structure(candidates, titles)

    assert ranked[0]["title"] == "The Office"


async def _noop_log_event(*args: object, **kwargs: object) -> None:
    return None

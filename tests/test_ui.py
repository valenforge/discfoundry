from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from discfoundry.database import EventRow, TitleRow
from discfoundry.models import DriveState
from discfoundry.services.drive_manager import DriveManager, DriveWorker
from discfoundry import ui


class FakeService:
    enabled: bool = False


class FakeCoordinator:
    advisory: object
    drive_manager: DriveManager

    def __init__(self, service: object | None = None) -> None:
        self.advisory = service
        if service is None:
            self.advisory = FakeService()
        self.drive_manager = DriveManager()
        self.aborted: list[str] = []

    async def abort_session(self, session_id: str) -> bool:
        self.aborted.append(session_id)
        return True


def test_review_reason_uses_scan_failure_event() -> None:
    reason, detail = ui._review_reason_from_event(
        EventRow(event_type="scan", message="Scan failed: MakeMKV key expired")
    )

    assert reason == "scan_failed"
    assert detail == "Scan failed: MakeMKV key expired"


@pytest.mark.anyio
async def test_chat_rejects_questions_when_llm_is_disabled(monkeypatch) -> None:
    monkeypatch.setattr(ui, "get_coordinator", lambda: FakeCoordinator())

    result = await ui.api_llm_chat({"question": "What is running?"})

    assert result == {"ok": False, "error": "LLM integration is disabled"}


@pytest.mark.anyio
async def test_identification_stats_aggregate_outcomes(monkeypatch) -> None:
    class Result:
        def scalars(self) -> list[object]:
            return [
                SimpleNamespace(
                    session_id="s1",
                    title_id=None,
                    created_at=None,
                    details='{"status":"identified","phase":"movie","confidence":0.98}',
                ),
                SimpleNamespace(
                    session_id="s2",
                    title_id=None,
                    created_at=None,
                    details='{"status":"unidentified","phase":"disc","reason":"no_canonical_match","confidence":0.2}',
                ),
            ]

    class Session:
        async def __aenter__(self) -> "Session":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def execute(self, statement: object) -> Result:
            return Result()

    monkeypatch.setattr(ui, "async_session", lambda: Session())

    result = await ui.api_identification_stats()

    assert result["attempts"] == 2
    assert result["identified"] == 1
    assert result["success_rate"] == 0.5
    assert result["by_reason"] == {"no_canonical_match": 1}


@pytest.mark.anyio
async def test_identification_review_queue_returns_low_confidence_sessions(monkeypatch) -> None:
    class Result:
        def __init__(self, rows: list[object]) -> None:
            self.rows = rows

        def scalars(self) -> "Result":
            return self

        def __iter__(self):
            return iter(self.rows)

        def first(self) -> object | None:
            return self.rows[0] if self.rows else None

    session = SimpleNamespace(
        id="session-1",
        disc_title="Example Show",
        volume_label="EXAMPLE_SHOW_S01_D1",
        state="complete",
        media_type="tv",
        tmdb_id=None,
        updated_at=None,
    )

    class DB:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, statement: object) -> Result:
            self.calls += 1
            if self.calls == 1:
                return Result([session])
            return Result([
                SimpleNamespace(
                    details='{"status":"unidentified","phase":"disc","reason":"no_canonical_match","confidence":0.2,"candidates":[{"title":"Example Show","score":0.8}]}',
                )
            ])

    class Session:
        db: DB | None = None

        async def __aenter__(self) -> DB:
            self.db = DB()
            return self.db

        async def __aexit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(ui, "async_session", lambda: Session())

    result = await ui.api_identification_review_queue()

    assert len(result) == 1
    assert result[0]["reason"] == "no_canonical_match"
    assert result[0]["candidates"][0]["title"] == "Example Show"


@pytest.mark.anyio
async def test_chat_rejects_empty_questions_when_enabled(monkeypatch) -> None:
    service = SimpleNamespace(enabled=True)
    monkeypatch.setattr(ui, "get_coordinator", lambda: FakeCoordinator(service))

    result = await ui.api_llm_chat({"question": "  "})

    assert result == {"ok": False, "error": "question is required"}


@pytest.mark.anyio
async def test_chat_uses_live_context_and_assistant_profile(monkeypatch) -> None:
    class Service:
        enabled: bool = True
        kwargs: dict[str, Any] = {}

        async def advise(self, **kwargs: object) -> dict[str, str]:
            self.kwargs = kwargs
            return {"answer": "Two drives are idle."}

    class EmptyResult:
        def scalars(self) -> list[object]:
            return []

    class FakeDB:
        async def execute(self, statement: object) -> EmptyResult:
            return EmptyResult()

    class FakeSession:
        async def __aenter__(self) -> FakeDB:
            return FakeDB()

        async def __aexit__(self, *args: object) -> None:
            return None

    service = Service()
    coordinator = FakeCoordinator(service)
    worker = DriveWorker("/dev/sr1", "test")
    worker.set_state(DriveState.IDLE)
    coordinator.drive_manager.workers[worker.device] = worker
    monkeypatch.setattr(ui, "get_coordinator", lambda: coordinator)
    monkeypatch.setattr(ui, "async_session", lambda: FakeSession())

    result = await ui.api_llm_chat({
        "question": "What is running?",
        "history": [{"role": "user", "content": "Hello"}],
    })

    assert result == {"ok": True, "answer": "Two drives are idle."}
    kwargs = service.kwargs
    assert kwargs["profile_name"] == "assistant_chat"
    assert cast(Any, kwargs["category"]).value == "assistant_question"
    assert "/dev/sr1" in cast(dict[str, str], kwargs["untrusted"])["live_discfoundry_context"]


@pytest.mark.anyio
async def test_eject_aborts_active_rip_before_ejecting(monkeypatch) -> None:
    coordinator = FakeCoordinator()
    worker = DriveWorker("/dev/sr1", "test")
    worker.current_session_id = "session-1"
    worker.set_state(DriveState.RIPPING)
    coordinator.drive_manager.workers[worker.device] = worker
    ejected: list[str] = []
    monkeypatch.setattr(ui, "get_coordinator", lambda: coordinator)
    monkeypatch.setattr("discfoundry.services.drive_manager.eject", ejected.append)
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    result = await ui.api_eject_drive("/dev/sr1")

    assert result == {"ok": True, "device": "/dev/sr1"}
    assert coordinator.aborted == ["session-1"]
    assert ejected == ["/dev/sr1"]


@pytest.mark.anyio
async def test_eject_reports_unknown_drive(monkeypatch) -> None:
    monkeypatch.setattr(ui, "get_coordinator", lambda: FakeCoordinator())

    result = await ui.api_eject_drive("/dev/sr1")

    assert result == {"ok": False, "error": "Drive /dev/sr1 is not available"}


@pytest.mark.anyio
async def test_episode_review_forwards_detection_override(monkeypatch) -> None:
    class ReviewCoordinator:
        args: tuple[object, ...] = ()

        async def apply_episode_review(self, *args: object) -> tuple[bool, str]:
            self.args = args
            return True, "applied"

    coordinator = ReviewCoordinator()
    monkeypatch.setattr(ui, "get_coordinator", lambda: coordinator)

    result = await ui.api_episode_review(
        "session-1",
        {"assignments": [], "excluded_title_ids": [], "override_detection": True},
    )

    assert result == {"ok": True, "message": "applied"}
    assert coordinator.args == ("session-1", [], [], True)


def test_storage_groups_paths_on_same_volume(monkeypatch, tmp_path) -> None:
    settings = ui.get_settings()
    settings.data_dir = tmp_path / "discfoundry"
    settings.jellyfin_movies_path = str(tmp_path / "movies")
    settings.jellyfin_shows_path = ""

    volumes = ui._storage_volumes()

    assert len(volumes) == 1
    assert [path["label"] for path in volumes[0]["paths"]] == ["DiscFoundry data", "Movies"]
    assert volumes[0]["free_bytes"] > 0
    assert volumes[0]["total_bytes"] >= volumes[0]["free_bytes"]


@pytest.mark.anyio
async def test_reset_requires_exact_confirmation() -> None:
    with pytest.raises(HTTPException, match="Confirmation must be RESET"):
        await ui.api_reset_history({"confirmation": "reset"})


@pytest.mark.anyio
async def test_title_preview_supports_byte_ranges(monkeypatch, tmp_path) -> None:
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"0123456789")

    class Result:
        def scalar_one_or_none(self) -> TitleRow:
            return TitleRow(
                id=7,
                session_id="session-1",
                state="transcoded",
                output_file=str(source),
            )

    class DB:
        async def execute(self, statement: object) -> Result:
            return Result()

    class Session:
        async def __aenter__(self) -> DB:
            return DB()

        async def __aexit__(self, *args: object) -> None:
            return None

    request = Request({
        "type": "http",
        "method": "GET",
        "path": "/api/sessions/session-1/titles/7/preview",
        "headers": [(b"range", b"bytes=2-5")],
    })
    monkeypatch.setattr(ui, "async_session", lambda: Session())

    response = await ui.api_title_preview(request, "session-1", 7)
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk)
    body = b"".join(chunks)

    assert response.status_code == 206
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert body == b"2345"


def test_clear_logs_truncates_current_and_rotated_files(tmp_path) -> None:
    from discfoundry.config import get_settings

    settings = get_settings()
    log_path = settings.log_dir / "discfoundry.log"
    log_path.write_text("current log\n", encoding="utf-8")
    rotated_path = settings.log_dir / "discfoundry.log.1"
    rotated_path.write_text("old log\n", encoding="utf-8")

    result = ui._clear_log_file()

    assert result is None
    assert log_path.read_text(encoding="utf-8") == ""
    assert not rotated_path.exists()


async def _no_sleep(delay: float) -> None:
    return None

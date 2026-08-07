from __future__ import annotations

import pytest
from typing import cast

from discfoundry.database import DiscSessionRow, DriveRow
from discfoundry.models import DriveState
from discfoundry.services.drive_manager import DriveManager, DriveWorker


class _EmptyResult:
    def scalar_one_or_none(self):
        return None


class _SessionDB:
    def __init__(self) -> None:
        self.added: list[object] = []

    async def execute(self, statement: object) -> _EmptyResult:
        return _EmptyResult()

    def add(self, value: object) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None


class _SessionContext:
    def __init__(self, db: _SessionDB) -> None:
        self.db = db

    async def __aenter__(self) -> _SessionDB:
        return self.db

    async def __aexit__(self, *args: object) -> None:
        return None


def test_eject_drive_clears_disc_state(monkeypatch) -> None:
    manager = DriveManager()
    worker = DriveWorker("/dev/sr1", "test")
    worker.disc_label = "DISC"
    worker.current_session_id = "session-1"
    manager.workers[worker.device] = worker
    calls: list[str] = []
    monkeypatch.setattr("discfoundry.services.drive_manager.eject", calls.append)

    manager.eject_drive("/dev/sr1")

    assert calls == ["/dev/sr1"]
    assert worker.state == DriveState.IDLE
    assert worker.disc_label is None
    assert worker.current_session_id is None


def test_eject_drive_preserves_error_state_when_device_command_fails(monkeypatch) -> None:
    manager = DriveManager()
    worker = DriveWorker("/dev/sr1", "test")
    manager.workers[worker.device] = worker
    monkeypatch.setattr(
        "discfoundry.services.drive_manager.eject",
        lambda device: (_ for _ in ()).throw(RuntimeError("device busy")),
    )

    with pytest.raises(RuntimeError, match="device busy"):
        manager.eject_drive("/dev/sr1")

    assert worker.state == DriveState.EJECTING


@pytest.mark.anyio
async def test_create_session_persists_drive_before_disc(monkeypatch) -> None:
    import discfoundry.services.drive_manager as module

    manager = DriveManager()
    worker = DriveWorker("/dev/sr0", "Optical Drive")
    worker.disc_label = "OFFICE"
    db = _SessionDB()
    monkeypatch.setattr(module, "async_session", lambda: _SessionContext(db))

    await manager._create_session(worker)

    assert len(db.added) == 2
    assert cast(DriveRow, db.added[0]).device == "/dev/sr0"
    assert cast(DiscSessionRow, db.added[1]).drive_device == "/dev/sr0"

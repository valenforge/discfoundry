from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import subprocess
import threading
from collections.abc import Callable, Coroutine
from typing import TypedDict

from sqlalchemy import select

from discfoundry.database import DriveRow, DiscSessionRow, async_session
from discfoundry.models import DiscSessionState, DriveInfo, DriveState
from discfoundry.utils import eject

logger = logging.getLogger("discfoundry.drive_manager")


class DriveMetadata(TypedDict):
    name: str
    brand: str | None
    model: str | None
    revision: str | None
    media_types: list[str]
    speed: int | None


def _read_sysfs_value(path: Path) -> str | None:
    try:
        value = path.read_text().strip()
    except (OSError, UnicodeError):
        return None
    return value or None


def _drive_metadata(device: str, fallback_name: str) -> DriveMetadata:
    """Read optional hardware details without making discovery platform-specific."""
    sysfs_device = Path("/sys/class/block") / Path(device).name / "device"
    brand = _read_sysfs_value(sysfs_device / "vendor")
    model = _read_sysfs_value(sysfs_device / "model")
    revision = _read_sysfs_value(sysfs_device / "rev")

    properties: dict[str, str] = {}
    try:
        from discfoundry.utils import run_command

        result = run_command(
            ["udevadm", "info", "--query=property", "--name", device],
            capture=True,
            timeout=5,
        )
        if result.returncode == 0:
            properties = dict(
                line.split("=", 1)
                for line in result.stdout.splitlines()
                if "=" in line
            )
    except (OSError, subprocess.SubprocessError):
        pass

    brand = brand or properties.get("ID_VENDOR")
    model = model or properties.get("ID_MODEL")
    revision = revision or properties.get("ID_REVISION")
    media_types = [
        media_type
        for media_type, flag in (
            ("CD", "ID_CDROM_CD"),
            ("DVD", "ID_CDROM_DVD"),
            ("Blu-ray", "ID_CDROM_BD"),
        )
        if properties.get(flag) == "1"
    ]

    return {
        "name": model or fallback_name,
        "brand": brand,
        "model": model,
        "revision": revision,
        "media_types": media_types,
        "speed": _cdrom_speed(device),
    }


def _cdrom_speed(device: str) -> int | None:
    """Return the kernel-reported speed in CD speed multiples, if available."""
    try:
        text = Path("/proc/sys/dev/cdrom/info").read_text()
    except (OSError, UnicodeError):
        return None

    rows = {
        line.split(":", 1)[0].strip(): line.split(":", 1)[1].split()
        for line in text.splitlines()
        if ":" in line
    }
    names = rows.get("drive name", [])
    speeds = rows.get("drive speed", [])
    try:
        return int(speeds[names.index(Path(device).name)])
    except (ValueError, IndexError):
        return None


class DriveWorker:
    def __init__(
        self,
        device: str,
        name: str,
        *,
        brand: str | None = None,
        model: str | None = None,
        revision: str | None = None,
        media_types: list[str] | None = None,
        speed: int | None = None,
    ) -> None:
        self.device = device
        self.name = name
        self.brand = brand
        self.model = model
        self.revision = revision
        self.media_types = media_types or []
        self.speed = speed
        self.state = DriveState.IDLE
        self.disc_label: str | None = None
        self.current_session_id: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._scan_callback: Callable[[str], None] | None = None
        self._rip_callback: Callable[[str, int | None], None] | None = None

    def to_info(self) -> DriveInfo:
        return DriveInfo(
            device=self.device,
            name=self.name,
            type=self.media_types[-1] if self.media_types else "rom",
            brand=self.brand,
            model=self.model,
            revision=self.revision,
            media_types=self.media_types,
            speed=self.speed,
            state=self.state,
            disc_label=self.disc_label,
            current_session_id=self.current_session_id,
        )

    def set_state(self, state: DriveState) -> None:
        self.state = state
        logger.info("Drive %s state -> %s", self.device, state.value)

    def detect_disc(self) -> bool:
        from discfoundry.utils import disc_present

        return disc_present(self.device)

    def on_scan(self, callback: Callable[[str], None]) -> None:
        self._scan_callback = callback

    def on_rip(self, callback: Callable[[str, int | None], None]) -> None:
        self._rip_callback = callback


class DriveManager:
    def __init__(self) -> None:
        self.workers: dict[str, DriveWorker] = {}
        self._polling = False
        self._poll_thread: threading.Thread | None = None
        self.on_new_session: Callable[[str], Coroutine[None, None, None]] | None = None
        self.on_drive_removed: Callable[[str, str], Coroutine[None, None, None]] | None = None
        self._session_tasks: set[asyncio.Task[None]] = set()
        self._removed_sessions: list[tuple[str, str]] = []

    def discover_drives(self) -> list[DriveWorker]:
        from discfoundry.utils import run_command

        result = run_command(
            ["lsblk", "-dpno", "NAME,MODEL,TYPE"],
            capture=True,
        )

        found: dict[str, str] = {}
        for line in result.stdout.strip().splitlines():
            parts = line.strip().split()
            # TYPE is always the last column; MODEL may contain spaces
            if len(parts) >= 2 and parts[-1] == "rom":
                device = parts[0]
                name = " ".join(parts[1:-1]).strip() if len(parts) > 2 else ""
                found[device] = name

        for device, name in found.items():
            if device not in self.workers:
                metadata = _drive_metadata(device, name)
                worker = DriveWorker(device, **metadata)
                self.workers[device] = worker
                logger.info("Discovered drive: %s (%s)", device, name)

        to_remove = [d for d in self.workers if d not in found]
        for device in to_remove:
            worker = self.workers.pop(device)
            if worker.current_session_id:
                self._removed_sessions.append((worker.current_session_id, device))
            worker.set_state(DriveState.OFFLINE)
            logger.info("Drive removed: %s", device)

        return list(self.workers.values())

    def get_worker(self, device: str) -> DriveWorker | None:
        return self.workers.get(device)

    def get_all_drives(self) -> list[DriveInfo]:
        return [w.to_info() for w in self.workers.values()]

    def restore_session(
        self,
        session_id: str,
        device: str,
        disc_label: str | None,
        session_state: str,
    ) -> bool:
        worker = self.workers.get(device)
        if worker is None:
            return False

        state_map = {
            "scanning": DriveState.SCANNING,
            "ripping": DriveState.RIPPING,
            "transcoding": DriveState.TRANSCODING,
        }
        worker.disc_label = disc_label
        worker.current_session_id = session_id
        worker.set_state(state_map.get(session_state, DriveState.RIPPING))
        return True

    def eject_drive(self, device: str) -> None:
        worker = self.workers.get(device)
        if worker:
            worker.set_state(DriveState.EJECTING)
            eject(device)
            worker.set_state(DriveState.IDLE)
            worker.disc_label = None
            worker.current_session_id = None

    def eject_session_disc(self, session_id: str) -> None:
        for worker in self.workers.values():
            if worker.current_session_id == session_id:
                self.eject_drive(worker.device)
                return

    def start_polling(self, interval: float = 5.0) -> None:
        if self._polling:
            return
        self._polling = True
        self._poll_thread = threading.Thread(
            target=self._poll_loop,
            args=(interval,),
            daemon=True,
        )
        self._poll_thread.start()

    def stop_polling(self) -> None:
        self._polling = False
        if self._poll_thread:
            self._poll_thread.join(timeout=10)
            self._poll_thread = None

    def _poll_loop(self, interval: float) -> None:
        loop = asyncio.new_event_loop()

        async def poll() -> None:
            discovery_interval = 10  # Re-discover drives every 10 polls
            poll_count = 0
            while self._polling:
                try:
                    if poll_count % discovery_interval == 0:
                        self.discover_drives()
                        while self._removed_sessions:
                            session_id, device = self._removed_sessions.pop(0)
                            if self.on_drive_removed is not None:
                                await self.on_drive_removed(session_id, device)
                    await self._check_drives()
                    poll_count += 1
                except Exception:
                    logger.exception("Error polling drives")
                await asyncio.sleep(interval)

        try:
            loop.run_until_complete(poll())
        finally:
            for task in self._session_tasks:
                task.cancel()
            if self._session_tasks:
                loop.run_until_complete(
                    asyncio.gather(*self._session_tasks, return_exceptions=True)
                )
            self._session_tasks.clear()
            loop.close()

    async def _check_drives(self) -> None:
        for device, worker in list(self.workers.items()):
            # Transcoding is session work after the disc has been ejected. A
            # stale state must not block a newly inserted disc.
            if worker.state == DriveState.TRANSCODING:
                worker.set_state(DriveState.IDLE)
                worker.disc_label = None
                worker.current_session_id = None
            has_disc = worker.detect_disc()

            if (
                has_disc
                and worker.state == DriveState.IDLE
                and worker.current_session_id is None
            ):
                from discfoundry.utils import volume_label

                label = volume_label(device)
                worker.disc_label = label
                worker.set_state(DriveState.SCANNING)
                await self._create_session(worker)

            elif not has_disc and worker.state in (
                DriveState.IDLE,
                DriveState.EJECTING,
                DriveState.ERROR,
            ):
                if worker.state == DriveState.ERROR:
                    worker.set_state(DriveState.IDLE)
                if worker.disc_label:
                    worker.disc_label = None
                    worker.current_session_id = None

    async def _create_session(self, worker: DriveWorker) -> None:
        import uuid

        session_id = uuid.uuid4().hex[:16]
        worker.current_session_id = session_id

        try:
            async with async_session() as db:
                drive_result = await db.execute(
                    select(DriveRow).where(DriveRow.device == worker.device)
                )
                drive = drive_result.scalar_one_or_none()
                if drive is None:
                    db.add(DriveRow(
                        device=worker.device,
                        name=worker.name,
                        state=DriveState.SCANNING.value,
                        disc_label=worker.disc_label,
                        current_session_id=session_id,
                    ))
                else:
                    drive.name = worker.name
                    drive.state = DriveState.SCANNING.value
                    drive.disc_label = worker.disc_label
                    drive.current_session_id = session_id
                await db.flush()
                disc = DiscSessionRow(
                    id=session_id,
                    drive_device=worker.device,
                    volume_label=worker.disc_label or "Unknown Disc",
                    state=DiscSessionState.DETECTED.value,
                )
                db.add(disc)
                await db.commit()
        except Exception:
            worker.current_session_id = None
            worker.set_state(DriveState.ERROR)
            raise

        logger.info(
            "New disc session %s on %s: %s",
            session_id,
            worker.device,
            worker.disc_label,
        )

        if self.on_new_session is not None:
            task = asyncio.create_task(self.on_new_session(session_id))
            self._session_tasks.add(task)
            task.add_done_callback(self._session_task_done)

    def _session_task_done(self, task: asyncio.Task[None]) -> None:
        self._session_tasks.discard(task)
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Disc session workflow failed")

    def eject_and_remove_session(self, device: str) -> None:
        worker = self.workers.get(device)
        if worker and worker.current_session_id:
            asyncio.run(self._cleanup_session(worker.current_session_id))
        self.eject_drive(device)

    async def _cleanup_session(self, session_id: str) -> None:
        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            if session:
                session.state = DiscSessionState.COMPLETE.value
                await db.commit()

    def set_session_state(self, session_id: str, state: DriveState) -> None:
        for worker in self.workers.values():
            if worker.current_session_id == session_id:
                worker.set_state(state)
                return


_drive_manager: DriveManager | None = None


def get_drive_manager() -> DriveManager:
    global _drive_manager
    if _drive_manager is None:
        _drive_manager = DriveManager()
        _drive_manager.discover_drives()
    return _drive_manager

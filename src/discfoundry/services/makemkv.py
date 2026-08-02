from __future__ import annotations

import io
import logging
import re
import select
import subprocess
import threading
import time
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import requests

from discfoundry.config import get_settings, is_containerized
from discfoundry.models import ScanResult, TitleInfo

logger = logging.getLogger("discfoundry.makemkv")

_BETA_KEY_URLS = (
    "https://forum.makemkv.com/forum/viewtopic.php?f=5&t=1053",
    "https://www.makemkv.com/forum/viewtopic.php?f=5&t=1053",
)
_KEY_PATTERN = re.compile(r"\bT-[A-Za-z0-9_-]{20,}\b")


def _makemkv_settings_path() -> Path:
    return Path.home() / ".MakeMKV" / "settings.conf"


def _makemkv_keydb_path() -> Path:
    return Path.home() / ".MakeMKV" / "KEYDB.cfg"


def _discfoundry_key_source_path() -> Path:
    return _makemkv_settings_path().with_name(".discfoundry-key-source")


def mark_makemkv_key_manual() -> None:
    path = _discfoundry_key_source_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("manual\n", encoding="utf-8")
    path.chmod(0o600)


def clear_makemkv_key_manual() -> None:
    _discfoundry_key_source_path().unlink(missing_ok=True)


def is_makemkv_key_manual() -> bool:
    try:
        return _discfoundry_key_source_path().read_text(encoding="utf-8").strip() == "manual"
    except FileNotFoundError:
        return False


def get_makemkv_keydb_updated_at() -> str | None:
    try:
        return datetime.fromtimestamp(
            _makemkv_keydb_path().stat().st_mtime,
        ).astimezone().isoformat(timespec="seconds")
    except FileNotFoundError:
        return None


def get_makemkv_key() -> str:
    path = _makemkv_settings_path()
    if not path.exists():
        return ""
    match = re.search(
        r'^\s*app_Key\s*=\s*"([^"]*)"',
        path.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    return match.group(1) if match else ""


def set_makemkv_key(key: str) -> None:
    path = _makemkv_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    replacement = f'app_Key = "{key}"'
    if re.search(r'^\s*app_Key\s*=.*$', content, re.MULTILINE):
        content = re.sub(
            r'^\s*app_Key\s*=.*$',
            replacement,
            content,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        content = content.rstrip() + ("\n" if content.strip() else "") + replacement + "\n"
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)


def _disable_makemkv_updates() -> None:
    """Keep containerized MakeMKV updates under image lifecycle control."""
    path = _makemkv_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    replacement = 'app_UpdateEnable = "0"'
    if re.search(r'^\s*app_UpdateEnable\s*=.*$', content, re.MULTILINE):
        content = re.sub(
            r'^\s*app_UpdateEnable\s*=.*$',
            replacement,
            content,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        content = content.rstrip() + ("\n" if content.strip() else "") + replacement + "\n"
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)


def fetch_latest_beta_key() -> str:
    last_error: Exception | None = None
    for url in _BETA_KEY_URLS:
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "DiscFoundry/0.1", "Accept": "text/html"},
                timeout=20,
            )
            response.raise_for_status()
            matches = _KEY_PATTERN.findall(response.text)
            if matches:
                return matches[-1]
            last_error = RuntimeError("No beta key found on the official forum page")
        except requests.RequestException as exc:
            last_error = exc
            logger.info("MakeMKV beta key source unavailable (%s): %s", url, exc)

    raise RuntimeError("Unable to retrieve a MakeMKV beta key from the official forum") from last_error


def is_expired_beta_key_error(error: BaseException | str) -> bool:
    return "temporary key has expired" in str(error).casefold()


def download_latest_keydb() -> Path:
    response = requests.get(
        "http://fvonline-db.bplaced.net/fv_download.php?lang=eng",
        headers={"User-Agent": "DiscFoundry/0.1", "Accept": "application/zip"},
        timeout=30,
    )
    response.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        members = [
            member
            for member in archive.infolist()
            if Path(member.filename).name.casefold() == "keydb.cfg"
        ]
        if len(members) != 1:
            raise RuntimeError("KEYDB.cfg was not found uniquely in the downloaded archive")
        member = members[0]
        if member.file_size > 100 * 1024 * 1024:
            raise RuntimeError("Downloaded KEYDB.cfg is unexpectedly large")
        content = archive.read(member)

    path = _makemkv_keydb_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(".cfg.tmp")
    try:
        temporary_path.write_bytes(content)
        temporary_path.chmod(0o600)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)
    path.chmod(0o600)
    logger.info("Updated MakeMKV KEYDB.cfg at %s", path)
    return path


def _resolve_device(device: str) -> str:
    if device:
        return device
    from discfoundry.services.drive_manager import get_drive_manager

    dm = get_drive_manager()
    workers = list(dm.workers.values())
    if workers:
        return workers[0].device
    raise RuntimeError("No optical drives detected")


class MakeMKVService:
    def __init__(self) -> None:
        self.settings = get_settings()
        if is_containerized():
            _disable_makemkv_updates()
        self._abort_events: dict[str, threading.Event] = {}
        self._abort_lock = threading.Lock()

    def _run_makemkv(
        self,
        args: list[str],
        *,
        timeout: int | None = None,
        progress_callback: Callable[[str], None] | None = None,
        operation_id: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = ["makemkvcon"] + args
        logger.debug("Running: %s", " ".join(cmd))

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
        )

        abort_event = None
        if operation_id:
            with self._abort_lock:
                abort_event = self._abort_events.setdefault(operation_id, threading.Event())

        stdout_lines: list[str] = []
        stderr_lines: list[str] = []
        start = time.monotonic()

        assert proc.stdout is not None
        assert proc.stderr is not None

        streams = {proc.stdout: stdout_lines, proc.stderr: stderr_lines}
        try:
            while streams:
                if abort_event is not None and abort_event.is_set():
                    proc.kill()
                    proc.wait()
                    diagnostics = "\n".join(
                        line.strip() for line in (*stderr_lines, *stdout_lines) if line.strip()
                    )
                    raise RuntimeError(
                        "MakeMKV operation aborted"
                        + (f": {diagnostics[-4000:]}" if diagnostics else "")
                    )

                readable, _, _ = select.select(streams.keys(), [], [], 0.5)
                for stream in readable:
                    line = stream.readline()
                    if not line:
                        streams.pop(stream, None)
                        continue
                    streams[stream].append(line)
                    if stream is proc.stdout and progress_callback:
                        progress_callback(line)

                elapsed = time.monotonic() - start
                if timeout and elapsed > timeout:
                    proc.kill()
                    diagnostics = "\n".join(
                        line.strip() for line in (*stderr_lines, *stdout_lines) if line.strip()
                    )
                    raise TimeoutError(
                        f"MakeMKV timed out after {timeout}s"
                        + (f": {diagnostics[-4000:]}" if diagnostics else "")
                    )

            proc.wait()
        finally:
            if operation_id:
                with self._abort_lock:
                    self._abort_events.pop(operation_id, None)

        stderr_text = "".join(stderr_lines)
        stdout_text = "".join(stdout_lines)
        if stderr_text.strip():
            logger.debug("MakeMKV stderr: %s", stderr_text.strip())

        return subprocess.CompletedProcess(
            cmd, proc.returncode or 0, stdout_text, stderr_text
        )

    def get_disc_info(self, device: str = "") -> dict[str, str]:
        dev = _resolve_device(device)
        result = self._run_makemkv(["info", f"disc:0={dev}", "-r"])
        return {"raw": result.stdout}

    def scan_titles(self, device: str = "", operation_id: str | None = None) -> ScanResult:
        dev = _resolve_device(device)
        args = ["-r", f"--minlength={self.settings.makemkv_minlength}", "info", f"dev:{dev}"]
        result = self._run_makemkv(
            args,
            timeout=self.settings.makemkv_scan_timeout_minutes * 60,
            operation_id=operation_id,
        )
        if result.returncode != 0:
            error = result.stderr.strip() or result.stdout.strip()
            if is_expired_beta_key_error(error):
                if is_makemkv_key_manual():
                    raise RuntimeError(
                        "MakeMKV rejected the manually configured key as expired or invalid; "
                        "the key was not replaced automatically"
                    )
                logger.warning("MakeMKV temporary key expired; refreshing and retrying scan")
                key = fetch_latest_beta_key()
                set_makemkv_key(key)
                result = self._run_makemkv(
                    args,
                    timeout=self.settings.makemkv_scan_timeout_minutes * 60,
                    operation_id=operation_id,
                )
        if result.returncode != 0:
            raise RuntimeError(
                f"MakeMKV scan failed with return code {result.returncode}: "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )

        return self._parse_text_scan(result, "Unknown Disc", "unknown", device=dev)

    def _parse_text_scan(
        self,
        result: subprocess.CompletedProcess[str],
        disc_title: str,
        volume_id: str,
        *,
        device: str = "",
    ) -> ScanResult:
        stdout = result.stdout
        if not stdout.strip():
            logger.warning(
                "MakeMKV returned empty output (rc=%s, stderr=%s)",
                result.returncode,
                result.stderr.strip() if result.stderr else "",
            )
            return ScanResult(
                disc_title=disc_title,
                volume_id=volume_id,
                titles=[],
            )

        # TINFO robot text format: TINFO:title_id,field_id,0,"value"
        # Actual field IDs (v1.18.4):
        #   8=chapters, 9=duration, 10=size_text, 11=size_bytes,
        #   24=playlist, 25=segment_count, 26=segment_map,
        #   27=filename, 30=summary, 49=disc_name
        _F_CHAPTERS = 8
        _F_DURATION = 9
        _F_SIZE_TEXT = 10
        _F_SIZE_BYTES = 11
        _F_PLAYLIST = 24
        _F_SEG_COUNT = 25
        _F_SEGMENTS = 26
        _F_NAME = 2
        _F_FILENAME = 27
        _F_DISC_NAME = 49

        title_fields: dict[int, dict[int, str]] = {}
        disc_name = ""

        # MakeMKV reports the inserted disc label on the DRV record. CINFO is
        # used by some versions/output modes, so accept both formats.
        for m in re.finditer(
            r'^DRV:\d+,\d+,\d+,\d+,"([^"]*)","([^"]*)","([^"]*)"$',
            stdout,
            re.MULTILINE,
        ):
            if not device or m.group(3) == device:
                if m.group(2).strip():
                    disc_name = m.group(2).strip()
                    break

        for m in re.finditer(
            r'^CINFO:(\d+),\d+,\d+,"(.*?)"$', stdout, re.MULTILINE
        ):
            if int(m.group(1)) in (2, 3) and m.group(2).strip():
                disc_name = m.group(2).strip()

        for m in re.finditer(
            r"^TINFO:(\d+),(\d+),\d+,\"(.+?)\"$",
            stdout,
            re.MULTILINE,
        ):
            tid = int(m.group(1))
            fid = int(m.group(2))
            val = m.group(3)
            title_fields.setdefault(tid, {})[fid] = val
            if fid == _F_DISC_NAME and not disc_name:
                disc_name = val

        for m in re.finditer(
            r"^TINFO:(\d+),(\d+),\d+,([^\"].*)$",
            stdout,
            re.MULTILINE,
        ):
            tid = int(m.group(1))
            fid = int(m.group(2))
            val = m.group(3).strip()
            title_fields.setdefault(tid, {})[fid] = val
            if fid == _F_DISC_NAME and not disc_name:
                disc_name = val

        if not title_fields:
            m = re.search(r"^Disc title:\s*(.+)$", stdout, re.MULTILINE)
            if m:
                disc_title = m.group(1).strip()

            m = re.search(r"^VolumeID:\s*(.+)$", stdout, re.MULTILINE)
            if m:
                volume_id = m.group(1).strip()

            for match in re.finditer(
                r"^(\d+):\s+Name:\s*(.+?)$",
                stdout,
                re.MULTILINE,
            ):
                tid = int(match.group(1))
                title_fields[tid] = {_F_FILENAME: match.group(2).strip()}

                block_start = match.end()
                next_title = re.search(
                    r"^\d+:", stdout[block_start:], re.MULTILINE
                )
                block_end = (
                    block_start + next_title.start()
                    if next_title
                    else len(stdout)
                )
                block = stdout[block_start:block_end]

                ch_m = re.search(r"Chapters:\s*(\d+)", block)
                if ch_m:
                    title_fields[tid][_F_CHAPTERS] = ch_m.group(1)

                dur_m = re.search(r"Duration:\s*(.+?)$", block, re.MULTILINE)
                if dur_m:
                    title_fields[tid][_F_DURATION] = dur_m.group(1).strip()

                sz_m = re.search(r"Size:\s*(.+?)$", block, re.MULTILINE)
                if sz_m:
                    title_fields[tid][_F_SIZE_TEXT] = sz_m.group(1).strip()

                pl_m = re.search(r"Playlist:\s*(.+?)$", block, re.MULTILINE)
                if pl_m:
                    title_fields[tid][_F_PLAYLIST] = pl_m.group(1).strip()

                seg_m = re.search(r"Segments?:\s*(\d+)", block)
                if seg_m:
                    title_fields[tid][_F_SEG_COUNT] = seg_m.group(1)

        titles: list[TitleInfo] = []
        for tid in sorted(title_fields):
            fields = title_fields[tid]
            filename = fields.get(_F_FILENAME, "")
            name = fields.get(_F_NAME) or (Path(filename).stem if filename else f"Title {tid}")
            duration_text = fields.get(_F_DURATION, "")
            chapters = int(fields.get(_F_CHAPTERS, "0") or "0")
            segment_count = int(fields.get(_F_SEG_COUNT, "0") or "0")
            size_text = fields.get(_F_SIZE_TEXT, "")
            playlist = fields.get(_F_PLAYLIST, "")
            size_bytes = _parse_int(fields.get(_F_SIZE_BYTES))
            segments = fields.get(_F_SEGMENTS, "")

            titles.append(
                TitleInfo(
                    id=tid,
                    name=name,
                    chapters=chapters,
                    duration_text=duration_text,
                    duration_seconds=_parse_duration_ms(duration_text),
                    size_text=size_text,
                    size_bytes=size_bytes or _parse_size_bytes(size_text),
                    playlist=playlist,
                    segment_count=segment_count,
                    segments=segments,
                )
            )

        if disc_name:
            disc_title = disc_name

        if not titles:
            logger.warning(
                "No titles parsed from text output (rc=%s). Output: %r",
                result.returncode,
                stdout[:1000],
            )

        return ScanResult(
            disc_title=disc_title,
            volume_id=volume_id,
            titles=sorted(titles, key=lambda t: t.duration_seconds or 0, reverse=True),
        )

    def rip_title(
        self,
        title_id: int,
        device: str = "",
        output_dir: str = "",
        progress_callback: Callable[[str], None] | None = None,
        operation_id: str | None = None,
    ) -> dict[str, object]:
        settings = self.settings
        dev = _resolve_device(device)
        out = output_dir or str(settings.rip_dir)
        Path(out).mkdir(parents=True, exist_ok=True)

        cmd_args = [
            "-r",
            "--messages=-stdout",
            "--progress=-same",
            f"--minlength={settings.makemkv_minlength}",
            "mkv",
            f"dev:{dev}",
            str(title_id) if title_id >= 0 else "all",
            out,
        ]

        output_path = Path(out)
        existing_files = {
            str(f) for f in output_path.iterdir()
            if f.suffix == ".mkv" and f.stat().st_size > 0
        }
        start = time.monotonic()
        result = self._run_makemkv(
            cmd_args,
            timeout=settings.makemkv_title_timeout_minutes * 60,
            progress_callback=progress_callback,
            operation_id=operation_id,
        )
        elapsed = time.monotonic() - start

        output_files = []
        for f in output_path.iterdir():
            if f.suffix == ".mkv" and f.stat().st_size > 0:
                output_files.append(str(f))

        new_output_files = [path for path in output_files if path not in existing_files]
        output_files = new_output_files

        error = ""
        output_log = "\n".join(
            section
            for section in (
                f"STDERR:\n{result.stderr.strip()}" if result.stderr.strip() else "",
                f"STDOUT:\n{result.stdout.strip()}" if result.stdout.strip() else "",
            )
            if section
        )[-12000:]
        if result.returncode != 0:
            error = output_log or f"MakeMKV exited with return code {result.returncode}"
            logger.error("MakeMKV rip failed (rc=%s): %s", result.returncode, error)
        elif not output_files:
            error = "MakeMKV completed without producing an MKV file"
            logger.error("MakeMKV rip produced no output files for title %s", title_id)

        return {
            "title_id": title_id,
            "returncode": result.returncode,
            "elapsed_seconds": elapsed,
            "output_files": output_files,
            "output_file": output_files[0] if output_files else None,
            "output_log": output_log or None,
            "status": "complete" if result.returncode == 0 and output_files else "failed",
            "error": error or None,
        }

    def abort(self, operation_id: str) -> None:
        with self._abort_lock:
            event = self._abort_events.setdefault(operation_id, threading.Event())
            event.set()

    def abort_all(self) -> None:
        with self._abort_lock:
            for event in self._abort_events.values():
                event.set()

    def parse_progress_line(self, line: str) -> tuple[int, int] | None:
        match = re.search(
            r'"PROGRESS","(\d+)","(\d+)"',
            line,
        )
        if match:
            current = int(match.group(1))
            maximum = int(match.group(2))
            return current, maximum

        match = re.search(r"PRGV:(\d+),(\d+),(\d+)", line, re.IGNORECASE)
        if match:
            current = int(match.group(2))
            maximum = int(match.group(3))
            return current, maximum

        match = re.search(r"(\d+)%\s+(?:done|complete)", line, re.IGNORECASE)
        if match:
            pct = int(match.group(1))
            return pct, 100

        return None

    def eject(self, device: str = "") -> None:
        dev = _resolve_device(device)
        self._run_makemkv(["dev", "scan", f"--eject={dev}"])


def _parse_duration_ms(duration_str: str) -> int | None:
    if not duration_str:
        return None
    try:
        parts = duration_str.strip().split(":")
        values = [int(p) for p in parts]
        if len(values) == 3:
            return values[0] * 3600 + values[1] * 60 + values[2]
        if len(values) == 2:
            return values[0] * 60 + values[1]
        return values[0]
    except (ValueError, IndexError):
        return None


def _parse_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _parse_size_bytes(size_str: str) -> int | None:
    if not size_str:
        return None
    match = re.search(r"([\d.]+)\s*(GB|MB|KB|TB|bytes?)", size_str, re.IGNORECASE)
    if not match:
        return None

    value = float(match.group(1))
    unit = match.group(2).lower()

    multipliers = {
        "bytes": 1,
        "kb": 1024,
        "mb": 1024**2,
        "gb": 1024**3,
        "tb": 1024**4,
    }
    multiplier = multipliers.get(unit, 1)
    return int(value * multiplier)

from __future__ import annotations

import logging
import re
import signal
import subprocess
import time
from logging.handlers import RotatingFileHandler
from typing import Callable


logger = logging.getLogger("discfoundry")


def setup_logging(level: str = "INFO") -> None:
    from discfoundry.config import get_settings

    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    root = logging.getLogger("discfoundry")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not any(getattr(existing, "_discfoundry_console", False) for existing in root.handlers):
        setattr(handler, "_discfoundry_console", True)
        root.addHandler(handler)

    if not any(getattr(existing, "_discfoundry_file", False) for existing in root.handlers):
        settings = get_settings()
        file_handler = RotatingFileHandler(
            settings.log_dir / "discfoundry.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        setattr(file_handler, "_discfoundry_file", True)
        root.addHandler(file_handler)


def format_elapsed(seconds: float) -> str:
    total = int(seconds)
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)

    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def parse_duration_seconds(text: str | None) -> int | None:
    if not text:
        return None

    parts = text.strip().split(":")

    try:
        values = [int(part) for part in parts]
    except ValueError:
        return None

    if len(values) == 3:
        hours, minutes, seconds = values
        return hours * 3600 + minutes * 60 + seconds
    if len(values) == 2:
        minutes, seconds = values
        return minutes * 60 + seconds
    if len(values) == 1:
        return values[0]

    return None


def parse_int(text: str | None) -> int | None:
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def run_command(
    cmd: list[str],
    *,
    capture: bool = False,
    timeout: int | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=capture,
        text=True,
        timeout=timeout,
        check=check,
    )


def kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", name).strip("_")


def disc_present(device: str) -> bool:
    result = run_command(["blkid", device], capture=True)
    return result.returncode == 0


def volume_label(device: str) -> str:
    result = run_command(
        ["blkid", "-o", "value", "-s", "LABEL", device],
        capture=True,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return "Unknown Disc"


def eject(device: str) -> None:
    # -T makes eject open or close the tray, depending on its current state.
    result = run_command(["eject", "-T", device], capture=True)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown error"
        raise RuntimeError(f"Unable to eject {device}: {detail}")


def render_progress_bar(fraction: float, elapsed: float, *, width: int = 24) -> str:
    fraction = max(0.0, min(fraction, 1.0))
    filled = round(fraction * width)
    bar = "\u2588" * filled + "\u2591" * (width - filled)
    percent = fraction * 100

    eta_text = "--"
    if fraction > 0.001:
        estimated_total = elapsed / fraction
        remaining = max(estimated_total - elapsed, 0.0)
        eta_text = format_elapsed(remaining)

    return (
        f"  {bar} {percent:5.1f}%  "
        f"elapsed {format_elapsed(elapsed)}  ETA {eta_text}"
    )


def wait_for_process_with_progress(
    proc: subprocess.Popen[str],
    timeout_seconds: int,
    progress_parser: Callable[[str], tuple[int, int] | None] | None = None,
) -> tuple[int | None, str, bool]:
    from queue import Empty, Queue

    output_queue: Queue[str | None] = Queue()
    output_lines: list[str] = []
    start = time.monotonic()
    latest_fraction = 0.0
    last_render = ""

    assert proc.stdout is not None
    stdout_iter = proc.stdout

    def reader() -> None:
        try:
            for line in stdout_iter:
                output_queue.put(line)
        finally:
            output_queue.put(None)

    reader_thread = __import__("threading").Thread(target=reader, daemon=True)
    reader_thread.start()
    stream_finished = False

    while True:
        while True:
            try:
                item = output_queue.get_nowait()
            except Empty:
                break

            if item is None:
                stream_finished = True
                break

            output_lines.append(item)

            if progress_parser is not None:
                parse_result: tuple[int, int] | None = progress_parser(item.strip())
                if parse_result is not None:
                    current, maximum = parse_result
                    if maximum > 0:
                        latest_fraction = max(
                            latest_fraction,
                            min(current / maximum, 1.0),
                        )

        elapsed = time.monotonic() - start
        returncode = proc.poll()

        if elapsed >= timeout_seconds and returncode is None:
            print("\r" + " " * max(len(last_render), 90) + "\r", end="", flush=True)
            return None, "".join(output_lines), True

        display = render_progress_bar(latest_fraction, elapsed)
        if display != last_render:
            print(
                "\r" + display.ljust(max(len(last_render), len(display))),
                end="",
                flush=True,
            )
            last_render = display

        if returncode is not None and stream_finished:
            print("\r" + " " * max(len(last_render), 90) + "\r", end="", flush=True)
            reader_thread.join(timeout=1)
            return returncode, "".join(output_lines), False

        time.sleep(0.2)

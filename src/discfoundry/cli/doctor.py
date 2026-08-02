from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from rich.console import Console
from rich.table import Table

console = Console()


def run_diagnostics() -> None:
    table = Table(title="DiscFoundry Diagnostics")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Details")

    checks = [
        _check_makemkv,
        _check_handbrake,
        _check_ffprobe,
        _check_data_dir,
        _check_tmdb,
        _check_tvdb,
        _check_omdb,
        _check_jellyfin,
    ]

    for check_fn in checks:
        name, status, details = check_fn()
        style = "green" if status == "OK" else "red" if status == "FAIL" else "yellow"
        table.add_row(name, f"[{style}]{status}[/{style}]", details)

    console.print(table)


def _check_makemkv() -> tuple[str, str, str]:
    result = shutil.which("makemkvcon")
    if not result:
        return ("MakeMKV", "FAIL", "makemkvcon not found in PATH")

    proc = subprocess.run(
        ["makemkvcon", "--version"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    version_text = proc.stdout.strip() if proc.returncode == 0 else "unknown"
    return ("MakeMKV", "OK", f"{result} ({version_text})")


def _check_handbrake() -> tuple[str, str, str]:
    result = shutil.which("HandBrakeCLI")
    if not result:
        return ("HandBrake", "FAIL", "HandBrakeCLI not found in PATH")

    proc = subprocess.run(
        ["HandBrakeCLI", "--version"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    version = proc.stdout.strip()[:60] if proc.returncode == 0 else "unknown"
    return ("HandBrake", "OK", f"{result} ({version})")


def _check_ffprobe() -> tuple[str, str, str]:
    result = shutil.which("ffprobe")
    if not result:
        return ("ffprobe", "FAIL", "ffprobe not found in PATH")

    proc = subprocess.run(
        ["ffprobe", "-version"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    version = proc.stdout.split("\n")[0] if proc.returncode == 0 else "unknown"
    return ("ffprobe", "OK", f"{result} ({version})")


def _check_data_dir() -> tuple[str, str, str]:
    settings_path = Path.home() / "discfoundry"
    exists = settings_path.exists()
    writable = os_access(settings_path) if exists else False

    if exists and writable:
        return ("Data Directory", "OK", str(settings_path))
    elif exists:
        return ("Data Directory", "WARN", f"{settings_path} exists but not writable")
    else:
        return ("Data Directory", "WARN", f"{settings_path} does not exist yet")


def _check_tmdb() -> tuple[str, str, str]:
    from discfoundry.config import get_settings
    settings = get_settings()
    if settings.tmdb_api_key:
        return ("TMDB API", "OK", "API key configured")
    return ("TMDB API", "WARN", "No API key set (DISCFOUNDRY_TMDB_API_KEY)")


def _check_jellyfin() -> tuple[str, str, str]:
    from discfoundry.config import get_settings
    settings = get_settings()
    if settings.jellyfin_url and settings.jellyfin_api_key:
        return ("Jellyfin", "OK", f"{settings.jellyfin_url}")
    elif settings.jellyfin_url:
        return ("Jellyfin", "WARN", "URL set but no API key")
    return ("Jellyfin", "WARN", "Not configured (DISCFOUNDRY_JELLYFIN_URL)")


def _check_tvdb() -> tuple[str, str, str]:
    from discfoundry.config import get_settings
    settings = get_settings()
    if settings.tvdb_api_key:
        return ("TVDB API", "OK", "API key configured")
    return ("TVDB API", "WARN", "No API key set (DISCFOUNDRY_TVDB_API_KEY)")


def _check_omdb() -> tuple[str, str, str]:
    from discfoundry.config import get_settings
    settings = get_settings()
    if settings.omdb_api_key:
        return ("OMDb API", "OK", "API key configured")
    return ("OMDb API", "WARN", "No API key set (DISCFOUNDRY_OMDB_API_KEY)")


def os_access(path: Path) -> bool:
    import os as _os

    try:
        return path.exists() and _os.access(path, _os.W_OK)
    except Exception:
        return False

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

from discfoundry.config import get_settings, is_containerized

logger = logging.getLogger("discfoundry.notifications")

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _notification_icon(icon_name: str) -> Path:
    """Return an icon path readable by the host notification daemon."""
    if not is_containerized():
        return _STATIC_DIR / icon_name

    host_data_dir = os.getenv("DISCFOUNDRY_HOST_DATA_DIR", "").strip()
    if not host_data_dir:
        return _STATIC_DIR / icon_name

    icon_dir = Path(host_data_dir) / ".icons"
    icon_path = icon_dir / icon_name
    try:
        icon_dir.mkdir(parents=True, exist_ok=True)
        if not icon_path.exists():
            shutil.copy2(_STATIC_DIR / icon_name, icon_path)
        return icon_path
    except OSError as exc:
        logger.warning("Unable to prepare notification icon: %s", exc)
        return _STATIC_DIR / icon_name


def _notification_phase(message: str) -> str:
    """Classify pipeline messages for start/complete notification filters."""
    if re.search(r"\b(start(?:ed|ing)?|begin(?:ned|ning)?)\b", message.casefold()):
        return "start"
    return "complete"


def send_desktop_notification(event_type: str, message: str, severity: str = "normal") -> None:
    """Send a best-effort desktop notification without affecting the pipeline."""
    settings = get_settings()
    category_enabled = {
        "session": settings.notifications_session,
        "rip": settings.notifications_ripping,
        "transcode": settings.notifications_transcoding,
        "publish": settings.notifications_publishing,
    }
    if not settings.notifications_enabled or not category_enabled.get(event_type, False):
        return

    category_name = {
        "session": "session",
        "rip": "ripping",
        "transcode": "transcoding",
        "publish": "publishing",
    }.get(event_type)
    if category_name:
        phase = _notification_phase(message)
        if not getattr(settings, f"notifications_{category_name}_{phase}", True):
            return

    icon_name = {
        "warning": "discfoundry-warning.svg",
        "error": "discfoundry-error.svg",
    }.get(severity, "discfoundry-disc.svg")
    try:
        command = [
            "notify-send",
            "--app-name=DiscFoundry",
            f"--icon={_notification_icon(icon_name)}",
            f"DiscFoundry {event_type.title()}",
            message,
        ]
        if is_containerized():
            desktop_uid = os.getenv("DISCFOUNDRY_DESKTOP_UID", "1000")
            command = [
                "setpriv",
                f"--reuid={desktop_uid}",
                f"--regid={desktop_uid}",
                "--clear-groups",
                *command,
            ]
        subprocess.run(
            command,
            check=False,
            timeout=5,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Desktop notification unavailable: %s", exc)

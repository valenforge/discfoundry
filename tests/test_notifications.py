from __future__ import annotations

from discfoundry.config import get_settings
from discfoundry.services import notifications


def test_notification_phase_classifies_start_and_terminal_messages() -> None:
    assert notifications._notification_phase("Transcoding started for title 2") == "start"
    assert notifications._notification_phase("Transcoding completed for title 2") == "complete"
    assert notifications._notification_phase("Transcoding failed for title 2") == "complete"


def test_desktop_notification_selects_event_icon(monkeypatch) -> None:
    settings = get_settings()
    original = (
        settings.notifications_enabled,
        settings.notifications_session,
        settings.notifications_ripping_start,
        settings.notifications_ripping_complete,
        settings.notifications_ripping,
        settings.notifications_transcoding,
        settings.notifications_publishing,
    )
    calls: list[list[str]] = []
    monkeypatch.setattr(notifications.subprocess, "run", lambda args, **kwargs: calls.append(args))
    settings.notifications_enabled = True
    settings.notifications_ripping = True
    settings.notifications_ripping_start = True
    settings.notifications_ripping_complete = True

    try:
        notifications.send_desktop_notification("rip", "Rip started")
        notifications.send_desktop_notification("rip", "Rip failed", "error")
        notifications.send_desktop_notification("rip", "Rip delayed", "warning")
    finally:
        (
            settings.notifications_enabled,
            settings.notifications_session,
            settings.notifications_ripping_start,
            settings.notifications_ripping_complete,
            settings.notifications_ripping,
            settings.notifications_transcoding,
            settings.notifications_publishing,
        ) = original

    assert calls[0][2].endswith("discfoundry-disc.svg")
    assert calls[1][2].endswith("discfoundry-error.svg")
    assert calls[2][2].endswith("discfoundry-warning.svg")


def test_desktop_notification_respects_category_setting(monkeypatch) -> None:
    settings = get_settings()
    original = (settings.notifications_enabled, settings.notifications_session)
    calls: list[list[str]] = []
    monkeypatch.setattr(notifications.subprocess, "run", lambda args, **kwargs: calls.append(args))
    settings.notifications_enabled = True
    settings.notifications_session = False

    try:
        notifications.send_desktop_notification("session", "Session started")
    finally:
        settings.notifications_enabled, settings.notifications_session = original

    assert calls == []


def test_desktop_notification_respects_phase_setting(monkeypatch) -> None:
    settings = get_settings()
    original = (
        settings.notifications_enabled,
        settings.notifications_ripping,
        settings.notifications_ripping_start,
        settings.notifications_ripping_complete,
    )
    calls: list[list[str]] = []
    monkeypatch.setattr(notifications.subprocess, "run", lambda args, **kwargs: calls.append(args))
    settings.notifications_enabled = True
    settings.notifications_ripping = True
    settings.notifications_ripping_start = False
    settings.notifications_ripping_complete = True

    try:
        notifications.send_desktop_notification("rip", "Rip started")
        notifications.send_desktop_notification("rip", "Rip completed")
    finally:
        (
            settings.notifications_enabled,
            settings.notifications_ripping,
            settings.notifications_ripping_start,
            settings.notifications_ripping_complete,
        ) = original

    assert len(calls) == 1
    assert calls[0][-1] == "Rip completed"

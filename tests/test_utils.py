from __future__ import annotations

import subprocess

import pytest

from discfoundry.utils import (
    format_elapsed,
    parse_duration_seconds,
    render_progress_bar,
    safe_filename,
)


def test_format_and_parse_time_helpers() -> None:
    assert format_elapsed(3723) == "1h 02m 03s"
    assert format_elapsed(65) == "1m 05s"
    assert parse_duration_seconds("01:02:03") == 3723
    assert parse_duration_seconds("42:10") == 2530
    assert parse_duration_seconds("invalid") is None


def test_safe_filename_and_progress_bar() -> None:
    assert safe_filename("The Office: Season 1!") == "The_Office_Season_1"
    bar = render_progress_bar(0.5, 10, width=10)
    assert "50.0%" in bar
    assert "ETA" in bar


def test_eject_raises_when_os_command_fails(monkeypatch) -> None:
    monkeypatch.setattr(
        "discfoundry.utils.run_command",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 1, "", "device is busy"
        ),
    )

    with pytest.raises(RuntimeError, match="device is busy"):
        from discfoundry.utils import eject

        eject("/dev/sr1")


def test_eject_toggles_tray(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run_command(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("discfoundry.utils.run_command", fake_run_command)

    from discfoundry.utils import eject

    eject("/dev/sr1")

    assert calls == [["eject", "-T", "/dev/sr1"]]

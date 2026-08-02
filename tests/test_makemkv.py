from __future__ import annotations

import io
import subprocess
import zipfile

import requests

from discfoundry.services.makemkv import (
    MakeMKVService,
    download_latest_keydb,
    is_expired_beta_key_error,
    is_makemkv_key_manual,
    mark_makemkv_key_manual,
    _parse_duration_ms,
    _parse_size_bytes,
)


def test_detects_expired_temporary_key_error() -> None:
    assert is_expired_beta_key_error(
        'MSG:5073,"Your temporary key has expired and was removed."'
    )
    assert not is_expired_beta_key_error("MakeMKV scan failed: disc read error")


def test_manual_key_is_not_replaced_after_expiry(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.conf"
    source_path = tmp_path / ".discfoundry-key-source"
    monkeypatch.setattr("discfoundry.services.makemkv._makemkv_settings_path", lambda: settings_path)
    monkeypatch.setattr("discfoundry.services.makemkv._discfoundry_key_source_path", lambda: source_path)
    mark_makemkv_key_manual()

    assert is_makemkv_key_manual()


def test_parse_duration_and_size() -> None:
    assert _parse_duration_ms("01:02:03") == 3723
    assert _parse_duration_ms("42:10") == 2530
    assert _parse_duration_ms("bad") is None
    assert _parse_size_bytes("4.5 GB") == int(4.5 * 1024**3)
    assert _parse_size_bytes("700 MB") == 700 * 1024**2
    assert _parse_size_bytes("unknown") is None


def test_parse_robot_rip_progress() -> None:
    service = MakeMKVService()

    assert service.parse_progress_line("PRGV:32768,43690,65536") == (43690, 65536)


def test_parse_robot_scan_output() -> None:
    output = '\n'.join([
        'DRV:0,2,999,1,"DISC","HEROES","/dev/sr0"',
        'CINFO:2,0,0,"HEROES"',
        'TINFO:7,8,0,"12"',
        'TINFO:7,9,0,"00:42:10"',
        'TINFO:7,10,0,"3.2 GB"',
        'TINFO:7,24,0,"00007.mpls"',
        'TINFO:7,25,0,"1"',
        'TINFO:7,27,0,"B1_t07.mkv"',
    ])
    service = MakeMKVService()
    result = service._parse_text_scan(
        subprocess.CompletedProcess([], 0, output, ""),
        "Unknown Disc",
        "unknown",
        device="/dev/sr0",
    )

    assert result.disc_title == "HEROES"
    assert len(result.titles) == 1
    assert result.titles[0].id == 7
    assert result.titles[0].duration_seconds == 2530
    assert result.titles[0].size_bytes == int(3.2 * 1024**3)
    assert result.titles[0].playlist == "00007.mpls"


def test_scan_rejects_nonzero_process_result(monkeypatch) -> None:
    service = MakeMKVService()
    monkeypatch.setattr(service, "_run_makemkv", lambda *args, **kwargs: subprocess.CompletedProcess([], 2, "", "failed"))

    try:
        service.scan_titles("/dev/sr0")
    except RuntimeError as exc:
        assert "return code 2" in str(exc)
    else:
        raise AssertionError("scan_titles should reject a failed MakeMKV process")


def test_scan_refreshes_expired_key_and_retries(monkeypatch) -> None:
    service = MakeMKVService()
    results = [
        subprocess.CompletedProcess([], 253, "", "Your temporary key has expired and was removed."),
        subprocess.CompletedProcess([], 0, 'DRV:0,2,999,1,"DISC","VOLUME","/dev/sr0"', ""),
    ]
    refreshed: list[str] = []
    monkeypatch.setattr(service, "_run_makemkv", lambda *args, **kwargs: results.pop(0))
    monkeypatch.setattr("discfoundry.services.makemkv.fetch_latest_beta_key", lambda: "T-new-key")
    monkeypatch.setattr("discfoundry.services.makemkv.set_makemkv_key", refreshed.append)

    result = service.scan_titles("/dev/sr0")

    assert result.disc_title == "VOLUME"
    assert refreshed == ["T-new-key"]


def test_rip_rejects_success_without_output_file(tmp_path, monkeypatch) -> None:
    service = MakeMKVService()
    monkeypatch.setattr(
        service,
        "_run_makemkv",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "", ""),
    )

    result = service.rip_title(1, device="/dev/sr0", output_dir=str(tmp_path))

    assert result["status"] == "failed"
    assert result["output_file"] is None
    assert "without producing" in str(result["error"])


def test_rip_preserves_makemkv_diagnostics(tmp_path, monkeypatch) -> None:
    service = MakeMKVService()
    monkeypatch.setattr(
        service,
        "_run_makemkv",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            [], 2, 'MSG: "disc read failed"', "LIBMKV: read error"
        ),
    )

    result = service.rip_title(1, device="/dev/sr0", output_dir=str(tmp_path))

    assert "LIBMKV: read error" in str(result["error"])
    assert 'MSG: "disc read failed"' in str(result["output_log"])


def test_parse_progress_handles_percentage_and_unknown_line() -> None:
    service = MakeMKVService()

    assert service.parse_progress_line("12% complete") == (12, 100)
    assert service.parse_progress_line("not progress") is None


def test_download_latest_keydb_extracts_to_makemkv_directory(tmp_path, monkeypatch) -> None:
    archive_bytes = io.BytesIO()
    with zipfile.ZipFile(archive_bytes, "w") as archive:
        archive.writestr("keydb.cfg", "key database")

    class Response:
        content = archive_bytes.getvalue()

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: Response())
    monkeypatch.setattr("discfoundry.services.makemkv.Path.home", lambda: tmp_path)

    result = download_latest_keydb()

    assert result == tmp_path / ".MakeMKV" / "KEYDB.cfg"
    assert result.read_text() == "key database"
    assert oct(result.stat().st_mode & 0o777) == "0o600"


def test_eject_delegates_to_makemkv(monkeypatch) -> None:
    service = MakeMKVService()
    calls: list[list[str]] = []
    monkeypatch.setattr(service, "_run_makemkv", lambda args, **kwargs: calls.append(args) or subprocess.CompletedProcess([], 0, "", ""))

    service.eject("/dev/sr1")

    assert calls == [["dev", "scan", "--eject=/dev/sr1"]]

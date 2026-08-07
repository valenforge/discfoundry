from __future__ import annotations

from unittest.mock import Mock, patch

from discfoundry.services.transcode import TranscodeService


def test_transcode_builds_expected_handbrake_command(tmp_path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    service = TranscodeService()
    service.settings.handbrake_dvd_cpu_cores = 1

    process = Mock()
    process.pid = 99999999
    process.returncode = 0
    process.stdout = iter(["Encoding: 50 %\n"])
    process.wait.return_value = None

    def start_process(*args, **kwargs):
        output.write_bytes(b"encoded")
        return process

    with patch.object(service, "_is_complete", return_value=True), \
         patch.object(service, "_media_features", side_effect=[{"chapters": 12, "subtitle_tracks": 3}, {"chapters": 12, "subtitle_tracks": 3}]), \
         patch("discfoundry.services.transcode.subprocess.Popen", side_effect=start_process) as popen, \
         patch("discfoundry.services.transcode.os.sched_setaffinity"):
        result = service.transcode(str(source), str(output))

    command = popen.call_args.args[0]
    assert "--encoder" in command
    assert command[command.index("--encoder") + 1] == "x264"
    assert "--all-audio" in command
    assert "--all-subtitles" in command
    assert "--subtitle-default=none" in command
    assert "--markers" in command
    assert result["status"] == "complete"
    assert result["chapters"] == 12
    assert result["subtitle_tracks"] == 3
    assert not source.exists()


def test_bluray_profile_uses_browser_compatible_encoder(tmp_path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    service = TranscodeService()
    service.settings.handbrake_bluray_cpu_cores = 0

    process = Mock()
    process.returncode = 1
    process.stdout = iter([])
    process.wait.return_value = None

    with patch.object(service, "_is_complete", return_value=True), \
         patch.object(service, "_detect_source_format", return_value="bluray"), \
         patch("discfoundry.services.transcode.subprocess.Popen", return_value=process) as popen:
        service.transcode(str(source), str(output))

    command = popen.call_args.args[0]
    assert command[command.index("--encoder") + 1] == "x264"


def test_transcode_rejects_lost_chapters_or_subtitles(tmp_path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    process = Mock()
    process.pid = 99999999
    process.returncode = 0
    process.stdout = iter([])
    process.wait.return_value = None

    def start_process(*args, **kwargs):
        output.write_bytes(b"encoded")
        return process

    service = TranscodeService()
    service.settings.handbrake_cpu_cores = 0
    with patch.object(service, "_is_complete", return_value=True), \
         patch.object(service, "_media_features", side_effect=[{"chapters": 12, "subtitle_tracks": 3}, {"chapters": 12, "subtitle_tracks": 0}]), \
         patch("discfoundry.services.transcode.subprocess.Popen", side_effect=start_process):
        result = service.transcode(str(source), str(output))

    assert result["status"] == "failed"
    assert "subtitle tracks" in str(result["error"])
    assert source.exists()
    assert not output.exists()


def test_transcode_applies_subtitle_and_chapter_settings(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    process = Mock()
    process.pid = 99999999
    process.returncode = 0
    process.stdout = iter([])
    process.wait.return_value = None
    service = TranscodeService()
    monkeypatch.setattr(service.settings, "handbrake_dvd_cpu_cores", 0)
    monkeypatch.setattr(service.settings, "handbrake_dvd_subtitle_mode", "forced")
    monkeypatch.setattr(service.settings, "handbrake_dvd_subtitle_default", "first")
    monkeypatch.setattr(service.settings, "handbrake_dvd_subtitle_languages", "eng, jpn")
    monkeypatch.setattr(service.settings, "handbrake_dvd_preserve_chapters", False)

    def start_process(*args, **kwargs):
        output.write_bytes(b"encoded")
        return process

    with patch.object(service, "_is_complete", return_value=True), \
         patch.object(service, "_media_features", side_effect=[{"chapters": 12, "subtitle_tracks": 1, "forced_subtitle_tracks": 1}, {"chapters": 0, "subtitle_tracks": 1, "forced_subtitle_tracks": 1}]), \
         patch("discfoundry.services.transcode.subprocess.Popen", side_effect=start_process) as popen:
        result = service.transcode(str(source), str(output))

    command = popen.call_args.args[0]
    assert "--all-subtitles" in command
    assert "--subtitle-forced" in command
    assert command[command.index("--subtitle-lang-list") + 1] == "eng,jpn"
    assert "--subtitle-default=1" in command
    assert "--no-markers" in command
    assert "--markers" not in command
    assert result["status"] == "complete"


def test_transcode_skips_existing_output(tmp_path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    output.write_bytes(b"existing")

    result = TranscodeService().transcode(str(source), str(output))

    assert result["status"] == "complete"
    assert result["skipped"] is True
    assert source.exists()


def test_transcode_rejects_incomplete_input(tmp_path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    service = TranscodeService()

    with patch.object(service, "_is_complete", return_value=False):
        result = service.transcode(str(source), str(output))

    assert result["status"] == "failed"
    assert "incomplete" in str(result["error"])


def test_transcode_reports_handbrake_failure(tmp_path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "output.mkv"
    source.write_bytes(b"source")
    process = Mock()
    process.returncode = 1
    process.stdout = iter(["fatal error\n"])
    process.wait.return_value = None
    service = TranscodeService()
    service.settings.handbrake_dvd_cpu_cores = 0

    with patch.object(service, "_is_complete", return_value=True), \
         patch("discfoundry.services.transcode.subprocess.Popen", return_value=process):
        result = service.transcode(str(source), str(output))

    assert result["status"] == "failed"
    assert "fatal error" in str(result["error"])

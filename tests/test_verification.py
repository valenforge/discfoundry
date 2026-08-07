from __future__ import annotations

from unittest.mock import patch

from discfoundry.services.verification import VerificationService


def test_verification_extracts_media_properties(tmp_path) -> None:
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"media")
    service = VerificationService()
    probe = {
        "format": {"format_name": "matroska", "duration": "123.4"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "profile": "Main 10",
                "width": 1920,
                "height": 1080,
                "field_order": "progressive",
            },
            {"codec_type": "audio", "codec_name": "aac", "channels": 2},
        ],
    }
    with patch.object(service, "_ffprobe", return_value=probe):
        result = service.verify_file(str(media))

    assert result.verified
    assert result.container_format == "matroska"
    assert result.video_codec == "hevc"
    assert result.video_width == 1920
    assert result.audio_channels == 2
    assert result.duration_seconds == 123


def test_verification_rejects_missing_file(tmp_path) -> None:
    result = VerificationService().verify_file(str(tmp_path / "missing.mkv"))

    assert not result.verified
    assert result.error == "File not found"


def test_verification_hashing_is_opt_in(tmp_path) -> None:
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"media")
    probe = {
        "format": {"format_name": "matroska", "duration": "123.4"},
        "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080}],
    }

    service = VerificationService(compute_md5=True)
    with patch.object(service, "_ffprobe", return_value=probe):
        result = service.verify_file(str(media))

    assert result.md5_hash is not None

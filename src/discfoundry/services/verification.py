from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any

from discfoundry.utils import parse_int, run_command

logger = logging.getLogger("discfoundry.verification")


class VerificationResult:
    def __init__(
        self,
        filepath: str,
        *,
        verified: bool,
        container_format: str | None = None,
        video_codec: str | None = None,
        video_profile: str | None = None,
        video_width: int | None = None,
        video_height: int | None = None,
        video_bitrate: int | None = None,
        video_scan_type: str | None = None,
        audio_codec: str | None = None,
        audio_channels: int | None = None,
        audio_bitrate: int | None = None,
        duration_seconds: int | None = None,
        frame_count: int | None = None,
        md5_hash: str | None = None,
        error: str | None = None,
    ) -> None:
        self.filepath = filepath
        self.verified = verified
        self.container_format = container_format
        self.video_codec = video_codec
        self.video_profile = video_profile
        self.video_width = video_width
        self.video_height = video_height
        self.video_bitrate = video_bitrate
        self.video_scan_type = video_scan_type
        self.audio_codec = audio_codec
        self.audio_channels = audio_channels
        self.audio_bitrate = audio_bitrate
        self.duration_seconds = duration_seconds
        self.frame_count = frame_count
        self.md5_hash = md5_hash
        self.error = error
        self.verified_at = datetime.now() if verified else None


class VerificationService:
    def __init__(self, *, compute_md5: bool = False) -> None:
        self.compute_md5 = compute_md5

    def verify_file(self, filepath: str) -> VerificationResult:
        logger.info("Verifying: %s", filepath)

        try:
            from pathlib import Path

            if not Path(filepath).exists():
                return VerificationResult(filepath, verified=False, error="File not found")

            probe = self._ffprobe(filepath)
            md5 = self._compute_md5(filepath) if self.compute_md5 else None

            duration_text = probe.get("format", {}).get("duration")
            try:
                duration = int(float(duration_text)) if duration_text is not None else None
            except (TypeError, ValueError):
                duration = None
            container = probe.get("format", {}).get("format_name")
            streams = probe.get("streams", [])

            video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
            audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

            video_codec = video_stream.get("codec_name") if video_stream else None
            video_profile = video_stream.get("profile") if video_stream else None
            video_width = parse_int(video_stream.get("width")) if video_stream else None
            video_height = parse_int(video_stream.get("height")) if video_stream else None
            video_bitrate = parse_int(video_stream.get("bit_rate")) if video_stream else None
            video_scan_type = video_stream.get("field_order") if video_stream else None
            if video_scan_type in ("progressive", None):
                video_scan_type = "progressive"

            audio_codec = audio_stream.get("codec_name") if audio_stream else None
            audio_channels = parse_int(audio_stream.get("channels")) if audio_stream else None
            audio_bitrate = parse_int(audio_stream.get("bit_rate")) if audio_stream else None

            frame_count = None
            if video_stream:
                frame_count = parse_int(video_stream.get("nb_frames"))

            verified = (
                video_codec is not None
                and video_width is not None
                and video_height is not None
                and duration is not None
                and duration > 0
            )
            error = None if verified else "Missing valid video stream, dimensions, or duration"

            return VerificationResult(
                filepath=filepath,
                verified=verified,
                container_format=container,
                video_codec=video_codec,
                video_profile=video_profile,
                video_width=video_width,
                video_height=video_height,
                video_bitrate=video_bitrate,
                video_scan_type=video_scan_type,
                audio_codec=audio_codec,
                audio_channels=audio_channels,
                audio_bitrate=audio_bitrate,
                duration_seconds=duration,
                frame_count=frame_count,
                md5_hash=md5,
                error=error,
            )

        except Exception as e:
            logger.exception("Verification failed for %s", filepath)
            return VerificationResult(filepath, verified=False, error=str(e))

    def _ffprobe(self, filepath: str) -> dict[str, Any]:
        result = run_command(
            [
                "ffprobe",
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                filepath,
            ],
            capture=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"ffprobe failed: {result.stderr}")
        return json.loads(result.stdout)

    def _compute_md5(self, filepath: str, chunk_size: int = 8192) -> str:
        h = hashlib.md5()
        with open(filepath, "rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()

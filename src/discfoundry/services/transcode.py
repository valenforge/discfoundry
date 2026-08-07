from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from discfoundry.config import get_settings

logger = logging.getLogger("discfoundry.transcode")


class TranscodeService:
    def __init__(self) -> None:
        self.settings = get_settings()

    def transcode(
        self,
        input_file: str,
        output_file: str,
        *,
        preset: str = "",
        quality: int = 0,
        encoder: str = "",
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> dict[str, object]:
        settings = self.settings

        input_path = Path(input_file)
        output_path = Path(output_file)
        if output_path.exists():
            logger.info("Skipping existing transcode output: %s", output_file)
            return {
                "status": "complete",
                "output_file": output_file,
                "elapsed_seconds": 0.0,
                "returncode": 0,
                "skipped": True,
            }

        if not self._is_complete(input_path):
            message = f"Input file is incomplete or unreadable: {input_file}"
            logger.warning(message)
            return {
                "status": "failed",
                "output_file": None,
                "elapsed_seconds": 0.0,
                "returncode": None,
                "error": message,
            }

        Path(output_file).parent.mkdir(parents=True, exist_ok=True)
        source_format = self._detect_source_format(input_path)
        profile_prefix = f"handbrake_{source_format}_"
        preset = preset or getattr(settings, f"{profile_prefix}preset")
        quality = quality or getattr(settings, f"{profile_prefix}quality")
        encoder = encoder or getattr(settings, f"{profile_prefix}encoder")
        cpu_cores = getattr(settings, f"{profile_prefix}cpu_cores")
        preserve_chapters = getattr(settings, f"{profile_prefix}preserve_chapters")
        fail_on_missing_chapters = getattr(settings, f"{profile_prefix}fail_on_missing_chapters")
        subtitle_mode = getattr(settings, f"{profile_prefix}subtitle_mode")
        subtitle_default = getattr(settings, f"{profile_prefix}subtitle_default")
        subtitle_languages = self._subtitle_languages(getattr(settings, f"{profile_prefix}subtitle_languages"))
        input_features = self._media_features(input_path, subtitle_languages)

        cmd = [
            "HandBrakeCLI",
            "-i", input_file,
            "-o", output_file,
            "--encoder", encoder,
            "--quality", str(quality),
            "--encoder-preset", preset,
            "--all-audio",
            "--aencoder", "copy",
        ]
        if subtitle_mode == "all":
            cmd.append("--all-subtitles")
        elif subtitle_mode == "forced":
            cmd.extend(["--all-subtitles", "--subtitle-forced"])
        else:
            cmd.extend(["--subtitle", "none"])
        if subtitle_languages:
            cmd.extend(["--subtitle-lang-list", ",".join(subtitle_languages)])
        if subtitle_mode != "none":
            default_subtitle = "1" if subtitle_default == "first" else "none"
            cmd.append(f"--subtitle-default={default_subtitle}")
        if preserve_chapters:
            cmd.append("--markers")
        else:
            cmd.append("--no-markers")
        cmd.append("--verbose")

        logger.info(
            "Transcoding %s -> %s (preset=%s, q=%d, enc=%s)",
            input_file,
            output_file,
            preset,
            quality,
            encoder,
        )

        start = time.monotonic()

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        if cpu_cores > 0 and hasattr(os, "sched_setaffinity"):
            try:
                available = sorted(os.sched_getaffinity(0))
                core_count = min(cpu_cores, len(available))
                os.sched_setaffinity(proc.pid, set(available[:core_count]))
                logger.info("Limited HandBrake to %d CPU core(s)", core_count)
            except OSError as exc:
                logger.warning("Unable to limit HandBrake CPU cores: %s", exc)

        output_lines: list[str] = []

        assert proc.stdout is not None
        for line in proc.stdout:
            output_lines.append(line)

            progress = self._parse_progress(line)
            if progress is not None and progress_callback:
                current, maximum = progress
                progress_callback(current, maximum)

        proc.wait()
        elapsed = time.monotonic() - start

        if proc.returncode == 0 and Path(output_file).exists():
            output_features = self._media_features(output_path, subtitle_languages)
            chapter_warning = None
            if (
                preserve_chapters
                and output_features.get("chapters", 0) < input_features.get("chapters", 0)
            ):
                chapter_warning = (
                    f"Transcode lost chapter markers: input had {input_features['chapters']}, "
                    f"output has {output_features.get('chapters', 0)}"
                )
            preservation_error = self._preservation_error(
                input_features,
                output_features,
                preserve_chapters=preserve_chapters,
                fail_on_missing_chapters=fail_on_missing_chapters,
                subtitle_mode=subtitle_mode,
            )
            if preservation_error:
                logger.error("Transcode lost media features: %s", preservation_error)
                try:
                    output_path.unlink()
                except OSError as exc:
                    logger.warning("Unable to remove invalid transcode output %s: %s", output_file, exc)
                return {
                    "status": "failed",
                    "output_file": None,
                    "elapsed_seconds": elapsed,
                    "returncode": proc.returncode,
                    "error": preservation_error,
                    "preservation_checked": True,
                }

            try:
                input_path.unlink()
            except OSError as exc:
                logger.warning("Transcode completed but could not delete %s: %s", input_file, exc)
            logger.info(
                "Transcode complete: %s (%.1fs)",
                output_file,
                elapsed,
            )
            return {
                "status": "complete",
                "output_file": output_file,
                "elapsed_seconds": elapsed,
                "returncode": proc.returncode,
                "chapters": output_features["chapters"],
                "subtitle_tracks": output_features["subtitle_tracks"],
                "preservation_checked": bool(input_features),
                "warning": chapter_warning,
            }

        error_msg = "\n".join(output_lines[-20:])
        logger.error(
            "Transcode failed: %s (rc=%d)",
            input_file,
            proc.returncode,
        )
        return {
            "status": "failed",
            "output_file": None,
            "elapsed_seconds": elapsed,
            "returncode": proc.returncode,
            "error": error_msg,
        }

    def _subtitle_languages(self, value: str) -> list[str]:
        return [
            language.strip().lower()
            for language in value.split(",")
            if language.strip()
        ]

    def _detect_source_format(self, path: Path) -> str:
        """Classify source media by video dimensions for profile selection."""
        try:
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode != 0:
                return "dvd"
            data = json.loads(result.stdout)
            video = next(
                stream for stream in data.get("streams", [])
                if isinstance(stream, dict) and stream.get("codec_type") == "video"
            )
            width = int(video.get("width") or 0)
            height = int(video.get("height") or 0)
        except (OSError, TypeError, ValueError, StopIteration, subprocess.TimeoutExpired):
            return "dvd"
        if width >= 3000 or height >= 1600:
            return "uhd"
        if width >= 1200 or height >= 700:
            return "bluray"
        return "dvd"

    def _media_features(self, path: Path, subtitle_languages: list[str] | None = None) -> dict[str, int]:
        """Return chapter and subtitle counts reported by ffprobe."""
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v", "error",
                    "-show_streams",
                    "-show_chapters",
                    "-of", "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, TypeError, subprocess.TimeoutExpired):
            return {}
        if result.returncode != 0:
            return {}
        try:
            data = json.loads(result.stdout)
        except (TypeError, ValueError):
            return {}

        streams = data.get("streams", [])
        chapters = data.get("chapters", [])
        subtitle_streams = [
            stream for stream in streams
            if isinstance(stream, dict) and stream.get("codec_type") == "subtitle"
        ] if isinstance(streams, list) else []
        if subtitle_languages:
            subtitle_streams = [
                stream for stream in subtitle_streams
                if str(stream.get("tags", {}).get("language", "")).lower() in subtitle_languages
            ]
        return {
            "chapters": len(chapters) if isinstance(chapters, list) else 0,
            "subtitle_tracks": len(subtitle_streams),
            "forced_subtitle_tracks": sum(
                1 for stream in subtitle_streams
                if isinstance(stream.get("disposition"), dict)
                and stream["disposition"].get("forced") == 1
            ),
        }

    def _preservation_error(
        self,
        input_features: dict[str, int],
        output_features: dict[str, int],
        *,
        preserve_chapters: bool = True,
        fail_on_missing_chapters: bool = True,
        subtitle_mode: str = "all",
    ) -> str | None:
        if not input_features or not output_features:
            return None
        if (
            fail_on_missing_chapters
            and preserve_chapters
            and output_features.get("chapters", 0) < input_features.get("chapters", 0)
        ):
            return (
                f"Transcode lost chapter markers: input had {input_features['chapters']}, "
                f"output has {output_features.get('chapters', 0)}"
            )
        if subtitle_mode == "none" and output_features.get("subtitle_tracks", 0) > 0:
            return f"Transcode retained subtitles despite subtitle policy: output has {output_features['subtitle_tracks']}"
        if subtitle_mode == "forced":
            expected = input_features.get("forced_subtitle_tracks", 0)
            actual = output_features.get("forced_subtitle_tracks", 0)
            if actual < expected:
                return f"Transcode lost forced subtitle tracks: input had {expected}, output has {actual}"
        elif subtitle_mode == "all" and output_features.get("subtitle_tracks", 0) < input_features.get("subtitle_tracks", 0):
            return (
                f"Transcode lost subtitle tracks: input had {input_features['subtitle_tracks']}, "
                f"output has {output_features.get('subtitle_tracks', 0)}"
            )
        return None

    def _is_complete(self, path: Path) -> bool:
        """Return whether ffprobe can determine the input duration."""
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return False
        try:
            data = json.loads(result.stdout)
            return "duration" in data.get("format", {})
        except (TypeError, ValueError):
            return False

    def _parse_progress(self, line: str) -> tuple[int, int] | None:
        match = re.search(r"Encoding:\s*(\d+\.?\d*)\s*%", line)
        if match:
            pct = float(match.group(1))
            return int(pct * 100), 10000

        match = re.search(r"(\d+\.?\d*)\s*%", line)
        if match:
            pct = float(match.group(1))
            return int(pct * 100), 10000

        return None

    def get_handbrake_presets(self) -> list[str]:
        result = subprocess.run(
            ["HandBrakeCLI", "--preset-list"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        presets = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("+ "):
                presets.append(line[2:])
        return presets

    def estimate_time(
        self,
        input_file: str,
        *,
        preset: str = "",
    ) -> int | None:
        try:
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v", "quiet",
                    "-print_format", "json",
                    "-show_format",
                    input_file,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if probe.returncode != 0:
                return None

            import json
            data = json.loads(probe.stdout)
            duration_str = data.get("format", {}).get("duration")
            if duration_str:
                duration = float(duration_str)
                return int(duration * 15)
            return None

        except Exception:
            return None

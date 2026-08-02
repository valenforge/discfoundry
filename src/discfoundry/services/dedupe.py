from __future__ import annotations

import hashlib
import itertools
import logging
import subprocess
from io import BytesIO
from pathlib import Path

from discfoundry.config import get_settings

logger = logging.getLogger("discfoundry.dedupe")


class DedupeService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self._hashes: dict[str, str] = {}

    def compute_file_hash(self, filepath: str) -> str:
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            while True:
                chunk = f.read(8192)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()

    def compute_frame_hash(self, filepath: str, *, seek_seconds: int = 30) -> str | None:
        try:
            import subprocess

            result = subprocess.run(
                [
                    "ffmpeg",
                    "-ss", str(seek_seconds),
                    "-i", filepath,
                    "-vframes", "1",
                    "-f", "rawvideo",
                    "-pix_fmt", "gray",
                    "pipe:1",
                ],
                capture_output=True,
                timeout=30,
            )
            if result.returncode != 0:
                return None

            return hashlib.md5(result.stdout).hexdigest()

        except Exception:
            logger.debug("Frame hash failed for %s", filepath)
            return None

    def compute_image_hash(self, filepath: str) -> str | None:
        try:
            import imagehash
            from PIL import Image

            img = Image.open(filepath)
            phash = imagehash.phash(img)
            return str(phash)

        except Exception:
            logger.debug("Image hash failed for %s", filepath)
            return None

    def is_duplicate(
        self,
        filepath: str,
        *,
        threshold: float | None = None,
    ) -> tuple[bool, str | None]:
        threshold = self.settings.dedupe_threshold if threshold is None else threshold

        file_hash = self.compute_file_hash(filepath)
        if file_hash in self._hashes:
            return True, self._hashes[file_hash]

        image_hash = self.compute_image_hash(filepath)
        if image_hash:
            self._hashes[filepath] = image_hash
            for existing_path, existing_hash in list(self._hashes.items()):
                if existing_path == filepath:
                    continue
                try:
                    import imagehash

                    h1 = imagehash.hex_to_hash(image_hash)
                    h2 = imagehash.hex_to_hash(existing_hash)
                    if h1 - h2 < threshold:
                        return True, existing_path
                except Exception:
                    continue

        return False, None

    def find_duplicates(
        self,
        directory: str,
        *,
        extensions: tuple[str, ...] = (".mkv", ".mp4", ".avi", ".ts"),
    ) -> list[tuple[str, str]]:
        dirpath = Path(directory)
        if not dirpath.exists():
            return []

        files = [
            f for f in dirpath.iterdir()
            if f.is_file() and f.suffix.lower() in extensions
        ]

        hashes: dict[str, list[str]] = {}
        for f in sorted(files, key=lambda x: x.stat().st_size, reverse=True):
            file_hash = self.compute_file_hash(str(f))
            hashes.setdefault(file_hash, []).append(str(f))

        duplicates = []
        for file_hash, paths in hashes.items():
            if len(paths) > 1:
                for path in paths[1:]:
                    duplicates.append((path, paths[0]))

        return duplicates

    def find_perceptual_duplicates(
        self,
        files: list[str],
        *,
        threshold: float | None = None,
    ) -> list[tuple[str, str]]:
        """Find visually identical videos using sampled perceptual hashes.

        Returns ``(duplicate, keep)`` pairs. Files are never removed here.
        """
        import imagehash
        from PIL import Image

        threshold = self.settings.dedupe_threshold if threshold is None else threshold
        fingerprints: dict[str, list[object]] = {}
        for filepath in files:
            try:
                duration = self._video_duration(filepath)
                if not duration or duration <= 0:
                    continue
                hashes: list[object] = []
                for fraction in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
                    frame = subprocess.run(
                        [
                            "ffmpeg", "-hide_banner", "-loglevel", "fatal",
                            "-ss", str(duration * fraction), "-i", filepath,
                            "-frames:v", "1", "-f", "image2pipe",
                            "-vcodec", "mjpeg", "pipe:1",
                        ],
                        capture_output=True,
                        timeout=120,
                        check=False,
                    )
                    if frame.returncode != 0 or not frame.stdout:
                        raise RuntimeError("frame extraction failed")
                    with Image.open(BytesIO(frame.stdout)) as image:
                        hashes.append(imagehash.phash(image))
                fingerprints[filepath] = hashes
            except Exception:
                logger.warning("Skipping perceptual dedupe for %s", filepath)

        parent = list(range(len(fingerprints)))
        paths = list(fingerprints)

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left: int, right: int) -> None:
            left_root, right_root = find(left), find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        for left, right in itertools.combinations(range(len(paths)), 2):
            distances = [
                int(a - b)  # pyright: ignore[reportOperatorIssue]
                for a, b in zip(fingerprints[paths[left]], fingerprints[paths[right]])
            ]
            if distances and sum(distances) / len(distances) <= threshold:
                union(left, right)

        groups: dict[int, list[int]] = {}
        for index in range(len(paths)):
            groups.setdefault(find(index), []).append(index)

        duplicates: list[tuple[str, str]] = []
        for group in groups.values():
            if len(group) < 2:
                continue
            ordered = sorted(group, key=lambda index: Path(paths[index]).name.lower())
            keep = paths[ordered[0]]
            duplicates.extend((paths[index], keep) for index in ordered[1:])
        return duplicates

    def _video_duration(self, filepath: str) -> float | None:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", filepath],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            return None
        try:
            return float(result.stdout.strip())
        except ValueError:
            return None

    def remove_duplicates(
        self,
        directory: str,
        *,
        dry_run: bool = True,
    ) -> list[tuple[str, str]]:
        duplicates = self.find_duplicates(directory)

        if dry_run:
            for dup, original in duplicates:
                logger.info("Would remove duplicate: %s (keep: %s)", dup, original)
            return duplicates

        for dup, original in duplicates:
            try:
                Path(dup).unlink()
                logger.info("Removed duplicate: %s", dup)
            except Exception:
                logger.exception("Failed to remove %s", dup)

        return duplicates

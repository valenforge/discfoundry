from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import shutil
import statistics
import subprocess
import threading
import time
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select, func

from discfoundry.config import get_settings
from discfoundry.database import (
    DiscSessionRow,
    DriveRow,
    EventRow,
    MediaFileRow,
    RipAttemptRow,
    TitleRow,
    TranscodeJobRow,
    PublishJobRow,
    MetadataMatchRow,
    EpisodeAssignmentRow,
    MediaFingerprintRow,
    ReleaseFingerprintRow,
    async_session,
)
from discfoundry.models import (
    DiscSessionState,
    DriveState as DriveState,
    MetadataMatch as MetadataMatch,
    PipelineEvent as PipelineEvent,
    QueueStatus,
    TitleState,
    TranscodeState,
)
from discfoundry.services.drive_manager import DriveManager as DriveManager, get_drive_manager
from discfoundry.services.makemkv import MakeMKVService
from discfoundry.services.verification import VerificationService
from discfoundry.services.opensubtitles import OpenSubtitlesService
from discfoundry.services.metadata import MetadataService, _clean_disc_title
from discfoundry.services.evidence import score_evidence
from discfoundry.services.tvdb import TVDBService
from discfoundry.services.dedupe import DedupeService
from discfoundry.services.transcode import TranscodeService
from discfoundry.services.publishing import PublishingService
from discfoundry.services.notifications import send_desktop_notification
from discfoundry.services.thediscdb import TheDiscDbService
from discfoundry.llm.service import LLMAdvisoryService
from discfoundry.llm.prompts import PromptCategory

logger = logging.getLogger("discfoundry.coordinator")

def _metadata_auto_accept_threshold() -> float:
    return get_settings().metadata_auto_accept_threshold


def _episode_auto_accept_threshold() -> float:
    return get_settings().episode_auto_accept_threshold


def _llm_recommendation_threshold() -> float:
    return get_settings().llm_recommendation_threshold


def _identification_aggressiveness() -> str:
    value = get_settings().identification_aggressiveness
    return value if value in {"conservative", "balanced", "aggressive"} else "balanced"


def _episode_candidate_limit() -> int:
    return {"conservative": 8, "balanced": 12, "aggressive": 20}[
        _identification_aggressiveness()
    ]

EpisodeRecord = dict[str, Any]
SeasonRecord = dict[str, Any]


def _find_episode_compilation(titles: list[TitleRow]) -> TitleRow | None:
    """Find a single title that appears to contain several TV episodes."""
    timed_titles = [
        title
        for title in titles
        if title.duration_seconds is not None and title.duration_seconds >= 1200
    ]
    if len(timed_titles) >= 3:
        candidate = max(timed_titles, key=lambda title: title.duration_seconds or 0)
        component_durations = [
            title.duration_seconds or 0
            for title in timed_titles
            if title.id != candidate.id
            and title.duration_seconds is not None
            and 900 <= title.duration_seconds <= 5400
        ]
        candidate_duration = candidate.duration_seconds or 0
        if len(component_durations) >= 2:
            # Use bounded subset-sum rather than enumerating every combination.
            # MakeMKV can report many timed extras, making combinations
            # prohibitively expensive on otherwise ordinary discs.
            max_total = math.ceil(candidate_duration / 0.92)
            sums_by_count: list[set[int]] = [{0}] + [set() for _ in range(8)]
            for component_duration in component_durations:
                for count in range(8, 0, -1):
                    for component_total in sums_by_count[count - 1]:
                        total = component_total + component_duration
                        if total <= max_total:
                            sums_by_count[count].add(total)
                if any(
                    abs(candidate_duration - component_total)
                    <= max(180, int(component_total * 0.08))
                    for count in range(2, 9)
                    for component_total in sums_by_count[count]
                ):
                    return candidate

    episode_durations = sorted(
        title.duration_seconds
        for title in titles
        if title.duration_seconds is not None
        and 900 <= title.duration_seconds <= 1800
    )
    if len(episode_durations) < 4:
        return None

    typical_duration = statistics.median(episode_durations)
    candidates = [
        title for title in titles
        if title.duration_seconds is not None
        and title.duration_seconds > typical_duration * 3
    ]
    if not candidates:
        return None

    candidate = max(candidates, key=lambda title: title.duration_seconds or 0)
    duration = candidate.duration_seconds or 0
    episode_count = round(duration / typical_duration)
    expected_duration = episode_count * typical_duration
    tolerance = max(120, typical_duration * 0.12)
    if episode_count >= 3 and abs(duration - expected_duration) <= tolerance:
        return candidate
    return None


_SPECIAL_FEATURE_PATTERNS = (
    ("trailer", re.compile(r"\b(?:official\s+)?trailer\b")),
    ("teaser", re.compile(r"\bteaser\b")),
    ("interview", re.compile(r"\binterviews?\b")),
    ("commentary", re.compile(r"\b(?:audio\s+)?commentary\b")),
    ("behind_the_scenes", re.compile(r"\bbehind\s+the\s+scenes?\b")),
    ("making_of", re.compile(r"\bmaking\s+of\b")),
    ("deleted_scene", re.compile(r"\bdeleted\s+scenes?\b")),
    ("featurette", re.compile(r"\bfeaturette\b")),
    ("music_video", re.compile(r"\bmusic\s+video\b")),
    ("bloopers", re.compile(r"\bbloopers?|outtakes?\b")),
    ("photo_gallery", re.compile(r"\bphoto\s+gallery\b")),
)


def _classify_special_feature(
    title: TitleRow,
    episode_durations: list[int],
) -> tuple[float, dict[str, object]] | None:
    """Return a high-confidence special-feature classification when supported."""
    original_title_name = title.name or ""
    title_name = original_title_name.lower()
    for keyword, pattern in _SPECIAL_FEATURE_PATTERNS:
        if pattern.search(title_name):
            return 0.98, {
                "source": "title_name_keyword",
                "keyword": keyword,
                "title_name": original_title_name,
            }

    duration = title.duration_seconds
    if duration is None or len(episode_durations) < 4:
        return None
    typical_duration = statistics.median(episode_durations)
    if duration <= 900 and duration < typical_duration * 0.4:
        return 0.86, {
            "source": "short_duration_outlier",
            "duration_seconds": duration,
            "episode_runtime_median_seconds": typical_duration,
            "threshold_seconds": min(900, int(typical_duration * 0.4)),
        }
    return None


def _structural_signature(title: TitleRow) -> tuple[str, ...] | None:
    """Return a conservative MakeMKV structure key for duplicate detection."""
    segments = re.sub(r"[^0-9,;:+| -]", "", title.segments or "").strip()
    if segments and title.segment_count:
        return ("segments", str(title.segment_count), segments)
    if title.playlist and title.duration_seconds:
        return ("playlist", title.playlist, str(title.duration_seconds))
    return None


def _structurally_duplicate(left: TitleRow, right: TitleRow) -> bool:
    left_signature = _structural_signature(left)
    right_signature = _structural_signature(right)
    if not left_signature or left_signature != right_signature:
        return False
    left_track = _parse_track_index(left.name)
    right_track = _parse_track_index(right.name)
    if left_track is not None and right_track is not None and left_track != right_track:
        return False
    if not left.duration_seconds or not right.duration_seconds:
        return False
    duration_tolerance = max(
        3,
        int(max(left.duration_seconds, right.duration_seconds) * 0.02),
    )
    if abs(left.duration_seconds - right.duration_seconds) > duration_tolerance:
        return False
    if left.size_bytes and right.size_bytes:
        size_tolerance = max(
            1024 * 1024,
            int(max(left.size_bytes, right.size_bytes) * 0.03),
        )
        if abs(left.size_bytes - right.size_bytes) > size_tolerance:
            return False
    return True


def _release_assignment_keys(assignments: str) -> set[tuple[int, int]]:
    """Expand persisted release assignments into season/episode keys."""
    try:
        values = json.loads(assignments)
    except (TypeError, ValueError, json.JSONDecodeError):
        return set()
    if not isinstance(values, list):
        return set()
    keys: set[tuple[int, int]] = set()
    for value in values:
        if not isinstance(value, dict):
            continue
        try:
            season = int(value["season"])
            episode = int(value["episode"])
            episode_end = int(value.get("episode_end", episode))
        except (KeyError, TypeError, ValueError):
            continue
        keys.update((season, number) for number in range(episode, episode_end + 1))
    return keys


def _infer_episode_assignments(
    titles: list[TitleRow],
    seasons: list[SeasonRecord],
    used_episodes: set[tuple[int, int]] | None = None,
    season_hint: int | None = None,
    preferred_episode: int | None = None,
    episode_hints: dict[int, tuple[int, int]] | None = None,
    required_episode: int | None = None,
) -> list[dict[str, Any]] | None:
    """Score contiguous TMDB blocks, including two-episode title files."""
    if not titles or any(title.duration_seconds is None for title in titles):
        return None

    used_episodes = used_episodes or set()
    episode_hints = episode_hints or {}
    candidates: list[tuple[float, list[dict[str, Any]]]] = []
    for season_data in seasons:
        season_number = int(season_data.get("season_number", 0))
        if season_hint is not None and season_number != season_hint:
            continue
        episodes = [
            episode
            for episode in season_data.get("episodes", [])
            if int(episode.get("episode_number", 0)) > 0
            and episode.get("runtime")
        ]
        options: list[list[tuple[int, int, float]]] = []
        for title in titles:
            title_options: list[tuple[int, int, float]] = []
            duration = title.duration_seconds or 0
            source_name = (title.name or "").strip()
            filename_name = Path(title.filename).stem if title.filename else ""
            filename_episode_hint = _parse_episode_hint(filename_name)
            for start in range(len(episodes)):
                for span in (1, 2):
                    if episode_hints.get(title.id) and span != 1:
                        continue
                    block = episodes[start : start + span]
                    if len(block) != span:
                        continue
                    episode_numbers = [int(item["episode_number"]) for item in block]
                    if any(
                        (season_number, number) in used_episodes
                        for number in episode_numbers
                    ):
                        continue
                    expected = sum(int(item["runtime"]) * 60 for item in block)
                    difference = abs(duration - expected)
                    explicit_hint = bool(
                        _parse_episode_hint(source_name)
                        or filename_episode_hint
                        or episode_hints.get(title.id)
                    )
                    if difference > _episode_runtime_tolerance(expected, explicit_hint):
                        continue
                    runtime_score = 1.0 - min(
                        1.0,
                        difference / _episode_runtime_tolerance(expected, explicit_hint),
                    )
                    evidence_score = runtime_score
                    episode_name = " ".join(
                        str(item.get("name") or "") for item in block
                    ).strip()
                    if source_name and episode_name and not re.fullmatch(
                        r"(?:title|track|episode|playlist)[ _-]?\d+",
                        source_name,
                        re.IGNORECASE,
                    ):
                        title_score = max(
                            evidence_score,
                            SequenceMatcher(
                                None,
                                _normalize_match_text(source_name),
                                _normalize_match_text(episode_name),
                            ).ratio(),
                        )
                        evidence_score = title_score
                    episode_hint = _parse_episode_hint(source_name) or filename_episode_hint
                    if episode_hint:
                        evidence_score = (
                            1.0
                            if episode_hint[1] == episode_numbers[0]
                            else 0.0
                        )
                    content_hint = episode_hints.get(title.id)
                    if content_hint:
                        if content_hint != (season_number, episode_numbers[0]):
                            continue
                        evidence_score = 1.0
                    title_options.append((start, start + span, evidence_score))
            options.append(title_options)

        def visit(
            title_index: int,
            next_start: int,
            selected: list[tuple[int, int, float]],
        ) -> None:
            if title_index == len(titles):
                average_score = sum(item[2] for item in selected) / len(selected)
                first_episode = int(episodes[selected[0][0]]["episode_number"])
                continuity_match = (
                    preferred_episode is not None
                    and first_episode == preferred_episode
                )
                weighted_score = score_evidence(
                    {
                        "runtime_match": average_score,
                        "continuity": 1.0 if continuity_match else 0.0,
                        "context_agreement": 1.0 if season_hint is not None else 0.0,
                    },
                    weights={
                        "runtime_match": 0.70,
                        "continuity": 0.15,
                        "context_agreement": 0.15,
                    },
                ).score
                assignments = []
                for title, (start, end, _) in zip(titles, selected):
                    episode_numbers = [
                        int(item["episode_number"])
                        for item in episodes[start:end]
                    ]
                    assignments.append({
                        "title_id": title.id,
                        "season": season_number,
                        "episode": episode_numbers[0],
                        "episode_end": episode_numbers[-1],
                        "episodes": episode_numbers,
                        "confidence": min(0.99, 0.80 + weighted_score * 0.20),
                        "evidence": {
                            "runtime": round(average_score, 4),
                            "weighted_score": round(weighted_score, 4),
                            "title_order": 1.0,
                            "continuity": 1.0 if continuity_match else 0.0,
                            "season_hint": 1.0 if season_hint is not None else 0.0,
                            "episode_hint": 1.0 if title.id in episode_hints else 0.0,
                        },
                    })
                candidate_cost = 1.0 - average_score
                if continuity_match:
                    candidate_cost -= 0.10
                candidates.append((candidate_cost, assignments))
                return
            for option in options[title_index]:
                if episode_hints:
                    selected_keys = {
                        (season_number, int(episodes[item[0]]["episode_number"]))
                        for item in selected
                    }
                    option_keys = {
                        (season_number, int(episodes[index]["episode_number"]))
                        for index in range(option[0], option[1])
                    }
                    if selected_keys.intersection(option_keys):
                        continue
                    visit(title_index + 1, next_start, [*selected, option])
                elif option[0] == next_start:
                    visit(title_index + 1, option[1], [*selected, option])

        start_indexes = list(range(1 if episode_hints else len(episodes)))
        if required_episode is not None:
            start_indexes = [
                index
                for index in range(len(episodes))
                if int(episodes[index]["episode_number"]) == required_episode
            ]
        for start in start_indexes:
            visit(0, start, [])

    if not candidates:
        return None
    candidates.sort(key=lambda candidate: candidate[0])
    best = candidates[0]
    if len(candidates) > 1:
        gap = candidates[1][0] - best[0]
        if gap == 0 or (gap < 0.08 and best[0] > 0.03):
            return None
    return best[1]


def _normalize_match_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _parse_episode_hint(value: str) -> tuple[int | None, int] | None:
    match = re.search(r"(?:^|[^A-Za-z0-9])S(\d{1,2})E(\d{1,3})(?!\d)", value, re.IGNORECASE)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _episode_runtime_tolerance(expected_seconds: int, explicit_hint: bool = False) -> int:
    """Use tighter runtime matching unless independent media evidence exists."""
    ratios = {
        "conservative": (0.25, 0.15),
        "balanced": (0.35, 0.20),
        "aggressive": (0.45, 0.30),
    }
    explicit_ratio, default_ratio = ratios[_identification_aggressiveness()]
    ratio = explicit_ratio if explicit_hint else default_ratio
    return max(90, int(expected_seconds * ratio))


def _parse_season_hint(values: list[str]) -> int | None:
    ordinal_seasons = {
        "first": 1,
        "second": 2,
        "third": 3,
        "fourth": 4,
        "fifth": 5,
        "sixth": 6,
        "seventh": 7,
        "eighth": 8,
        "ninth": 9,
        "tenth": 10,
        "eleventh": 11,
        "twelfth": 12,
        "thirteenth": 13,
        "fourteenth": 14,
        "fifteenth": 15,
        "sixteenth": 16,
        "seventeenth": 17,
        "eighteenth": 18,
        "nineteenth": 19,
        "twentieth": 20,
    }
    for value in values:
        match = re.search(
            r"(?:^|[^A-Za-z0-9])S(?:EASON)?[_ -]*(\d{1,2})(?!\d)",
            value,
            re.IGNORECASE,
        )
        if match:
            return int(match.group(1))
        ordinal = re.search(
            r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
            r"eleventh|twelfth|thirteenth|fourteenth|fifteenth|sixteenth|"
            r"seventeenth|eighteenth|nineteenth|twentieth)\s+season\b|"
            r"\bseason\s+(first|second|third|fourth|fifth|sixth|seventh|eighth|"
            r"ninth|tenth|eleventh|twelfth|thirteenth|fourteenth|fifteenth|"
            r"sixteenth|seventeenth|eighteenth|nineteenth|twentieth)\b",
            value,
            re.IGNORECASE,
        )
        if ordinal:
            return ordinal_seasons[(ordinal.group(1) or ordinal.group(2)).casefold()]
    return None


def _parse_disc_hint(values: list[str]) -> int | None:
    for value in values:
        match = re.search(
            r"(?:^|[^A-Za-z0-9])D(?:ISC)?[_ -]*(\d{1,2})(?!\d)",
            value,
            re.IGNORECASE,
        )
        if match:
            return int(match.group(1))
    return None


def _parse_track_index(value: str | None) -> int | None:
    """Parse MakeMKV labels such as B5_t00 or A1_01 into track order."""
    if not value:
        return None
    match = re.search(r"(?:^|[_ -])[A-Z]\d+[_ -]*T?(\d+)$", value.strip(), re.IGNORECASE)
    return int(match.group(1)) if match else None


def _title_order_key(title: TitleRow) -> tuple[int, int]:
    track_index = _parse_track_index(title.name)
    if track_index is not None:
        return (0, track_index)
    source_id = title.source_title_id if title.source_title_id is not None else title.id
    return (1, -source_id)


def _title_info_order_key(title: Any) -> tuple[int, int]:
    track_index = _parse_track_index(getattr(title, "name", None))
    if track_index is not None:
        return (0, track_index)
    return (1, -int(getattr(title, "id", 0)))


def _normalize_clock(value: str) -> str:
    match = re.fullmatch(
        r"(\d{1,2})(?::(\d{2}))?\s*([AP])\.?M\.?",
        value.strip().upper(),
    )
    if not match:
        return ""
    hour = int(match.group(1)) % 12
    if match.group(3) == "P":
        hour += 12
    return f"{hour:02d}:{int(match.group(2) or 0):02d}"


def _extract_clock_ranges(text: str) -> set[tuple[str, str]]:
    clock = r"\d{1,2}(?::\d{2})?\s*[AP]\.?M\.?"
    ranges = re.findall(
        rf"({clock})\s*(?:AND|TO|-)\s*({clock})",
        re.sub(r"\s+", " ", text.upper()),
        re.IGNORECASE,
    )
    return {
        (start, end)
        for start, end in (
            (_normalize_clock(start), _normalize_clock(end))
            for start, end in ranges
        )
        if start and end
    }


def _extract_subtitle_evidence(
    titles: list[TitleRow],
) -> dict[int, tuple[str, set[tuple[str, str]]]]:
    """Extract bounded text and explicit time-card ranges from subtitle streams."""
    evidence: dict[int, tuple[str, set[tuple[str, str]]]] = {}
    for title in titles:
        if not title.output_file:
            continue
        try:
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-select_streams", "s",
                    "-show_entries", "stream=index,codec_name:stream_tags=language",
                    "-of", "json", title.output_file,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            streams = json.loads(probe.stdout).get("streams", [])
            subtitle_indexes = sorted(
                (
                    int(stream["index"]),
                    str(stream.get("tags", {}).get("language", "und")).casefold(),
                )
                for stream in streams
                if stream.get("codec_name") in {"subrip", "ass", "ssa"}
            )
            subtitle_indexes.sort(
                key=lambda item: (
                    0 if item[1] in {"eng", "en", "en-us", "en-gb"} else
                    1 if item[1] in {"und", "unk"} else 2,
                    item[0],
                )
            )
            stream_texts: list[str] = []
            stream_ranges: set[tuple[str, str]] = set()
            for stream_index, _language in subtitle_indexes:
                stream_chunks: list[str] = []
                for start, duration in _subtitle_windows(title.duration_seconds):
                    extracted = subprocess.run(
                        [
                            "ffmpeg", "-v", "error", "-ss", str(start),
                            "-i", title.output_file, "-map", f"0:{stream_index}",
                            "-t", str(duration), "-f", "srt", "pipe:1",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                    ranges = _extract_clock_ranges(extracted.stdout)
                    text = extracted.stdout[:6000].strip()
                    if text:
                        stream_chunks.append(text)
                        stream_ranges.update(ranges)
                if stream_chunks:
                    stream_texts.append("\n".join(stream_chunks))
                if len(stream_texts) >= 3:
                    break
            if stream_texts:
                evidence[title.id] = (_dedupe_subtitle_text(stream_texts)[:16000], stream_ranges)
        except (FileNotFoundError, OSError, subprocess.SubprocessError, ValueError, TypeError):
            continue
    return evidence


def _subtitle_lines(text: str) -> list[str]:
    """Return readable subtitle lines without SRT timestamps or markup."""
    lines: list[str] = []
    for line in text.splitlines():
        cleaned = re.sub(r"<[^>]+>|\{[^}]+\}", " ", line)
        cleaned = re.sub(
            r"^\s*(?:\d{1,2}:)?\d{2}:\d{2}[,.]\d{3}\s*-->.*$",
            "",
            cleaned,
        )
        cleaned = re.sub(r"^\s*\d+\s*$", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned and not re.fullmatch(r"[-♪…]+", cleaned):
            lines.append(cleaned)
    return lines


def _subtitle_windows(duration_seconds: int | None) -> list[tuple[int, int]]:
    """Return bounded start/middle/end windows for subtitle evidence."""
    if not duration_seconds or duration_seconds <= 600:
        return [(0, 300)]
    window = 180 if duration_seconds >= 1800 else 120
    starts = {
        0,
        max(0, duration_seconds // 2 - window // 2),
        max(0, duration_seconds - window),
    }
    return [(start, window) for start in sorted(starts)]


def _dedupe_subtitle_text(chunks: list[str]) -> str:
    seen: set[str] = set()
    unique: list[str] = []
    for chunk in chunks:
        key = re.sub(r"\s+", " ", chunk).strip().casefold()
        if key and key not in seen:
            seen.add(key)
            unique.append(chunk)
    return "\n".join(unique)


def _subtitle_title_score(line: str, episode_name: str) -> float:
    left = _normalize_match_text(line)
    right = _normalize_match_text(episode_name)
    if len(right) < 5 or len(left) < 5:
        return 0.0
    if left == right or right in left:
        return 1.0
    if len(right) < 8:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _map_subtitle_text_hints(
    subtitle_evidence: dict[int, tuple[str, set[tuple[str, str]]]],
    seasons: list[SeasonRecord],
) -> dict[int, tuple[int, int]]:
    """Map explicit subtitle title cards to unique TMDB episodes."""
    mapped: dict[int, tuple[int, int]] = {}
    episode_names = [
        (
            int(season.get("season_number", 0)),
            int(episode.get("episode_number", 0)),
            str(episode.get("name") or ""),
        )
        for season in seasons
        for episode in season.get("episodes", [])
        if int(episode.get("episode_number", 0)) > 0
        and episode.get("name")
    ]
    for title_id, (text, _ranges) in subtitle_evidence.items():
        matches: list[tuple[float, tuple[int, int]]] = []
        for line in _subtitle_lines(text):
            for season, episode, name in episode_names:
                score = _subtitle_title_score(line, name)
                if score >= 0.88:
                    matches.append((score, (season, episode)))
        if matches:
            best_score = max(score for score, _ in matches)
            best = {
                match for score, match in matches if score >= best_score - 0.03
            }
            if len(best) == 1:
                mapped[title_id] = best.pop()
    return mapped


def _extract_on_screen_ocr_evidence(
    titles: list[TitleRow],
) -> dict[int, str]:
    """Sample early frames and read optional on-screen episode title cards."""
    if not shutil.which("ffmpeg") or not shutil.which("tesseract"):
        return {}
    evidence: dict[int, str] = {}
    for title in titles:
        if not title.output_file:
            continue
        samples: list[str] = []
        try:
            for seconds in _ocr_sample_times(title.duration_seconds):
                frame = subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-ss", str(seconds),
                        "-i", title.output_file, "-frames:v", "1",
                        "-f", "image2pipe", "-vcodec", "png", "pipe:1",
                    ],
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                if not frame.stdout:
                    continue
                ocr = subprocess.run(
                    ["tesseract", "stdin", "stdout", "--psm", "6"],
                    input=frame.stdout,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                text = ocr.stdout.decode("utf-8", errors="ignore")
                text = re.sub(r"\s+", " ", text).strip()
                if text and text not in samples:
                    samples.append(text)
            if samples:
                evidence[title.id] = " | ".join(samples)
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            continue
    return evidence


def _map_ocr_title_hints(
    ocr_evidence: dict[int, str],
    seasons: list[SeasonRecord],
) -> dict[int, tuple[int, int]]:
    return _map_subtitle_text_hints(
        {title_id: (text, set()) for title_id, text in ocr_evidence.items()},
        seasons,
    )


def _ocr_sample_times(duration_seconds: int | None) -> list[int]:
    """Sample title-card candidates across the full title, with a fixed cap."""
    if not duration_seconds or duration_seconds <= 120:
        return [15, 30, 45, 60, 90]
    points = (0.08, 0.18, 0.35, 0.55, 0.75, 0.92)
    return sorted({max(5, int(duration_seconds * point)) for point in points})


def _extract_subtitle_clock_hints(titles: list[TitleRow]) -> dict[int, set[tuple[str, str]]]:
    return {
        title_id: ranges
        for title_id, (_, ranges) in _extract_subtitle_evidence(titles).items()
        if ranges
    }


def _map_subtitle_hints(
    clock_hints: dict[int, set[tuple[str, str]]],
    seasons: list[SeasonRecord],
) -> dict[int, tuple[int, int]]:
    episode_ranges: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for season in seasons:
        season_number = int(season.get("season_number", 0))
        for episode in season.get("episodes", []):
            episode_range = _extract_clock_ranges(str(episode.get("name") or ""))
            for clock_range in episode_range:
                episode_ranges.setdefault(clock_range, []).append(
                    (season_number, int(episode["episode_number"]))
                )

    mapped: dict[int, tuple[int, int]] = {}
    for title_id, ranges in clock_hints.items():
        matches = {
            match
            for clock_range in ranges
            for match in episode_ranges.get(clock_range, [])
        }
        if len(matches) == 1:
            mapped[title_id] = matches.pop()
    return mapped


def _safe_directory_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\- ]+", "", value).strip()


def _release_fingerprint(session: DiscSessionRow, titles: list[TitleRow]) -> str:
    parts = [session.volume_id or "", session.volume_label or "", session.disc_title or ""]
    parts.extend(
        f"{title.source_title_id}:{title.duration_seconds}:{title.size_bytes}:{title.name or ''}"
        for title in sorted(titles, key=lambda item: item.source_title_id or item.id)
    )
    return hashlib.sha256("|".join(parts).casefold().encode()).hexdigest()


def _disc_fingerprint(scan_result: Any) -> str:
    """Build an identity from scan metadata, without requiring media files."""
    parts = [str(scan_result.volume_id or ""), str(scan_result.disc_title or "")]
    parts.extend(
        ":".join(str(value or "") for value in (
            title.id,
            title.duration_seconds,
            title.size_bytes,
            title.chapters,
            title.playlist,
            title.segment_count,
            title.segments,
        ))
        for title in sorted(scan_result.titles, key=lambda item: item.id)
    )
    return hashlib.sha256("|".join(parts).casefold().encode()).hexdigest()


def _title_content_fingerprint(title: TitleRow) -> str:
    """Fingerprint source title structure, independent of output filename."""
    parts = (
        title.duration_seconds,
        title.size_bytes,
        title.chapters,
        title.playlist,
        title.segment_count,
        title.segments,
    )
    value = "title|" + "|".join(str(item or "") for item in parts)
    return hashlib.sha256(value.casefold().encode()).hexdigest()


def _media_fingerprint(
    title: TitleRow,
    kind: str,
    *,
    tmdb_id: int | None = None,
    season: int | None = None,
    episode: int | None = None,
) -> str:
    parts = [_title_content_fingerprint(title), kind]
    if kind == "episode":
        parts.extend((str(tmdb_id or ""), str(season or ""), str(episode or "")))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


class ApplicationCoordinator:
    drive_manager: DriveManager
    makemkv: MakeMKVService
    verification: VerificationService
    metadata: MetadataService
    tvdb: TVDBService
    thediscdb: TheDiscDbService
    dedupe: DedupeService
    transcode: TranscodeService
    publishing: PublishingService
    advisory: LLMAdvisoryService
    _running: bool
    _background_tasks: list[asyncio.Task[None]]
    _aborted_sessions: set[str]
    _rip_locks: dict[str, asyncio.Lock]
    _publish_refresh_locks: dict[str, asyncio.Lock]
    _operation_progress: dict[int, dict[str, object]]
    _progress_lock: threading.Lock
    _transcode_semaphore: asyncio.Semaphore | None
    _transcode_loop: asyncio.AbstractEventLoop | None

    def __init__(self) -> None:
        self.drive_manager = get_drive_manager()
        self.makemkv = MakeMKVService()
        self.verification = VerificationService(compute_md5=get_settings().verification_hash)
        self.metadata = MetadataService()
        self.tvdb = TVDBService()
        self.thediscdb = TheDiscDbService()
        self.dedupe = DedupeService()
        self.transcode = TranscodeService()
        self.publishing = PublishingService()
        self.advisory = LLMAdvisoryService()
        self._running = False
        self._background_tasks = []
        self._aborted_sessions = set()
        self._rip_locks = {}
        self._publish_refresh_locks = {}
        self._operation_progress = {}
        self._progress_lock = threading.Lock()
        self._transcode_limit = max(1, get_settings().transcode_max_concurrent)
        self._transcode_semaphore = None
        self._transcode_loop = None

    async def _record_media_fingerprints(self, session_id: str) -> None:
        """Persist confirmed disc, movie, and episode identities for reuse."""
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            if not session:
                return
            title_result = await db.execute(
                select(TitleRow).where(TitleRow.session_id == session_id)
            )
            titles = list(title_result.scalars())
            titles.sort(key=_title_order_key)
            metadata_result = await db.execute(
                select(MetadataMatchRow).where(
                    MetadataMatchRow.title_id.in_([title.id for title in titles])
                )
            ) if titles else None
            metadata_by_title = {
                item.title_id: item
                for item in (metadata_result.scalars() if metadata_result else [])
            }

            records: list[dict[str, object]] = []
            if session.disc_fingerprint:
                records.append({
                    "fingerprint": session.disc_fingerprint,
                    "kind": "disc",
                    "session_id": session.id,
                    "tmdb_id": session.tmdb_id,
                    "media_type": session.media_type,
                    "title": session.disc_title,
                })
            for title in titles:
                metadata = metadata_by_title.get(title.id)
                if not metadata or not metadata.tmdb_id:
                    continue
                if metadata.show_name and metadata.season is not None and metadata.episode is not None:
                    kind = "episode"
                    fingerprint = _media_fingerprint(
                        title,
                        kind,
                        tmdb_id=metadata.tmdb_id,
                        season=metadata.season,
                        episode=metadata.episode,
                    )
                    display_title = metadata.show_name
                elif metadata.movie_title:
                    kind = "movie"
                    fingerprint = _media_fingerprint(
                        title, kind, tmdb_id=metadata.tmdb_id
                    )
                    display_title = metadata.movie_title
                else:
                    continue
                records.append({
                    "fingerprint": fingerprint,
                    "kind": kind,
                    "content_fingerprint": _title_content_fingerprint(title),
                    "session_id": session.id,
                    "title_id": title.id,
                    "tmdb_id": metadata.tmdb_id,
                    "imdb_id": metadata.imdb_id,
                    "media_type": "tv" if metadata.show_name else "movie",
                    "title": display_title,
                    "year": metadata.year,
                    "season": metadata.season,
                    "episode": metadata.episode,
                    "episode_end": metadata.episode_end,
                    "confidence": metadata.confidence,
                    "confirmed": metadata.confirmed,
                    "evidence_json": metadata.evidence_json,
                })

            for values in records:
                result = await db.execute(
                    select(MediaFingerprintRow).where(
                        MediaFingerprintRow.fingerprint == values["fingerprint"]
                    )
                )
                row = result.scalar_one_or_none()
                if row:
                    for key, value in values.items():
                        if key == "confirmed":
                            value = row.confirmed or bool(value)
                        setattr(row, key, value)
                else:
                    db.add(MediaFingerprintRow(**values))
            await db.commit()

    def _set_operation_progress(
        self,
        title_id: int,
        operation: str,
        current: int,
        maximum: int,
        *,
        started_at: float | None = None,
        status: str = "active",
    ) -> None:
        maximum = max(maximum, 1)
        current = max(0, min(current, maximum))
        with self._progress_lock:
            progress = self._operation_progress.get(title_id)
            existing_started = progress.get("started_at") if progress else None
            started = (
                started_at
                or float(existing_started)
                if isinstance(existing_started, (int, float))
                and progress
                and progress.get("operation") == operation
                else started_at or time.monotonic()
            )
            elapsed = time.monotonic() - started
            eta = None
            if current > 0 and current < maximum:
                eta = int(max(0, elapsed * (maximum - current) / current))
            self._operation_progress[title_id] = {
                "operation": operation,
                "current": current,
                "maximum": maximum,
                "percent": round(current / maximum * 100, 1),
                "eta_seconds": eta,
                "started_at": started,
                "status": status,
            }

    def get_title_progress(self, title_id: int) -> dict[str, object] | None:
        with self._progress_lock:
            progress = self._operation_progress.get(title_id)
            return dict(progress) if progress else None

    def set_transcode_concurrency(self, maximum: int) -> None:
        """Apply a new limit without interrupting active encodes."""
        maximum = max(1, maximum)
        semaphore = self._transcode_semaphore
        active = max(0, self._transcode_limit - semaphore._value) if semaphore else 0
        self._transcode_limit = maximum
        if semaphore is None:
            return
        available = max(0, maximum - active)
        semaphore._value = 0
        for _ in range(available):
            semaphore.release()

    def _get_transcode_semaphore(self) -> asyncio.Semaphore:
        """Return a semaphore bound to the currently running event loop."""
        loop = asyncio.get_running_loop()
        if self._transcode_semaphore is None or self._transcode_loop is not loop:
            self._transcode_loop = loop
            self._transcode_semaphore = asyncio.Semaphore(self._transcode_limit)
        return self._transcode_semaphore

    async def initialize(self) -> None:
        from discfoundry.database import init_db
        await init_db()
        self.drive_manager.discover_drives()
        await self._restore_drive_sessions()
        await self.recover_interrupted_work()
        logger.info("Coordinator initialized")

    async def _restore_drive_sessions(self) -> None:
        active_states = {
            DiscSessionState.SCANNING.value,
            DiscSessionState.RIPPING.value,
            DiscSessionState.VERIFYING.value,
            DiscSessionState.IDENTIFYING.value,
            DiscSessionState.TRANSCODING.value,
            DiscSessionState.PUBLISHING.value,
        }
        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.state.in_(active_states))
            )
            sessions = list(result.scalars())

        for session in sessions:
            restored = self.drive_manager.restore_session(
                session.id,
                session.drive_device or "",
                session.volume_label,
                session.state,
            )
            if not restored:
                logger.warning(
                    "Unable to restore session %s on missing drive %s",
                    session.id,
                    session.drive_device,
                )

    async def recover_interrupted_work(self) -> None:
        """Requeue operations that were interrupted by an application shutdown."""
        recovery: list[tuple[str, int, str]] = []
        scans: list[str] = []
        resume_rip_sessions: set[str] = set()
        resume_transcode_sessions: set[str] = set()
        partial_paths: list[str] = []
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(
                    DiscSessionRow.state == DiscSessionState.SCANNING.value
                )
            )
            scans = [session.id for session in session_result.scalars() if session.drive_device]
            rip_session_result = await db.execute(
                select(DiscSessionRow).where(
                    DiscSessionRow.state == DiscSessionState.RIPPING.value
                )
            )
            resume_rip_sessions = {
                session.id for session in rip_session_result.scalars()
            }
            transcode_session_result = await db.execute(
                select(DiscSessionRow).where(
                    DiscSessionRow.state == DiscSessionState.TRANSCODING.value
                )
            )
            resume_transcode_sessions = {
                session.id for session in transcode_session_result.scalars()
            }

            title_result = await db.execute(
                select(TitleRow).where(
                    TitleRow.state.in_([
                        TitleState.QUEUED.value,
                        TitleState.RIPPING.value,
                        TitleState.VERIFYING.value,
                        TitleState.IDENTIFYING.value,
                        TitleState.TRANSCODING.value,
                        TitleState.PUBLISHING.value,
                    ])
                )
            )
            titles = list(title_result.scalars())
            title_ids = [title.id for title in titles]
            transcode_jobs: dict[int, TranscodeJobRow] = {}
            publish_jobs: dict[int, PublishJobRow] = {}
            if title_ids:
                transcode_result = await db.execute(
                    select(TranscodeJobRow).where(TranscodeJobRow.title_id.in_(title_ids))
                )
                transcode_jobs = {
                    job.title_id: job for job in transcode_result.scalars()
                }
                publish_result = await db.execute(
                    select(PublishJobRow).where(PublishJobRow.title_id.in_(title_ids))
                )
                publish_jobs = {
                    job.title_id: job for job in publish_result.scalars()
                }

            for title in titles:
                if title.session_id in scans:
                    continue
                if title.state in {TitleState.QUEUED.value, TitleState.RIPPING.value}:
                    title.state = TitleState.PENDING.value
                    if title.session_id not in resume_rip_sessions:
                        recovery.append(("rip", title.id, title.session_id))
                elif title.state == TitleState.VERIFYING.value:
                    title.state = TitleState.RIPPED.value
                    recovery.append(("verify", title.id, title.session_id))
                elif title.state == TitleState.IDENTIFYING.value:
                    title.state = TitleState.VERIFIED.value
                    recovery.append(("identify", title.id, title.session_id))
                elif title.state == TitleState.TRANSCODING.value:
                    job = transcode_jobs.get(title.id)
                    if job and job.output_file:
                        partial_paths.append(job.output_file)
                    if job:
                        await db.delete(job)
                    title.state = TitleState.IDENTIFIED.value
                    if title.session_id not in resume_transcode_sessions:
                        recovery.append(("transcode", title.id, title.session_id))
                elif title.state == TitleState.PUBLISHING.value:
                    job = publish_jobs.get(title.id)
                    if job and job.target_path:
                        partial_paths.append(job.target_path)
                    if job:
                        await db.delete(job)
                    title.state = TitleState.TRANSCODED.value
                    recovery.append(("publish", title.id, title.session_id))
            await db.commit()

        for path in partial_paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                logger.warning("Unable to remove interrupted output %s", path)

        for session_id in scans:
            self._background_tasks.append(asyncio.create_task(self.scan_disc(session_id)))
        for session_id in resume_rip_sessions:
            if session_id not in scans:
                self._background_tasks.append(asyncio.create_task(self._automate_rip(session_id)))
        for session_id in resume_transcode_sessions:
            if session_id not in scans:
                self._background_tasks.append(asyncio.create_task(self._resume_transcode_session(session_id)))
        for operation, title_id, session_id in recovery:
            if operation == "rip":
                task = self.rip_title(session_id, title_id)
            elif operation == "verify":
                task = self.verify_title(session_id, title_id)
            elif operation == "identify":
                task = self.identify_title(session_id, title_id)
            elif operation == "transcode":
                task = self.transcode_title(title_id)
            else:
                task = self.publish_title(title_id)
            self._background_tasks.append(asyncio.create_task(task))

        if scans or recovery or resume_rip_sessions or resume_transcode_sessions:
            logger.info(
                "Recovered %d scan(s), %d rip session(s), %d interrupted title operation(s), and %d transcode session(s)",
                len(scans),
                len(resume_rip_sessions),
                len(recovery),
                len(resume_transcode_sessions),
            )

    async def _resume_transcode_session(self, session_id: str) -> None:
        await self._automate_transcode(session_id)
        async with async_session() as db:
            failed_result = await db.execute(
                select(func.count())
                .select_from(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.episode_excluded.is_(False),
                    TitleRow.state.in_([
                        TitleState.FAILED.value,
                        TitleState.VERIFY_FAILED.value,
                        TitleState.TRANSCODE_FAILED.value,
                    ]),
                )
            )
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            if session:
                session.state = (
                    DiscSessionState.FAILED.value
                    if failed_result.scalar() or 0
                    else DiscSessionState.RIP_COMPLETE.value
                )
                await db.commit()

    def start_background(self) -> None:
        self._running = True
        self.drive_manager.on_new_session = self._on_new_session
        self.drive_manager.on_drive_removed = self._on_drive_removed
        self.drive_manager.start_polling(interval=5.0)

    async def _on_new_session(self, session_id: str) -> None:
        await self.scan_disc(session_id)

    async def _on_drive_removed(self, session_id: str, device: str) -> None:
        """Stop active work when a removable drive disappears."""
        self._aborted_sessions.add(session_id)
        self.makemkv.abort(session_id)
        async with async_session() as db:
            drive_result = await db.execute(
                select(DriveRow).where(DriveRow.device == device)
            )
            drive = drive_result.scalar_one_or_none()
            if drive:
                drive.state = DriveState.OFFLINE.value
                drive.current_session_id = None
                drive.disc_label = None
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            if not session:
                return
            session.state = DiscSessionState.FAILED.value
            title_result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.state.in_([
                        TitleState.PENDING.value,
                        TitleState.QUEUED.value,
                        TitleState.RIPPING.value,
                    ]),
                )
            )
            for title in title_result.scalars():
                title.state = TitleState.FAILED.value
                title.error = f"Drive disconnected: {device}"
            await db.commit()
        await self.log_event(
            "session",
            f"Drive disconnected during session: {device}",
            session_id=session_id,
        )

    def stop_background(self) -> None:
        self._running = False
        self.makemkv.abort_all()
        self.drive_manager.stop_polling()
        for task in self._background_tasks:
            task.cancel()
        self._background_tasks.clear()

    async def scan_disc(self, session_id: str) -> None:
        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            if not session:
                return

            session.state = DiscSessionState.SCANNING.value
            await db.commit()

        await self.log_event("session", "Session started", session_id=session_id)
        await self.log_event("scan", "Scan started", session_id=session_id)

        try:
            # MakeMKV is a blocking subprocess. Keep it off the web event loop
            # so session status and websocket updates remain responsive.
            scan_result = await asyncio.to_thread(
                self.makemkv.scan_titles, session.drive_device or "", session_id
            )

            if session_id in self._aborted_sessions:
                return

            async with async_session() as db:
                result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session = result.scalar_one_or_none()
                if not session:
                    return

                session.disc_title = scan_result.disc_title
                session.source_disc_title = scan_result.disc_title
                session.volume_id = scan_result.volume_id
                session.disc_fingerprint = _disc_fingerprint(scan_result)
                session.state = DiscSessionState.SCANNED.value

                # Delete existing titles for re-scan to avoid PK conflicts
                existing = await db.execute(
                    select(TitleRow).where(TitleRow.session_id == session_id)
                )
                for old in existing.scalars():
                    await db.delete(old)

                max_id_result = await db.execute(select(func.max(TitleRow.id)))
                next_title_id = (max_id_result.scalar() or -1) + 1

                for title_info in sorted(scan_result.titles, key=_title_info_order_key):
                    title = TitleRow(
                        id=next_title_id,
                        source_title_id=title_info.id,
                        session_id=session_id,
                        name=title_info.name,
                        chapters=title_info.chapters,
                        duration_text=title_info.duration_text,
                        duration_seconds=title_info.duration_seconds,
                        size_text=title_info.size_text,
                        size_bytes=title_info.size_bytes,
                        playlist=title_info.playlist,
                        segment_count=title_info.segment_count,
                        segments=title_info.segments,
                        state=TitleState.PENDING.value,
                    )
                    db.add(title)
                    next_title_id += 1

                await db.flush()
                prior_result = await db.execute(
                    select(DiscSessionRow)
                    .where(
                        DiscSessionRow.disc_fingerprint == session.disc_fingerprint,
                        DiscSessionRow.id != session_id,
                    )
                    .order_by(DiscSessionRow.created_at.desc())
                )
                prior_session = prior_result.scalars().first()
                local_reidentification = prior_session is not None
                if prior_session:
                    session.disc_title = prior_session.disc_title or session.disc_title
                    session.tmdb_id = prior_session.tmdb_id
                    session.imdb_id = prior_session.imdb_id
                    session.media_type = prior_session.media_type
                    session.poster_url = prior_session.poster_url
                    prior_titles_result = await db.execute(
                        select(TitleRow).where(TitleRow.session_id == prior_session.id)
                    )
                    prior_titles = {
                        title.source_title_id: title
                        for title in prior_titles_result.scalars()
                        if title.source_title_id is not None
                    }
                    prior_title_ids = [title.id for title in prior_titles.values()]
                    prior_metadata: dict[int, MetadataMatchRow] = {}
                    if prior_title_ids:
                        metadata_result = await db.execute(
                            select(MetadataMatchRow).where(
                                MetadataMatchRow.title_id.in_(prior_title_ids)
                            )
                        )
                        prior_metadata = {
                            metadata.title_id: metadata
                            for metadata in metadata_result.scalars()
                        }
                    successful_states = {
                        TitleState.RIPPED.value,
                        TitleState.VERIFIED.value,
                        TitleState.IDENTIFIED.value,
                        TitleState.TRANSCODED.value,
                        TitleState.PUBLISHING.value,
                        TitleState.PUBLISHED.value,
                    }
                    current_titles_result = await db.execute(
                        select(TitleRow).where(TitleRow.session_id == session_id)
                    )
                    for current in current_titles_result.scalars():
                        if current.source_title_id is None:
                            continue
                        previous = prior_titles.get(current.source_title_id)
                        if not previous:
                            continue
                        previous_metadata = prior_metadata.get(previous.id)
                        if previous_metadata:
                            db.add(MetadataMatchRow(
                                title_id=current.id,
                                show_name=previous_metadata.show_name,
                                movie_title=previous_metadata.movie_title,
                                year=previous_metadata.year,
                                season=previous_metadata.season,
                                episode=previous_metadata.episode,
                                episode_end=previous_metadata.episode_end,
                                tmdb_id=previous_metadata.tmdb_id,
                                imdb_id=previous_metadata.imdb_id,
                                confidence=previous_metadata.confidence,
                                confirmed=previous_metadata.confirmed,
                            ))
                        if (
                            previous.state in successful_states
                            and previous.output_file
                            and Path(previous.output_file).exists()
                        ):
                            current.state = TitleState.SKIPPED.value
                            current.filename = previous.filename
                            current.output_file = previous.output_file
                            current.error = "Previously completed on an earlier insertion"
                        elif previous.state == TitleState.FAILED.value:
                            current.state = TitleState.FAILED.value
                            current.error = previous.error or "Previous rip failed; queued for retry"
                await db.commit()

                await db.commit()

            await self._record_media_fingerprints(session_id)
            logger.info(
                "Scanned %s: %d titles found",
                session.disc_title,
                len(scan_result.titles),
            )

            if not scan_result.titles:
                self.drive_manager.set_session_state(session_id, DriveState.ERROR)
                await self.log_event(
                    "scan",
                    "Scan completed without any titles; downstream processing skipped",
                    session_id=session_id,
                )
                async with async_session() as db:
                    result = await db.execute(
                        select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                    )
                    session = result.scalar_one_or_none()
                if session:
                    session.state = DiscSessionState.FAILED.value
                    await db.commit()
                await self.log_event(
                    "session",
                    "Session completed with failures",
                    session_id=session_id,
                )
                return

            await self.log_event(
                "scan",
                f"Scan completed: {len(scan_result.titles)} titles found",
                session_id=session_id,
            )

            if not local_reidentification:
                await self._set_session_poster(session_id, scan_result.disc_title)
            else:
                await self.log_event(
                    "identify",
                    "Disc recognized locally; reused prior metadata and title outcomes",
                    session_id=session_id,
                )
            if session_id not in self._aborted_sessions:
                await self._automate_rip(session_id)

        except Exception as exc:
            self.drive_manager.set_session_state(session_id, DriveState.ERROR)
            if self._running:
                logger.exception("Scan failed for session %s", session_id)
                await self.log_event("scan", f"Scan failed: {exc}", session_id=session_id)
            async with async_session() as db:
                result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session = result.scalar_one_or_none()
                if session:
                    session.state = DiscSessionState.FAILED.value
                    await db.commit()
                await self.log_event(
                    "session",
                    "Session completed with failures",
                    session_id=session_id,
                )

    async def _automate_rip(self, session_id: str) -> None:
        """Select unique titles and rip them sequentially after scanning."""
        if session_id in self._aborted_sessions:
            return
        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            titles_result = await db.execute(
                select(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.episode_excluded.is_(False),
                    TitleRow.state.in_([
                        TitleState.PENDING.value,
                        TitleState.QUEUED.value,
                        TitleState.RIPPING.value,
                    ]),
                )
                .order_by(TitleRow.duration_seconds.desc())
            )
            titles = list(titles_result.scalars())
            if session:
                session.state = DiscSessionState.RIPPING.value
            await db.commit()

        if not titles:
            await self.log_event("rip", "No titles available to rip", session_id=session_id)
            async with async_session() as db:
                result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session = result.scalar_one_or_none()
                if session:
                    session.state = DiscSessionState.FAILED.value
                    await db.commit()
            return

        selected: list[TitleRow] = []
        signatures: dict[tuple[object, ...], TitleRow] = {}
        structural_titles: list[TitleRow] = []
        skipped: list[tuple[TitleRow, str]] = []
        role_updates: dict[int, tuple[str, float, str]] = {}
        special_title_ids: set[int] = set()
        compilation = _find_episode_compilation(titles)
        if compilation:
            role_updates[compilation.id] = (
                "compilation",
                1.0,
                json.dumps({
                    "source": "runtime_subset_match",
                    "reason": "title matches a subset of episode-length titles",
                }),
            )
            skipped.append(
                (
                    compilation,
                    "This title is a compilation of all episode-length titles on the disc",
                )
            )
        for title in titles:
            if compilation and title.id == compilation.id:
                continue
            if title.state == TitleState.SKIPPED.value:
                continue
            # Segment maps and playlists are not globally unique on episodic
            # discs. Require the complete metadata signature before skipping a
            # title so different episodes with the same chapter layout survive.
            signature: tuple[object, ...] | None = None
            if get_settings().dedupe_enabled and all(
                value is not None
                for value in (
                    title.duration_seconds,
                    title.chapters,
                    title.segment_count,
                    title.segments,
                    title.size_bytes,
                )
            ):
                signature = (
                    title.duration_seconds,
                    title.chapters,
                    title.segment_count,
                    title.segments,
                    title.size_bytes,
                )

            existing_signature = signatures.get(signature) if signature else None
            existing_track = _parse_track_index(existing_signature.name) if existing_signature else None
            title_track = _parse_track_index(title.name)
            if (
                signature
                and existing_signature
                and not (
                    existing_track is not None
                    and title_track is not None
                    and existing_track != title_track
                )
            ):
                role_updates[title.id] = (
                    "duplicate",
                    1.0,
                    json.dumps({
                        "source": "full_title_signature",
                        "duplicate_of": signatures[signature].id,
                    }),
                )
                skipped.append((title, f"duplicate of title {signatures[signature].id}"))
                continue
            structural_duplicate = next(
                (
                    previous
                    for previous in structural_titles
                    if _structurally_duplicate(previous, title)
                ),
                None,
            ) if get_settings().dedupe_enabled else None
            if structural_duplicate:
                role_updates[title.id] = (
                    "duplicate",
                    0.95,
                    json.dumps({
                        "source": "playlist_structure",
                        "duplicate_of": structural_duplicate.id,
                    }),
                )
                skipped.append(
                    (title, f"duplicate MakeMKV playlist/segment structure of title {structural_duplicate.id}")
                )
                continue
            if signature:
                signatures[signature] = title
            if get_settings().dedupe_enabled and _structural_signature(title):
                structural_titles.append(title)
            role_updates.setdefault(
                title.id,
                (
                    "episode_candidate",
                    0.5,
                    json.dumps({"source": "selected_after_dedupe"}),
                ),
            )
            selected.append(title)

        if get_settings().title_selection_policy == "main" and selected:
            main_title = selected[0]
            for title in selected[1:]:
                role_updates[title.id] = (
                    "not_selected",
                    1.0,
                    json.dumps({"source": "main_title_policy", "main_title": main_title.id}),
                )
                skipped.append(
                    (title, f"not selected by main-feature policy; main title is {main_title.id}")
                )
            selected = [main_title]

        episode_durations = [
            title.duration_seconds
            for title in selected
            if title.duration_seconds is not None
            and 1500 <= title.duration_seconds <= 5400
        ]
        for title in selected:
            classification = _classify_special_feature(title, episode_durations)
            if not classification:
                continue
            confidence, evidence = classification
            role_updates[title.id] = (
                "special",
                confidence,
                json.dumps(evidence),
            )
            special_title_ids.add(title.id)

        # The LLM can provide classification context, but never makes the
        # destructive skip decision; a failed or disabled model is harmless.
        try:
            titles_json = json.dumps([
                {
                    "id": title.id,
                    "name": title.name,
                    "duration": title.duration_text,
                    "size": title.size_text,
                    "playlist": title.playlist,
                }
                for title in selected
            ])
            classification = await self.advisory.advise(
                category=PromptCategory.TITLE_CLASSIFICATION,
                untrusted={"titles_json": titles_json},
                trusted={},
                user_kwargs={"titles_json": titles_json},
                session_id=session_id,
                profile_name="reasoning_advisor",
            )
            logger.info(
                "LLM title classification received for %d titles; classifications are advisory only",
                len(classification.get("titles", [])),
            )
            classification_items = classification.get("titles", [])
            review_titles: list[dict[str, object]] = []
            if isinstance(classification_items, list):
                selected_by_id = {title.id: title for title in selected}
                for item in classification_items:
                    if not isinstance(item, dict):
                        continue
                    try:
                        title_id = int(item["id"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    classification_name = str(item.get("classification", "unknown")).casefold()
                    if title_id not in selected_by_id or classification_name not in {"extra", "trailer"}:
                        continue
                    review_titles.append({
                        "title_id": title_id,
                        "classification": classification_name,
                        "reason": str(item.get("reason", "")),
                    })
                    role_updates[title_id] = (
                        "needs_review",
                        0.5,
                        json.dumps({
                            "source": "llm_title_classification",
                            "classification": classification_name,
                            "reason": str(item.get("reason", "")),
                            "advisory": True,
                        }),
                    )
            if review_titles:
                await self.log_event(
                    "rip",
                    f"Title classification flagged {len(review_titles)} title(s) for review; no automatic skip applied",
                    session_id=session_id,
                    details={"titles": review_titles},
                )
        except Exception as exc:
            logger.info("LLM title classification unavailable; ripping deterministic selection: %s", exc)

        if skipped or role_updates:
            async with async_session() as db:
                for title, reason in skipped:
                    result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                    row = result.scalar_one_or_none()
                    if row:
                        row.state = TitleState.SKIPPED.value
                        row.error = reason
                        role, confidence, evidence = role_updates[title.id]
                        row.content_role = role
                        row.content_role_confidence = confidence
                        row.content_role_evidence = evidence
                for title_id, (role, confidence, evidence) in role_updates.items():
                    if any(skipped_title.id == title_id for skipped_title, _ in skipped):
                        continue
                    result = await db.execute(select(TitleRow).where(TitleRow.id == title_id))
                    row = result.scalar_one_or_none()
                    if row:
                        row.content_role = role
                        row.content_role_confidence = confidence
                        row.content_role_evidence = evidence
                        if title_id in special_title_ids:
                            row.episode_excluded = True
                await db.commit()
            if skipped:
                await self.log_event(
                    "rip",
                    f"Skipped {len(skipped)} duplicate or compilation titles",
                    session_id=session_id,
                )

        if special_title_ids:
            await self.log_event(
                "rip",
                f"Marked {len(special_title_ids)} title(s) as special features",
                session_id=session_id,
                details={"title_ids": sorted(special_title_ids)},
            )

        await self.log_event(
            "rip",
            f"Automatic ripping started for {len(selected)} titles",
            session_id=session_id,
        )

        # Scanned runtimes and title order are sufficient to plan episode
        # names before the first rip has completed. The post-rip pass will
        # reuse these assignments when output files become available.
        await self._preidentify_episode_assignments(session_id)

        self.drive_manager.set_session_state(session_id, DriveState.RIPPING)
        for title in selected:
            if session_id in self._aborted_sessions:
                return
            await self.rip_title(session_id, title.id)
            if get_settings().verification_auto:
                await self.verify_title(session_id, title.id)

        if session_id in self._aborted_sessions:
            return
        await self.log_event(
            "rip",
            "Ripping completed",
            session_id=session_id,
        )
        ejected = False
        try:
            self.drive_manager.eject_session_disc(session_id)
            ejected = True
            await self.log_event(
                "rip",
                "Disc ejected after ripping completed",
                session_id=session_id,
            )
        except Exception as exc:
            logger.warning("Automatic eject failed for session %s: %s", session_id, exc)
            await self.log_event(
                "rip",
                f"Automatic eject failed: {exc}",
                session_id=session_id,
            )
        if ejected:
            async with async_session() as db:
                session_result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session = session_result.scalar_one_or_none()
                if session:
                    session.state = DiscSessionState.RIP_COMPLETE.value
                    await db.commit()
        await self._dedupe_ripped_titles(session_id)
        try:
            await self._identify_and_rename_titles(session_id)
        except Exception as exc:
            logger.exception("Automatic identification failed for session %s", session_id)
            await self.log_event(
                "identify",
                f"Identification failed; transcoding will use existing title names: {exc}",
                session_id=session_id,
            )
        await self._prepare_special_titles(session_id)
        await self._automate_transcode(session_id)

        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            failed_result = await db.execute(
                select(func.count())
                .select_from(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.state.in_([
                        TitleState.FAILED.value,
                        TitleState.VERIFY_FAILED.value,
                        TitleState.TRANSCODE_FAILED.value,
                    ]),
                )
            )
            failed_count = failed_result.scalar() or 0
            if session:
                session.state = (
                    DiscSessionState.FAILED.value
                    if failed_count
                    else DiscSessionState.RIP_COMPLETE.value
                )
                await db.commit()
        await self.log_event(
            "session",
            "Session completed" if not failed_count else "Session completed with failures",
            session_id=session_id,
        )
        self.drive_manager.set_session_state(session_id, DriveState.IDLE)

    async def _prepare_special_titles(self, session_id: str) -> None:
        """Assign Season 00 identities and stable paths to special titles."""
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            title_result = await db.execute(
                select(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.content_role == "special",
                    TitleRow.output_file.is_not(None),
                )
                .order_by(TitleRow.source_title_id.desc(), TitleRow.id.asc())
            )
            titles = list(title_result.scalars())
            if not session or session.media_type != "tv" or not session.tmdb_id or not session.disc_title or not titles:
                return

            show_name = _clean_disc_title(session.disc_title)
            safe_show = _safe_directory_name(show_name) or "Show"
            metadata_result = await db.execute(
                select(MetadataMatchRow).where(
                    MetadataMatchRow.title_id.in_([title.id for title in titles])
                )
            )
            metadata_by_title = {
                metadata.title_id: metadata
                for metadata in metadata_result.scalars()
            }
            transcode_result = await db.execute(
                select(TranscodeJobRow).where(
                    TranscodeJobRow.title_id.in_([title.id for title in titles])
                )
            )
            transcode_by_title = {
                job.title_id: job
                for job in transcode_result.scalars()
            }

            rename_pairs: list[tuple[TitleRow, Path, Path]] = []
            existing_paths = {Path(title.output_file or "") for title in titles}
            for number, title in enumerate(titles, start=1):
                old_path = Path(title.output_file or "")
                target_path = old_path.with_name(f"{safe_show} - S00E{number:02d}.mkv")
                if old_path != target_path and old_path.is_file() and (
                    not target_path.exists() or target_path in existing_paths
                ):
                    rename_pairs.append((title, old_path, target_path))

            staged_paths: list[tuple[Path, Path, Path]] = []
            try:
                for title, old_path, target_path in rename_pairs:
                    temporary_path = old_path.with_name(
                        f".discfoundry-special-{title.id}.tmp"
                    )
                    if temporary_path.exists():
                        raise FileExistsError(f"Temporary special path already exists: {temporary_path}")
                    old_path.rename(temporary_path)
                    staged_paths.append((temporary_path, old_path, target_path))
                for temporary_path, _, target_path in staged_paths:
                    temporary_path.rename(target_path)
            except OSError as exc:
                for temporary_path, old_path, target_path in reversed(staged_paths):
                    try:
                        if temporary_path.exists():
                            temporary_path.rename(old_path)
                        elif target_path.exists() and not old_path.exists():
                            target_path.rename(old_path)
                    except OSError:
                        logger.exception("Unable to roll back special-title rename for %s", old_path)
                logger.warning("Unable to assign stable special paths for session %s: %s", session_id, exc)
                rename_pairs = []

            renamed_by_id = {
                title.id: target_path
                for title, _, target_path in rename_pairs
            }
            for number, title in enumerate(titles, start=1):
                old_path = Path(title.output_file or "")
                metadata = metadata_by_title.get(title.id)
                evidence = {
                    "source": "special_role",
                    "season": 0,
                    "episode": number,
                    "role_evidence": title.content_role_evidence,
                }
                values = {
                    "show_name": show_name,
                    "season": 0,
                    "episode": number,
                    "episode_end": number,
                    "tmdb_id": session.tmdb_id,
                    "imdb_id": session.imdb_id,
                    "confidence": title.content_role_confidence,
                    "confirmed": False,
                    "evidence_json": json.dumps(evidence),
                }
                if metadata:
                    for key, value in values.items():
                        setattr(metadata, key, value)
                else:
                    db.add(MetadataMatchRow(title_id=title.id, **values))

                new_path = renamed_by_id.get(title.id)
                if new_path:
                    title.output_file = str(new_path)
                    title.filename = str(new_path)
                transcode_job = transcode_by_title.get(title.id)
                if transcode_job and new_path:
                    if transcode_job.input_file == str(old_path):
                        transcode_job.input_file = str(new_path)
                    if transcode_job.output_file == str(old_path):
                        transcode_job.output_file = str(new_path)
            await db.commit()

        await self.log_event(
            "identify",
            f"Prepared {len(titles)} special title(s) for Season 00 publishing",
            session_id=session_id,
            details={"title_ids": [title.id for title in titles]},
        )

    async def _automate_transcode(self, session_id: str) -> None:
        """Transcode every successfully ripped title after identification."""
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.state.in_([
                    TitleState.RIPPED.value,
                    TitleState.VERIFIED.value,
                    TitleState.IDENTIFIED.value,
                    ]),
                    TitleRow.output_file.is_not(None),
                )
            )
            titles = list(result.scalars())
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            title_ids: list[int] = []
            for title in titles:
                metadata_result = await db.execute(
                    select(MetadataMatchRow).where(MetadataMatchRow.title_id == title.id)
                )
                metadata = metadata_result.scalar_one_or_none()
                if (
                    session
                    and session.media_type == "tv"
                    and (
                        not metadata
                        or not metadata.tmdb_id
                        or not metadata.show_name
                        or metadata.season is None
                        or metadata.episode is None
                    )
                ):
                    logger.info(
                        "Transcoding title %s without confirmed episode assignment using its existing name",
                        title.id,
                    )
                if session and session.media_type == "movie" and (
                    not metadata or not metadata.tmdb_id or not metadata.movie_title
                ):
                    logger.info(
                        "Transcoding title %s without confirmed movie identification using its existing name",
                        title.id,
                    )
                title_ids.append(title.id)
            if session and title_ids:
                session.state = DiscSessionState.TRANSCODING.value
                await db.commit()

        if not title_ids:
            return

        await self.log_event(
            "transcode",
            f"Automatic transcoding started for {len(title_ids)} title(s)",
            session_id=session_id,
        )
        for title_id in title_ids:
            if session_id in self._aborted_sessions:
                return
            await self.transcode_title(title_id, allow_unidentified_fallback=True)

        await self.log_event(
            "transcode",
            "Automatic transcoding completed",
            session_id=session_id,
        )
        await self._remove_empty_rip_directory(session_id)

    async def _remove_empty_rip_directory(self, session_id: str) -> None:
        """Remove a session rip directory only after all output files transcode."""
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow.state).where(
                    TitleRow.session_id == session_id,
                    TitleRow.output_file.is_not(None),
                )
            )
            states = list(result.scalars())
        if not states or any(state != TitleState.TRANSCODED.value for state in states):
            return

        rip_path = get_settings().rip_dir / session_id
        try:
            rip_path.rmdir()
        except FileNotFoundError:
            return
        except OSError:
            # rmdir fails safely when a source file or unrelated artifact remains.
            return
        await self.log_event(
            "transcode",
            "Removed empty session rip directory",
            session_id=session_id,
        )

    async def _set_session_poster(self, session_id: str, disc_title: str) -> None:
        try:
            async with async_session() as db:
                session_result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session = session_result.scalar_one_or_none()
                title_result = await db.execute(
                    select(TitleRow.name).where(TitleRow.session_id == session_id)
                )
                title_names = [name for (name,) in title_result.all() if name]
            poster_match = await asyncio.to_thread(
                self.metadata.identify_disc_with_context,
                disc_title,
                volume_label=session.volume_label if session and session.volume_label else "",
                title_names=title_names,
            )
            logger.info(
                "Poster identification for %r: match=%r type=%s tmdb_id=%s confidence=%.3f evidence=%s",
                disc_title,
                poster_match.show_name or poster_match.movie_title,
                "tv" if poster_match.show_name else "movie" if poster_match.movie_title else "unknown",
                poster_match.tmdb_id,
                poster_match.confidence,
                poster_match.evidence_details,
            )
            poster_url = await asyncio.to_thread(
                self.metadata.get_poster_url_for_match,
                poster_match,
            )
        except Exception:
            logger.exception("Unable to resolve poster for session %s", session_id)
            return
        if not poster_url:
            return

        ocr_title = await self._ocr_poster_title(session_id, poster_url, disc_title)
        if ocr_title:
            ocr_match = await asyncio.to_thread(
                self.metadata.identify_disc,
                ocr_title,
            )
            if (
                poster_match.tmdb_id
                and ocr_match.tmdb_id == poster_match.tmdb_id
            ):
                poster_match.confidence = min(
                    0.99,
                    max(poster_match.confidence, ocr_match.confidence) + 0.05,
                )
                await self.log_event(
                    "identify",
                    f"Poster OCR corroborated TMDB match: {ocr_title}",
                    session_id=session_id,
                )
            elif poster_match.tmdb_id and ocr_match.tmdb_id:
                await self.log_event(
                    "identify",
                    "Poster OCR conflicted with disc/title evidence; retained evidence match",
                    session_id=session_id,
                )
            elif ocr_match.tmdb_id and ocr_match.confidence >= 0.8:
                refined_title = ocr_match.show_name or ocr_match.movie_title
                if refined_title:
                    disc_title = refined_title
                    poster_match = ocr_match
                    better_poster = await asyncio.to_thread(
                        self.metadata.get_poster_url_for_match,
                        ocr_match,
                    )
                    poster_url = better_poster or poster_url
                    await self.log_event(
                        "identify",
                        f"Poster OCR supplied the missing TMDB match: {ocr_title}",
                        session_id=session_id,
                    )

        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            if session:
                # Poster lookup happens before the rip exposes episode-level
                # evidence. Keep it display-only; generic labels such as
                # "OFFICE" can resolve to the wrong movie at this stage.
                session.poster_url = poster_url
                await db.commit()
        await self.log_event("identify", "TMDB poster found; final identity deferred until after ripping", session_id=session_id)

    async def _ocr_poster_title(
        self,
        session_id: str,
        poster_url: str,
        disc_title: str,
    ) -> str | None:
        if not self.advisory.enabled:
            return None
        try:
            result = await self.advisory.advise(
                category=PromptCategory.VISION_OCR,
                untrusted={"poster_url": poster_url},
                trusted={},
                user_kwargs={"disc_title": disc_title},
                profile_name="vision_ocr",
                image_urls=[poster_url],
            )
            title = result.get("title")
            confidence = float(result.get("confidence", 0))
            if isinstance(title, str) and title.strip() and confidence >= 0.8:
                await self.log_event(
                    "identify",
                    f"Poster OCR produced a confident title: {title}",
                    session_id=session_id,
                )
                return title.strip()
        except Exception as exc:
            logger.info("Poster OCR unavailable: %s", exc)
        return None

    async def _dedupe_ripped_titles(self, session_id: str) -> None:
        if not get_settings().dedupe_enabled:
            await self.log_event("dedupe", "Post-rip deduplication disabled", session_id=session_id)
            return
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.state.in_([
                        TitleState.RIPPED.value,
                        TitleState.VERIFIED.value,
                    ]),
                    TitleRow.output_file.is_not(None),
                )
            )
            titles = list(result.scalars())

        files = [title.output_file for title in titles if title.output_file]
        if len(files) < 2:
            return

        try:
            duplicates = await asyncio.to_thread(
                self.dedupe.find_perceptual_duplicates,
                files,
            )
        except Exception:
            logger.exception("Post-rip perceptual dedupe failed for %s", session_id)
            await self.log_event("dedupe", "Post-rip perceptual dedupe failed", session_id=session_id)
            return

        if not duplicates:
            await self.log_event("dedupe", "No post-rip duplicates found", session_id=session_id)
            return

        title_by_path = {title.output_file: title for title in titles if title.output_file}
        async with async_session() as db:
            for duplicate_path, keep_path in duplicates:
                title = title_by_path.get(duplicate_path)
                if not title:
                    continue
                result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                row = result.scalar_one_or_none()
                if row:
                    row.state = TitleState.SKIPPED.value
                    row.error = f"Perceptual duplicate of {Path(keep_path).name}"
            await db.commit()

        await self.log_event(
            "dedupe",
            f"Found {len(duplicates)} post-rip perceptual duplicate(s); files were retained",
            session_id=session_id,
        )

    async def _preidentify_episode_assignments(self, session_id: str) -> None:
        """Plan TV episode assignments from scan metadata before ripping."""
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            title_result = await db.execute(
                select(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.episode_excluded.is_(False),
                    TitleRow.state.in_([
                        TitleState.PENDING.value,
                        TitleState.QUEUED.value,
                        TitleState.RIPPING.value,
                        TitleState.RIPPED.value,
                        TitleState.VERIFYING.value,
                        TitleState.VERIFIED.value,
                        TitleState.IDENTIFYING.value,
                        TitleState.IDENTIFIED.value,
                        TitleState.TRANSCODING.value,
                        TitleState.TRANSCODED.value,
                        TitleState.TRANSCODE_FAILED.value,
                        TitleState.PUBLISHING.value,
                        TitleState.PUBLISHED.value,
                        TitleState.FAILED.value,
                    ]),
                )
                .order_by(TitleRow.source_title_id.desc())
            )
            titles = list(title_result.scalars())

        titles.sort(key=_title_order_key)
        if not session or not titles:
            return
        unknown_titles = [title for title in titles if title.content_role == "unknown"]
        if unknown_titles:
            await self.log_event(
                "identify",
                "Pre-rip episode planning skipped because title roles are unknown",
                session_id=session_id,
                details={
                    "title_ids": [title.id for title in unknown_titles],
                    "titles": [title.name for title in unknown_titles],
                },
            )
            return
        titles = [title for title in titles if title.content_role in {"episode_candidate", "episode"}]
        if not titles:
            return

        source_disc_title = session.source_disc_title or session.disc_title or ""
        normalized_disc_title = _clean_disc_title(session.disc_title or source_disc_title)
        if normalized_disc_title and normalized_disc_title != session.disc_title:
            session.disc_title = normalized_disc_title
            async with async_session() as db:
                result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                row = result.scalar_one_or_none()
                if row:
                    row.disc_title = normalized_disc_title
                    await db.commit()
        title_names = [
            value
            for title in titles
            for value in (
                title.name or "",
                Path(title.filename).stem if title.filename else "",
            )
            if value
        ]
        if not session.tmdb_id:
            fingerprint = _release_fingerprint(session, titles)
            async with async_session() as db:
                fingerprint_result = await db.execute(
                    select(ReleaseFingerprintRow).where(
                        ReleaseFingerprintRow.fingerprint == fingerprint,
                        ReleaseFingerprintRow.confirmed.is_(True),
                    )
                )
                known_release = fingerprint_result.scalar_one_or_none()
            if known_release:
                session.tmdb_id = known_release.tmdb_id
                session.media_type = known_release.media_type
                session.disc_title = known_release.show_name or session.disc_title
                async with async_session() as db:
                    result = await db.execute(
                        select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                    )
                    row = result.scalar_one_or_none()
                    if row:
                        row.tmdb_id = known_release.tmdb_id
                        row.media_type = known_release.media_type
                        row.disc_title = known_release.show_name or row.disc_title
                        await db.commit()
                await self.log_event(
                    "identify",
                    "Reused confirmed metadata for matching release fingerprint",
                    session_id=session_id,
                    details={
                        "fingerprint": fingerprint,
                        "tmdb_id": known_release.tmdb_id,
                        "media_type": known_release.media_type,
                        "source": "confirmed_release_fingerprint",
                    },
                )
            else:
                match = await asyncio.to_thread(
                    self.metadata.identify_disc_with_context,
                    source_disc_title,
                    volume_label=session.volume_label or "",
                    title_names=[name for name in title_names if name],
                    title_durations=[
                        int(title.duration_seconds)
                        for title in titles
                        if title.duration_seconds
                    ],
                )
                if not match.show_name or not match.tmdb_id:
                    return
                match.show_name = _clean_disc_title(match.show_name)
                session.tmdb_id = match.tmdb_id
                session.imdb_id = match.imdb_id
                session.disc_title = match.show_name
                session.media_type = "tv"
                metadata_evidence = match.evidence_details
                async with async_session() as db:
                    result = await db.execute(
                        select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                    )
                    row = result.scalar_one_or_none()
                    if row:
                        row.disc_title = match.show_name
                        row.tmdb_id = match.tmdb_id
                        row.imdb_id = match.imdb_id
                        row.media_type = "tv"
                        if match.confidence >= _metadata_auto_accept_threshold():
                            fingerprint_row_result = await db.execute(
                                select(ReleaseFingerprintRow).where(
                                    ReleaseFingerprintRow.fingerprint == fingerprint
                                )
                            )
                            fingerprint_row = fingerprint_row_result.scalar_one_or_none()
                            if fingerprint_row:
                                fingerprint_row.tmdb_id = match.tmdb_id
                                fingerprint_row.media_type = "tv"
                                fingerprint_row.show_name = match.show_name
                            else:
                                db.add(ReleaseFingerprintRow(
                                    fingerprint=fingerprint,
                                    tmdb_id=match.tmdb_id,
                                    media_type="tv",
                                    show_name=match.show_name,
                                    assignments="[]",
                                ))
                        await db.commit()
                await self.log_event(
                    "identify",
                    "Disc metadata identified from TMDB context search",
                    session_id=session_id,
                    details={"metadata_evidence": metadata_evidence},
                )

        if session.media_type != "tv" or not session.tmdb_id:
            return

        thediscdb_assignments = await asyncio.to_thread(
            self.thediscdb.match_episode_titles,
            int(session.tmdb_id),
            titles,
        )
        if thediscdb_assignments and session.season is None:
            async with async_session() as db:
                for title in titles:
                    evidence = thediscdb_assignments[title.id]
                    result = await db.execute(
                        select(MetadataMatchRow).where(MetadataMatchRow.title_id == title.id)
                    )
                    metadata = result.scalar_one_or_none()
                    values = {
                        "show_name": session.disc_title,
                        "season": evidence["season"],
                        "episode": evidence["episode"],
                        "episode_end": evidence["episode"],
                        "tmdb_id": int(session.tmdb_id),
                        "imdb_id": session.imdb_id,
                        "confidence": float(evidence["score"]),
                        "confirmed": False,
                        "evidence_json": json.dumps({
                            "source": "thediscdb_playlist",
                            "thediscdb": evidence,
                        }),
                    }
                    if metadata:
                        for key, value in values.items():
                            setattr(metadata, key, value)
                    else:
                        db.add(MetadataMatchRow(title_id=title.id, **values))
                await db.commit()
            await self.log_event(
                "identify",
                f"TheDiscDb matched {len(thediscdb_assignments)} episode playlist(s)",
                session_id=session_id,
                details={"assignments": list(thediscdb_assignments.values())},
            )
            return

        try:
            seasons = await asyncio.to_thread(
                self._get_tmdb_season_candidates,
                int(session.tmdb_id),
            )
            async with async_session() as db:
                existing_matches = await db.execute(
                    select(MetadataMatchRow.season, MetadataMatchRow.episode)
                    .join(TitleRow, MetadataMatchRow.title_id == TitleRow.id)
                    .where(
                        MetadataMatchRow.tmdb_id == session.tmdb_id,
                        TitleRow.session_id != session_id,
                        MetadataMatchRow.season.is_not(None),
                        MetadataMatchRow.episode.is_not(None),
                    )
                )
                used_episodes = {
                    (int(season), int(episode))
                    for season, episode in existing_matches.all()
                }
                current_fingerprint = _release_fingerprint(session, titles)
                release_result = await db.execute(
                    select(ReleaseFingerprintRow).where(
                        ReleaseFingerprintRow.tmdb_id == session.tmdb_id,
                        ReleaseFingerprintRow.fingerprint != current_fingerprint,
                    )
                )
                for release in release_result.scalars():
                    used_episodes.update(_release_assignment_keys(release.assignments))

            season_hint = session.season if session.season is not None else _parse_season_hint([
                source_disc_title,
                session.disc_title or "",
                session.volume_label or "",
                *title_names,
            ])
            preferred_episode = None
            previous_episodes: list[int] = []
            if season_hint is not None:
                previous_episodes = [
                    episode
                    for season, episode in used_episodes
                    if season == season_hint
                ]
                if previous_episodes:
                    preferred_episode = max(previous_episodes) + 1
            disc_hint = _parse_disc_hint([
                source_disc_title,
                session.volume_label or "",
            ])
            if disc_hint is not None:
                preferred_episode = (
                    1 if disc_hint == 1
                    else (disc_hint - 1) * len(titles) + 1
                )
            assignment_used_episodes = set() if disc_hint is not None else used_episodes

            assignments = _infer_episode_assignments(
                titles,
                seasons,
                assignment_used_episodes,
                season_hint=season_hint,
                preferred_episode=preferred_episode,
                required_episode=(
                    preferred_episode
                    if disc_hint is not None
                    else None
                ),
            )
            if not assignments:
                await self.log_event(
                    "identify",
                    "Pre-rip episode planning found no unambiguous assignment",
                    session_id=session_id,
                )
                return

            assignments_by_title = {
                int(item["title_id"]): item for item in assignments
            }
            async with async_session() as db:
                for title in titles:
                    item = assignments_by_title.get(title.id)
                    if not item:
                        continue
                    result = await db.execute(
                        select(MetadataMatchRow).where(
                            MetadataMatchRow.title_id == title.id
                        )
                    )
                    metadata = result.scalar_one_or_none()
                    values = {
                        "show_name": session.disc_title,
                        "season": int(item["season"]),
                        "episode": int(item["episode"]),
                        "episode_end": int(item.get("episode_end", item["episode"])),
                        "tmdb_id": int(session.tmdb_id),
                        "imdb_id": session.imdb_id,
                        "confidence": float(item["confidence"]),
                        "confirmed": False,
                        "evidence_json": json.dumps({
                            "source": "pre_rip_inference",
                            "episode_assignment": item.get("evidence", {}),
                            "auto_threshold": _episode_auto_accept_threshold(),
                        }),
                    }
                    if metadata:
                        for key, value in values.items():
                            setattr(metadata, key, value)
                    else:
                        db.add(MetadataMatchRow(title_id=title.id, **values))
                await db.commit()
            await self.log_event(
                "identify",
                f"Pre-rip episode plan created for {len(assignments)} title(s)"
                + (f" starting at episode {preferred_episode}" if preferred_episode else ""),
                session_id=session_id,
                details={"assignments": assignments, "season_hint": season_hint},
            )
        except Exception:
            logger.exception("Pre-rip episode planning failed for %s", session_id)
            await self.log_event(
                "identify",
                "Pre-rip episode planning unavailable; will retry after ripping",
                session_id=session_id,
            )

    async def _identify_and_rename_titles(
        self,
        session_id: str,
        *,
        forced_match: MetadataMatch | None = None,
    ) -> None:
        """Use TMDB plus the local advisor to assign and rename TV episodes."""
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            title_result = await db.execute(
                select(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.episode_excluded.is_(False),
                    TitleRow.state.in_([
                        TitleState.RIPPED.value,
                        TitleState.VERIFIED.value,
                        TitleState.IDENTIFIED.value,
                        TitleState.TRANSCODED.value,
                    ]),
                    TitleRow.output_file.is_not(None),
                )
                # MakeMKV's title order matches the rename script when read
                # from highest source title number to lowest.
                .order_by(TitleRow.source_title_id.desc())
            )
            titles = list(title_result.scalars())
            assignment_result = await db.execute(
                select(TitleRow)
                .where(
                    TitleRow.session_id == session_id,
                    TitleRow.episode_excluded.is_(False),
                    TitleRow.state.in_([
                        TitleState.RIPPED.value,
                        TitleState.VERIFIED.value,
                        TitleState.IDENTIFIED.value,
                        TitleState.TRANSCODED.value,
                        TitleState.TRANSCODE_FAILED.value,
                        TitleState.FAILED.value,
                    ]),
                )
                .order_by(TitleRow.source_title_id.desc())
            )
            assignment_titles = list(assignment_result.scalars())
            assignment_titles.sort(key=_title_order_key)

        if not session or not session.disc_title or not titles:
            return
        unknown_titles = [
            title for title in assignment_titles
            if not title.episode_excluded and title.content_role == "unknown"
        ]
        if unknown_titles:
            await self.log_event(
                "identify",
                "Episode naming skipped because title roles are unknown",
                session_id=session_id,
                details={
                    "title_ids": [title.id for title in unknown_titles],
                    "titles": [title.name for title in unknown_titles],
                },
            )
            return
        assignable_roles = {"episode_candidate", "episode"}
        titles = [title for title in titles if title.content_role in assignable_roles]
        assignment_titles = [
            title for title in assignment_titles
            if not title.episode_excluded and title.content_role in assignable_roles
        ]
        if not titles or not assignment_titles:
            return
        session_row = session

        subtitle_evidence = await asyncio.to_thread(
            _extract_subtitle_evidence,
            titles,
        )
        ocr_evidence: dict[int, str] = {}
        subtitle_clock_hints = {
            title_id: ranges
            for title_id, (_, ranges) in subtitle_evidence.items()
            if ranges
        }

        async with async_session() as db:
            stored_result = await db.execute(
                select(MetadataMatchRow).where(
                    MetadataMatchRow.title_id.in_([title.id for title in titles])
                )
            )
            stored_metadata = {
                metadata.title_id: metadata
                for metadata in stored_result.scalars()
            }
        if (
            session.tmdb_id
            and stored_metadata
            and all(title.id in stored_metadata for title in titles)
            and not subtitle_evidence
            and (not shutil.which("ffmpeg") or not shutil.which("tesseract"))
        ):
            local_plans: list[tuple[TitleRow, Path, Path]] = []
            for title in titles:
                metadata = stored_metadata[title.id]
                old_path = Path(title.output_file or "")
                if not old_path.exists():
                    continue
                if metadata.show_name and metadata.season is not None and metadata.episode is not None:
                    episode_end = metadata.episode_end or metadata.episode
                    suffix = (
                        f"S{metadata.season:02d}E{metadata.episode:02d}-E{episode_end:02d}"
                        if episode_end != metadata.episode
                        else f"S{metadata.season:02d}E{metadata.episode:02d}"
                    )
                    new_name = f"{_safe_directory_name(_clean_disc_title(metadata.show_name))} {suffix}.mkv"
                elif metadata.movie_title:
                    movie_title = (
                        f"{metadata.movie_title} ({metadata.year})"
                        if metadata.year
                        else metadata.movie_title
                    )
                    new_name = f"{_safe_directory_name(movie_title)}.mkv"
                else:
                    continue
                local_plans.append((title, old_path, old_path.with_name(new_name)))
            if len(local_plans) == len(titles) and all(
                old_path == new_path or not new_path.exists()
                for _, old_path, new_path in local_plans
            ):
                for _, old_path, new_path in local_plans:
                    if old_path != new_path:
                        old_path.rename(new_path)
                async with async_session() as db:
                    session_result = await db.execute(
                        select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                    )
                    session_row = session_result.scalar_one_or_none()
                    if session_row:
                        session_row.media_type = session.media_type
                        session_row.tmdb_id = session.tmdb_id
                    for title, _, new_path in local_plans:
                        result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                        row = result.scalar_one_or_none()
                        if row:
                            row.name = new_path.stem
                            row.filename = str(new_path)
                            row.output_file = str(new_path)
                            if row.state != TitleState.TRANSCODED.value:
                                row.state = TitleState.IDENTIFIED.value
                    await db.commit()
                await self.log_event(
                    "identify",
                    "Reidentified from stored disc metadata without remote services",
                    session_id=session_id,
                )
                await self._record_media_fingerprints(session_id)
                return
        source_disc_title = session.source_disc_title or session.disc_title

        try:
            if forced_match is not None:
                match = forced_match
                ranked_candidates = []
            else:
                main_title = max(titles, key=lambda title: title.duration_seconds or 0)
                movie_fingerprint = _media_fingerprint(main_title, "movie")
                async with async_session() as db:
                    fingerprint_result = await db.execute(
                        select(MediaFingerprintRow).where(
                            MediaFingerprintRow.fingerprint == movie_fingerprint,
                            MediaFingerprintRow.kind == "movie",
                            MediaFingerprintRow.confirmed.is_(True),
                        )
                    )
                    known_movie = fingerprint_result.scalar_one_or_none()
                if known_movie and known_movie.tmdb_id:
                    match = MetadataMatch(
                        movie_title=known_movie.title,
                        year=known_movie.year,
                        tmdb_id=known_movie.tmdb_id,
                        imdb_id=known_movie.imdb_id,
                        confidence=known_movie.confidence,
                        evidence=["movie_fingerprint"],
                        evidence_details={
                            "source": "media_fingerprint",
                            "fingerprint": movie_fingerprint,
                        },
                    )
                    ranked_candidates = []
                else:
                    ranked_candidates = await asyncio.to_thread(
                        self.metadata.rank_disc_candidates,
                        source_disc_title,
                        volume_label=session.volume_label or "",
                        title_names=[title.name for title in titles if title.name],
                        title_durations=[
                            int(title.duration_seconds)
                            for title in titles
                            if title.duration_seconds
                        ],
                    )
                    match = await asyncio.to_thread(
                        self.metadata.identify_disc_with_context,
                        source_disc_title,
                        volume_label=session.volume_label or "",
                        title_names=[title.name for title in titles if title.name],
                    )
                    ranked_candidates = self._rank_episode_structure(
                        ranked_candidates,
                        titles,
                    )
                    if ranked_candidates:
                        match = self._metadata_match_from_candidate(
                            ranked_candidates[0],
                            source="episode_structure_search",
                        )
                    embedded_candidates = await self._embedding_rank_candidates(
                        ranked_candidates,
                        disc_title=source_disc_title,
                        volume_label=session.volume_label or "",
                        title_names=[title.name for title in titles if title.name],
                    )
                    if embedded_candidates is not None and embedded_candidates:
                        ranked_candidates = embedded_candidates
                        match = self._metadata_match_from_candidate(
                            ranked_candidates[0],
                            source="embedding_context_search",
                        )
        except Exception:
            logger.exception("TMDB disc identification failed for %s", session_id)
            await self._record_identification_outcome(
                session_id,
                status="failure",
                phase="disc",
                reason="provider_or_ranking_error",
            )
            return

        match, adjudication = await self._adjudicate_metadata_match(
            match,
            ranked_candidates,
            session_id=session_id,
                disc_title=source_disc_title,
        )

        await self.log_event(
            "identify",
            f"TMDB evidence match: {match.show_name or match.movie_title or 'unidentified'} "
            f"({match.confidence:.2f})",
            session_id=session_id,
            details={
                "tmdb_id": match.tmdb_id,
                "media_type": "tv" if match.show_name else "movie" if match.movie_title else None,
                "evidence": match.evidence,
                "candidate_count": match.candidate_count,
                "adjudication": adjudication,
            },
        )

        if match.show_name and match.tmdb_id and self.tvdb.is_configured():
            tvdb_match = await asyncio.to_thread(
                self.tvdb.identify_show,
                match.show_name,
                match.year,
            )
            if tvdb_match:
                tvdb_similarity = SequenceMatcher(
                    None,
                    _normalize_match_text(match.show_name),
                    _normalize_match_text(str(tvdb_match["title"])),
                ).ratio()
                if tvdb_similarity < 0.80:
                    match.confidence *= 0.70
                    match.evidence_details["tvdb_disagreement"] = round(tvdb_similarity, 4)
                tvdb_episodes = await asyncio.to_thread(
                    self.tvdb.get_series_episodes,
                    int(tvdb_match["tvdb_id"]),
                )
                await self.log_event(
                    "identify",
                    f"TVDB cross-check: {tvdb_match['title']} ({float(tvdb_match['confidence']):.2f})",
                    session_id=session_id,
                    details={
                        "tvdb_id": tvdb_match["tvdb_id"],
                        "title": tvdb_match["title"],
                        "year": tvdb_match["year"],
                        "confidence": tvdb_match["confidence"],
                        "tmdb_id": match.tmdb_id,
                        "episode_count": len(tvdb_episodes),
                        "title_similarity": round(tvdb_similarity, 4),
                    },
                )
            else:
                match.confidence *= 0.70
                match.evidence_details["tvdb_crosscheck"] = "no_match"
                await self.log_event(
                    "identify",
                    "TVDB cross-check returned no matching series",
                    session_id=session_id,
                )

        if match.movie_title and match.tmdb_id:
            discdb_evidence = await asyncio.to_thread(
                self.thediscdb.match_main_title,
                int(match.tmdb_id),
                titles,
            )
            main_title = next(
                (title for title in titles if discdb_evidence and title.id == discdb_evidence["title_id"]),
                max(titles, key=lambda title: title.duration_seconds or 0),
            )
            if discdb_evidence:
                match.evidence.append("thediscdb_playlist")
                match.evidence_details["thediscdb"] = discdb_evidence
                await self.log_event(
                    "identify",
                    f"TheDiscDb matched main playlist {discdb_evidence['source_file']}",
                    session_id=session_id,
                    details=discdb_evidence,
                )
            movie_title = (
                f"{match.movie_title} ({match.year})"
                if match.year
                else match.movie_title
            )
            movie_poster_url = await asyncio.to_thread(
                self.metadata.get_poster_url_for_match,
                match,
            )
            old_path = Path(main_title.output_file or "")
            new_path = old_path.with_name(f"{_safe_directory_name(movie_title)}.mkv")
            if new_path != old_path and new_path.exists():
                await self.log_event(
                    "identify",
                    "Movie identification skipped because the target filename already exists",
                    session_id=session_id,
                )
                return
            if old_path.exists() and old_path != new_path:
                old_path.rename(new_path)

            async with async_session() as db:
                session_result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session_row = session_result.scalar_one_or_none()
                if session_row:
                    session_row.disc_title = movie_title
                    session_row.tmdb_id = match.tmdb_id
                    session_row.imdb_id = match.imdb_id
                    session_row.media_type = "movie"
                    if movie_poster_url:
                        session_row.poster_url = movie_poster_url
                for title in titles:
                    result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                    row = result.scalar_one_or_none()
                    if not row:
                        continue
                    if title.id == main_title.id:
                        if row.state != TitleState.TRANSCODED.value:
                            row.state = TitleState.IDENTIFIED.value
                        row.content_role = "movie"
                        row.content_role_confidence = match.confidence
                        row.content_role_evidence = json.dumps({
                            **match.evidence_details,
                            "source": "metadata_identification",
                        })
                        row.name = new_path.stem
                        row.filename = str(new_path)
                        row.output_file = str(new_path)
                        metadata_result = await db.execute(
                            select(MetadataMatchRow).where(MetadataMatchRow.title_id == row.id)
                        )
                        metadata = metadata_result.scalar_one_or_none()
                        if metadata:
                            metadata.movie_title = match.movie_title
                            metadata.year = match.year
                            metadata.tmdb_id = match.tmdb_id
                            metadata.imdb_id = match.imdb_id
                            metadata.confidence = match.confidence
                            metadata.evidence_json = json.dumps({
                                **match.evidence_details,
                                "source": "metadata_identification",
                            })
                        else:
                            db.add(MetadataMatchRow(
                                title_id=row.id,
                                movie_title=match.movie_title,
                                year=match.year,
                                tmdb_id=match.tmdb_id,
                                imdb_id=match.imdb_id,
                                confidence=match.confidence,
                                evidence_json=json.dumps({
                                    **match.evidence_details,
                                    "source": "metadata_identification",
                                }),
                            ))
                    else:
                        row.state = TitleState.SKIPPED.value
                        row.error = "Non-feature movie title skipped"
                        row.content_role = "not_selected"
                        row.content_role_confidence = 1.0
                        row.content_role_evidence = json.dumps({
                            "source": "movie_feature_selection",
                            "selected_title_id": main_title.id,
                        })
                if session_row:
                    fingerprint = _release_fingerprint(session_row, titles)
                    fingerprint_result = await db.execute(
                        select(ReleaseFingerprintRow).where(
                            ReleaseFingerprintRow.fingerprint == fingerprint,
                        )
                    )
                    fingerprint_row = fingerprint_result.scalar_one_or_none()
                    if fingerprint_row:
                        fingerprint_row.tmdb_id = match.tmdb_id
                        fingerprint_row.media_type = "movie"
                        fingerprint_row.show_name = match.movie_title
                        fingerprint_row.assignments = "[]"
                        fingerprint_row.confirmed = match.confidence >= _metadata_auto_accept_threshold()
                    else:
                        db.add(ReleaseFingerprintRow(
                            fingerprint=fingerprint,
                            tmdb_id=match.tmdb_id,
                            media_type="movie",
                            show_name=match.movie_title,
                            assignments="[]",
                            confirmed=match.confidence >= _metadata_auto_accept_threshold(),
                        ))
                await db.commit()
            await self.log_event(
                "identify",
                f"Identified movie: {match.movie_title}",
                session_id=session_id,
            )
            await self._record_media_fingerprints(session_id)
            await self._record_identification_outcome(
                session_id,
                status="identified",
                phase="movie",
                match=match,
                candidates=ranked_candidates,
            )
            return

        if match.show_name:
            match.show_name = _clean_disc_title(match.show_name)
        if not match.show_name or not match.tmdb_id:
            await self._record_identification_outcome(
                session_id,
                status="unidentified",
                phase="disc",
                reason="no_canonical_match",
                match=match,
                candidates=ranked_candidates,
            )
            await self.log_event(
                "identify",
                "TMDB could not identify the disc as a movie or TV show",
                session_id=session_id,
            )
            return

        try:
            seasons = await asyncio.to_thread(
                self._get_tmdb_season_candidates,
                match.tmdb_id,
            )
            episode_hints = _map_subtitle_hints(subtitle_clock_hints, seasons)
            season_hint = (session_row.season if session_row.season is not None else _parse_season_hint([
                session_row.source_disc_title or "",
                session_row.disc_title or "",
                session_row.volume_label or "",
            ])) if session_row else None
            opensubtitles_hints, opensubtitles_diagnostics = await asyncio.to_thread(
                self._match_opensubtitles_evidence,
                match.show_name,
                subtitle_evidence,
                seasons,
                season_hint,
            )
            await self.log_event(
                "identify",
                "OpenSubtitles episode evidence checked",
                session_id=session_id,
                details=cast(dict[str, object], opensubtitles_diagnostics),
            )
            for title_id, hint in opensubtitles_hints.items():
                episode_hints.setdefault(title_id, hint)
            async with async_session() as db:
                for title in assignment_titles:
                    content_fingerprint = _title_content_fingerprint(title)
                    fingerprint_result = await db.execute(
                        select(MediaFingerprintRow).where(
                            MediaFingerprintRow.kind == "episode",
                            MediaFingerprintRow.tmdb_id == match.tmdb_id,
                            MediaFingerprintRow.content_fingerprint == content_fingerprint,
                            MediaFingerprintRow.confirmed.is_(True),
                        )
                    )
                    known_episodes = list(fingerprint_result.scalars())
                    if len(known_episodes) == 1:
                        known_episode = known_episodes[0]
                        if known_episode.season is not None and known_episode.episode is not None:
                            episode_hints.setdefault(
                                title.id,
                                (known_episode.season, known_episode.episode),
                            )
            subtitle_text_hints = _map_subtitle_text_hints(subtitle_evidence, seasons)
            for title_id, hint in subtitle_text_hints.items():
                episode_hints.setdefault(title_id, hint)
            if not episode_hints:
                ocr_evidence = await asyncio.to_thread(
                    _extract_on_screen_ocr_evidence,
                    titles,
                )
                for title_id, hint in _map_ocr_title_hints(ocr_evidence, seasons).items():
                    episode_hints.setdefault(title_id, hint)
            async with async_session() as db:
                existing_matches = await db.execute(
                    select(MetadataMatchRow.season, MetadataMatchRow.episode)
                    .join(TitleRow, MetadataMatchRow.title_id == TitleRow.id)
                    .where(
                        MetadataMatchRow.tmdb_id == match.tmdb_id,
                        TitleRow.session_id != session_id,
                        MetadataMatchRow.season.is_not(None),
                        MetadataMatchRow.episode.is_not(None),
                    )
                )
                used_episodes = {
                    (int(season), int(episode))
                    for season, episode in existing_matches.all()
                }
            available_seasons = [
                {
                    **season_data,
                    "episodes": [
                        episode
                        for episode in season_data.get("episodes", [])
                        if (
                            int(season_data["season_number"]),
                            int(episode["episode_number"]),
                        ) not in used_episodes
                    ],
                }
                for season_data in seasons
            ]
            season_hint = session.season if session.season is not None else _parse_season_hint([
                source_disc_title,
                session.disc_title or "",
                session.volume_label or "",
                *(title.name or "" for title in titles),
            ])
            assignment_seasons = (
                [
                    season
                    for season in available_seasons
                    if str(season.get("season_number", "")) == str(season_hint)
                ]
                if season_hint is not None
                else available_seasons
            )
            preferred_episode = None
            previous_episodes: list[int] = []
            if season_hint is not None:
                previous_episodes = [
                    episode
                    for season, episode in used_episodes
                    if season == season_hint
                ]
                if previous_episodes:
                    preferred_episode = max(previous_episodes) + 1
            disc_hint = _parse_disc_hint([
                source_disc_title,
                session.volume_label or "",
            ])
            if disc_hint is not None:
                preferred_episode = (
                    1 if disc_hint == 1
                    else (disc_hint - 1) * len(assignment_titles) + 1
                )
                available_seasons = [
                    {**season_data, "episodes": list(season_data.get("episodes", []))}
                    for season_data in seasons
                ]
            titles_json = json.dumps([
                {
                    "title_id": title.id,
                    "source_title_id": title.source_title_id,
                    "name": title.name,
                    "duration_seconds": title.duration_seconds,
                    "size_bytes": title.size_bytes,
                }
                for title in assignment_titles
            ])
            subtitle_evidence_json = json.dumps([
                {
                    "title_id": title_id,
                    "clock_ranges": sorted(ranges),
                    "excerpt": text,
                }
                for title_id, (text, ranges) in subtitle_evidence.items()
            ])
            if ocr_evidence:
                subtitle_evidence_json += "\nOn-screen OCR evidence:\n" + json.dumps([
                    {"title_id": title_id, "text": text}
                    for title_id, text in ocr_evidence.items()
                ])
            episodes_json = json.dumps(assignment_seasons)
            fingerprint = _release_fingerprint(session, titles)
            async with async_session() as db:
                fingerprint_result = await db.execute(
                    select(ReleaseFingerprintRow).where(
                        ReleaseFingerprintRow.fingerprint == fingerprint,
                        ReleaseFingerprintRow.tmdb_id == match.tmdb_id,
                        ReleaseFingerprintRow.confirmed.is_(True),
                    )
                )
                known_release = fingerprint_result.scalar_one_or_none()
            known_assignments = None
            if known_release:
                try:
                    known_assignments = json.loads(known_release.assignments)
                    source_to_id = {
                        title.source_title_id: title.id
                        for title in assignment_titles
                        if title.source_title_id is not None
                    }
                    for item in known_assignments:
                        item["title_id"] = source_to_id[item.pop("source_title_id")]
                    await self.log_event(
                        "identify",
                        "Reused verified episode assignments for matching release fingerprint",
                        session_id=session_id,
                    )
                except (KeyError, TypeError, ValueError):
                    known_assignments = None
            deterministic_assignments = (
                known_assignments
                if known_assignments and not episode_hints and disc_hint is None
                else _infer_episode_assignments(
                    assignment_titles,
                    seasons,
                    set() if disc_hint is not None else used_episodes,
                    season_hint=season_hint,
                    preferred_episode=preferred_episode,
                    episode_hints={} if disc_hint is not None else episode_hints,
                    required_episode=(
                        preferred_episode
                         if disc_hint is not None
                        else None
                    ),
                )
            )
            if deterministic_assignments and (
                episode_hints
                or not self.advisory.enabled
            ):
                assignment = {"assignments": deterministic_assignments}
                await self.log_event(
                    "identify",
                    "Episode assignments inferred from runtime, title order, and metadata evidence"
                    + (" plus subtitle time-card evidence" if episode_hints else "")
                    + (f" for season {season_hint}" if season_hint else "")
                    + (
                        f"; continued at episode {preferred_episode}"
                        if preferred_episode
                        else ""
                    ),
                    session_id=session_id,
                    details={
                        "assignments": deterministic_assignments,
                        "season_hint": season_hint,
                        "preferred_episode": preferred_episode,
                        "subtitle_episode_hints": episode_hints,
                    },
                )
            elif not self.advisory.enabled:
                await self.log_event(
                    "identify",
                    "Episode naming held for review because no subtitle or OCR evidence was available",
                    session_id=session_id,
                    details={
                        "title_count": len(assignment_titles),
                        "reason": "runtime_and_title_order_only",
                    },
                )
                return
            else:
                assignment = await self.advisory.advise(
                    category=PromptCategory.EPISODE_ASSIGNMENT,
                    untrusted={
                        "show_name": match.show_name,
                        "known_episodes": episodes_json,
                        "titles_json": titles_json,
                        "subtitle_evidence": subtitle_evidence_json,
                    },
                    trusted={},
                    user_kwargs={
                        "show_name": match.show_name,
                        "known_episodes": episodes_json,
                        "titles_json": titles_json,
                        "subtitle_evidence": subtitle_evidence_json,
                    },
                    session_id=session_id,
                    profile_name="reasoning_advisor",
                )
        except Exception as exc:
            logger.info("Episode assignment unavailable for %s: %s", session_id, exc)
            await self.log_event(
                "identify",
                "Episode naming skipped because assignment could not be determined",
                session_id=session_id,
            )
            return

        assignments = assignment.get("assignments", [])
        episode_lookup = {
            (int(season["season_number"]), int(episode["episode_number"])): episode
            for season in seasons
            for episode in season["episodes"]
        }
        title_by_id = {title.id: title for title in assignment_titles}
        successful_title_ids = {title.id for title in titles}
        rename_plan: list[tuple[TitleRow, Path, Path, int, int, int]] = []
        assigned_episodes: set[tuple[int, int]] = set(used_episodes)
        assigned_titles: set[int] = set()
        assigned_title_order: list[int] = []
        assignment_order: list[tuple[int, int, int]] = []
        validation_errors: list[str] = []
        settings = get_settings()
        for item in assignments:
            try:
                title_id = int(item["title_id"])
                season_number = int(item["season"])
                episode_number = int(item["episode"])
                episode_end = int(item.get("episode_end", episode_number))
                episode_range = item.get("episodes")
                if isinstance(episode_range, list) and episode_range:
                    episode_number = min(int(number) for number in episode_range)
                    episode_end = max(int(number) for number in episode_range)
                confidence = float(item["confidence"])
            except (KeyError, TypeError, ValueError):
                validation_errors.append("missing assignment fields or confidence")
                continue
            title = title_by_id.get(title_id)
            episode_numbers = list(range(episode_number, episode_end + 1))
            episode_keys = [(season_number, number) for number in episode_numbers]
            episodes = [episode_lookup.get(key) for key in episode_keys]
            if not title or any(episode is None for episode in episodes):
                validation_errors.append(f"title {title_id} is not a valid TMDB episode assignment")
                continue
            if title.id in assigned_titles:
                validation_errors.append(f"title {title.id} assigned more than once")
                continue
            if confidence < _episode_auto_accept_threshold() or confidence > 1.0:
                validation_errors.append(f"title {title_id} confidence is too low")
                continue
            content_hint = episode_hints.get(title.id)
            if content_hint and content_hint != (season_number, episode_number):
                validation_errors.append(
                    f"title {title_id} conflicts with subtitle episode evidence"
                )
                continue
            if any(key in assigned_episodes for key in episode_keys):
                validation_errors.append(f"episode range S{season_number:02d}E{episode_number:02d}-E{episode_end:02d} assigned more than once")
                continue

            expected_seconds = sum(
                int(episode["runtime"]) * 60
                for episode in episodes
                if episode and episode.get("runtime")
            )
            if expected_seconds and title.duration_seconds:
                difference = abs(title.duration_seconds - expected_seconds)
                explicit_hint = bool(
                    _parse_episode_hint(title.name or "") or content_hint
                )
                tolerance = _episode_runtime_tolerance(expected_seconds, explicit_hint)
                if difference > tolerance:
                    validation_errors.append(f"title {title_id} duration does not match TMDB episode range runtime")
                    continue

            assigned_episodes.update(episode_keys)
            assigned_titles.add(title.id)
            if title.id in successful_title_ids:
                assigned_title_order.append(title.id)
            source_order = _parse_track_index(title.name)
            if source_order is None:
                source_order = title.source_title_id if title.source_title_id is not None else title.id
            assignment_order.append((source_order, season_number, episode_number))
            old_path = Path(title.output_file or "")
            if not old_path.exists():
                continue
            suffix = (
                f"S{season_number:02d}E{episode_number:02d}-E{episode_end:02d}"
                if episode_end != episode_number
                else f"S{season_number:02d}E{episode_number:02d}"
            )
            new_name = f"{_safe_directory_name(match.show_name)} {suffix}.mkv"
            new_path = (
                settings.transcode_dir
                / "shows"
                / (_safe_directory_name(match.show_name) or "unidentified")
                / f"Season {season_number}"
                / new_name
            )
            if new_path != old_path and new_path.exists():
                validation_errors.append(f"target filename already exists for title {title_id}")
                continue
            rename_plan.append((title, old_path, new_path, season_number, episode_number, episode_end))

        if not episode_hints:
            assignment_order.sort(reverse=True)
            for previous, current in zip(assignment_order, assignment_order[1:]):
                if current[1] == previous[1] and current[2] <= previous[2]:
                    validation_errors.append("episode assignments are not in source-title order")
                    break

            for season_number in {season for _, season, _ in assignment_order}:
                episodes = sorted(episode for _, season, episode in assignment_order if season == season_number)
                if episodes and episodes != list(range(episodes[0], episodes[-1] + 1)):
                    validation_errors.append(f"season {season_number} assignments are not contiguous")

        expected_title_order = [title.id for title in titles]
        if assigned_title_order != expected_title_order:
            validation_errors.append("assignments are not in database title/source-title order")

        if len(rename_plan) != len(titles) or validation_errors:
            await self.log_event(
                "identify",
                f"Episode naming skipped: {len(rename_plan)}/{len(titles)} assignments validated; "
                f"{validation_errors[0] if validation_errors else 'incomplete assignment'}",
                session_id=session_id,
            )
            return

        assignment_evidence_by_title = {
            int(item["title_id"]): item.get("evidence", {})
            for item in assignments
            if isinstance(item, dict) and item.get("title_id") is not None
        }
        assignment_confidence_by_title = {
            int(item["title_id"]): float(item.get("confidence", 0.0))
            for item in assignments
            if isinstance(item, dict) and item.get("title_id") is not None
        }

        for _, old_path, new_path, _, _, _ in rename_plan:
            if old_path != new_path:
                new_path.parent.mkdir(parents=True, exist_ok=True)
                old_path.rename(new_path)

        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session_row = session_result.scalar_one_or_none()
            if session_row:
                session_row.tmdb_id = match.tmdb_id
                session_row.imdb_id = match.imdb_id
                session_row.media_type = "tv"
                session_row.disc_title = match.show_name
            for title, _, new_path, season_number, episode_number, episode_end in rename_plan:
                result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                row = result.scalar_one_or_none()
                if not row:
                    continue
                row.name = new_path.stem
                row.filename = str(new_path)
                row.output_file = str(new_path)
                metadata_result = await db.execute(
                    select(MetadataMatchRow).where(MetadataMatchRow.title_id == row.id)
                )
                metadata = metadata_result.scalar_one_or_none()
                if metadata:
                    metadata.show_name = match.show_name
                    metadata.season = season_number
                    metadata.episode = episode_number
                    metadata.episode_end = episode_end
                    metadata.tmdb_id = match.tmdb_id
                    metadata.imdb_id = match.imdb_id
                    metadata.confidence = match.confidence
                    metadata.evidence_json = json.dumps({
                        **match.evidence_details,
                        "episode_assignment": assignment_evidence_by_title.get(row.id, {}),
                        "auto_threshold": _metadata_auto_accept_threshold(),
                    })
                else:
                    db.add(MetadataMatchRow(
                        title_id=row.id,
                        show_name=match.show_name,
                        season=season_number,
                        episode=episode_number,
                        episode_end=episode_end,
                        tmdb_id=match.tmdb_id,
                        imdb_id=match.imdb_id,
                        confidence=match.confidence,
                        evidence_json=json.dumps({
                            **match.evidence_details,
                            "episode_assignment": assignment_evidence_by_title.get(row.id, {}),
                        "auto_threshold": _episode_auto_accept_threshold(),
                        }),
                    ))
                assignment_result = await db.execute(
                    select(EpisodeAssignmentRow).where(
                        EpisodeAssignmentRow.title_id == row.id
                    )
                )
                assignment_row = assignment_result.scalar_one_or_none()
                assignment_evidence = assignment_evidence_by_title.get(row.id, {})
                assignment_confidence = assignment_confidence_by_title.get(row.id, match.confidence)
                if assignment_row:
                    assignment_row.show_name = match.show_name or ""
                    assignment_row.season = season_number
                    assignment_row.episode = episode_number
                    assignment_row.episode_end = episode_end
                    assignment_row.confidence = assignment_confidence
                    assignment_row.confirmed = assignment_confidence >= _episode_auto_accept_threshold()
                    assignment_row.source = "deterministic"
                    assignment_row.evidence_json = json.dumps(assignment_evidence)
                else:
                    db.add(EpisodeAssignmentRow(
                        title_id=row.id,
                        show_name=match.show_name or "",
                        season=season_number,
                        episode=episode_number,
                        episode_end=episode_end,
                        confidence=assignment_confidence,
                        confirmed=assignment_confidence >= _episode_auto_accept_threshold(),
                        source="deterministic",
                        evidence_json=json.dumps(assignment_evidence),
                    ))
            if session_row:
                fingerprint = _release_fingerprint(session_row, titles)
                fingerprint_result = await db.execute(
                    select(ReleaseFingerprintRow).where(
                        ReleaseFingerprintRow.fingerprint == fingerprint,
                    )
                )
                fingerprint_row = fingerprint_result.scalar_one_or_none()
                assignment_data = json.dumps([
                    {
                        "source_title_id": title.source_title_id,
                        "season": season_number,
                        "episode": episode_number,
                        "episode_end": episode_end,
                    }
                    for title, _, _, season_number, episode_number, episode_end in rename_plan
                ])
                if fingerprint_row:
                    fingerprint_row.assignments = assignment_data
                    fingerprint_row.confirmed = True
                else:
                    db.add(ReleaseFingerprintRow(
                        fingerprint=fingerprint,
                        tmdb_id=match.tmdb_id,
                        media_type="tv",
                        show_name=match.show_name,
                        season=season_hint,
                        assignments=assignment_data,
                        confirmed=True,
                    ))
            await db.commit()

        await self.log_event(
            "identify",
            f"Identified and renamed {len(rename_plan)} episode(s) as {match.show_name}",
            session_id=session_id,
        )
        await self._record_media_fingerprints(session_id)
        await self._record_identification_outcome(
            session_id,
            status="identified",
            phase="tv",
            match=match,
            candidates=ranked_candidates,
        )

    async def _embedding_rank_candidates(
        self,
        candidates: list[dict[str, Any]],
        *,
        disc_title: str,
        volume_label: str,
        title_names: list[str],
    ) -> list[dict[str, Any]] | None:
        """Use optional embeddings to resolve otherwise-similar metadata candidates."""
        if not candidates:
            return None

        season_hint = _parse_season_hint([disc_title, volume_label, *title_names])
        disc_text = " | ".join([
            f"disc title: {disc_title}",
            f"volume: {volume_label}",
            f"season hint: {season_hint or 'none'}",
            f"titles: {', '.join(title_names[:12])}",
        ])
        tvdb_matches: dict[int, dict[str, Any]] = {}
        tvdb = getattr(self, "tvdb", None)
        if tvdb is not None and tvdb.is_configured():
            tv_candidates = [
                (index, candidate)
                for index, candidate in enumerate(candidates[:8])
                if candidate.get("media_type") == "tv"
            ]
            tvdb_results = await asyncio.gather(*[
                asyncio.to_thread(
                    tvdb.identify_show,
                    str(candidate.get("title", "")),
                    candidate.get("year"),
                )
                for _, candidate in tv_candidates
            ])
            tvdb_matches = {
                index: result
                for (index, _), result in zip(tv_candidates, tvdb_results)
                if result
            }
        candidate_texts = [
            " | ".join([
                f"title: {candidate.get('title', '')}",
                f"type: {candidate.get('media_type', '')}",
                f"year: {candidate.get('year') or 'unknown'}",
                f"overview: {candidate.get('overview', '')}",
                f"tvdb: {tvdb_matches.get(index, {}).get('title', '')}",
                f"tvdb year: {tvdb_matches.get(index, {}).get('year', 'unknown')}",
                f"tvdb confidence: {tvdb_matches.get(index, {}).get('confidence', 'unknown')}",
            ])
            for index, candidate in enumerate(candidates)
        ]
        try:
            result = await self.advisory.embed_texts([disc_text, *candidate_texts])
            if len(result.vectors) != len(candidate_texts) + 1:
                return None
            source = result.vectors[0]
            source_norm = math.sqrt(sum(value * value for value in source))
            if source_norm == 0:
                return None
            ranked: list[dict[str, Any]] = []
            for candidate, vector in zip(candidates, result.vectors[1:]):
                if len(vector) != len(source):
                    return None
                vector_norm = math.sqrt(sum(value * value for value in vector))
                similarity = (
                    sum(left * right for left, right in zip(source, vector))
                    / (source_norm * vector_norm)
                    if vector_norm
                    else 0.0
                )
                semantic_score = (similarity + 1.0) / 2.0
                type_bias = 0.0
                if season_hint is not None:
                    type_bias = 0.15 if candidate.get("media_type") == "tv" else -0.15
                adjusted = max(
                    0.0,
                    min(0.99, float(candidate.get("score", 0.0)) * 0.65 + semantic_score * 0.35 + type_bias),
                )
                updated = dict(candidate)
                updated["score"] = adjusted
                updated["evidence_scores"] = {
                    **dict(candidate.get("evidence_scores", {})),
                    "embedding_similarity": round(semantic_score, 4),
                    "season_type_bias": type_bias,
                }
                ranked.append(updated)
            ranked.sort(
                key=lambda item: (
                    float(item["score"]),
                    item.get("media_type") == "tv" if season_hint is not None else False,
                ),
                reverse=True,
            )
            logger.info(
                "Embedding-ranked metadata candidates: model=%s season_hint=%s candidates=%s",
                result.model,
                season_hint,
                [
                    {
                        "title": item.get("title"),
                        "type": item.get("media_type"),
                        "score": round(float(item["score"]), 4),
                        "signals": item.get("evidence_scores", {}),
                    }
                    for item in ranked[:8]
                ],
            )
            return ranked
        except Exception as exc:
            logger.info("Embedding metadata ranking unavailable: %s", exc)
            return None

    def _rank_episode_structure(
        self,
        candidates: list[dict[str, Any]],
        titles: list[TitleRow],
    ) -> list[dict[str, Any]]:
        """Bias ambiguous metadata toward TV when the disc looks episodic."""
        durations = [title.duration_seconds for title in titles if title.duration_seconds]
        episode_durations = [duration for duration in durations if 15 * 60 <= duration <= 55 * 60]
        if len(episode_durations) < 2:
            return candidates

        sizes = [
            title.size_bytes
            for title in titles
            if title.duration_seconds in episode_durations and title.size_bytes
        ]
        size_consistency = min(sizes) / max(sizes) if len(sizes) > 1 else 0.0
        episode_ratio = len(episode_durations) / max(len(durations), 1)
        count_signal = min(1.0, len(episode_durations) / 4.0)
        structure_score = min(
            1.0,
            count_signal * 0.4 + episode_ratio * 0.4 + size_consistency * 0.2,
        )
        bias = round(0.22 * structure_score, 4)
        ranked: list[dict[str, Any]] = []
        for candidate in candidates:
            type_bias = bias if candidate.get("media_type") == "tv" else -bias
            provider_agreement = float(
                dict(candidate.get("evidence_scores", {})).get("provider_agreement", 0.0)
            )
            provider_bias = (
                0.5 * provider_agreement
                if candidate.get("media_type") == "tv"
                else 0.0
            )
            updated = dict(candidate)
            updated["score"] = max(
                0.0,
                float(candidate.get("score", 0.0)) + type_bias + provider_bias,
            )
            updated["evidence_scores"] = {
                **dict(candidate.get("evidence_scores", {})),
                "episode_structure": round(structure_score, 4),
                "episode_length_count": float(len(episode_durations)),
                "episode_structure_type_bias": type_bias,
                "episode_provider_bias": round(provider_bias, 4),
            }
            ranked.append(updated)
        ranked.sort(
            key=lambda item: (
                float(item["score"]),
                item.get("media_type") == "tv",
            ),
            reverse=True,
        )
        logger.info(
            "Episode structure metadata signal: score=%.3f episode_lengths=%d total_titles=%d size_consistency=%.3f",
            structure_score,
            len(episode_durations),
            len(durations),
            size_consistency,
        )
        return ranked

    def _metadata_match_from_candidate(
        self,
        candidate: dict[str, Any],
        *,
        source: str,
    ) -> MetadataMatch:
        return MetadataMatch(
            show_name=str(candidate["title"]) if candidate.get("media_type") == "tv" else None,
            movie_title=str(candidate["title"]) if candidate.get("media_type") == "movie" else None,
            year=candidate.get("year"),  # type: ignore[arg-type]
            tmdb_id=candidate.get("tmdb_id"),  # type: ignore[arg-type]
            imdb_id=str(candidate["imdb_id"]) if candidate.get("imdb_id") else None,
            confidence=min(0.99, float(candidate.get("score", 0.0))),
            evidence=[str(candidate.get("matched_evidence", ""))],
            evidence_details={
                "source": source,
                "matched_signal": candidate.get("matched_evidence"),
                "candidate_score": candidate.get("score"),
                "signals": candidate.get("evidence_scores", {}),
                "candidate_count": 1,
            },
            candidate_count=1,
        )

    async def reassign_session_tmdb(
        self,
        session_id: str,
        tmdb_id: int,
        media_type: str,
        title: str,
        season: int | None = None,
    ) -> bool:
        if media_type not in {"tv", "movie"} or not title.strip():
            return False
        if media_type == "movie":
            season = None
        elif season is not None and season < 0:
            return False

        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            if not session:
                return False
            session.disc_title = title.strip()
            session.tmdb_id = tmdb_id
            session.imdb_id = None
            session.media_type = media_type
            session.season = season
            title_result = await db.execute(
                select(TitleRow).where(TitleRow.session_id == session_id)
            )
            release_fingerprint = _release_fingerprint(session, list(title_result.scalars()))
            fingerprint_result = await db.execute(
                select(ReleaseFingerprintRow).where(
                    ReleaseFingerprintRow.fingerprint == release_fingerprint
                )
            )
            fingerprint_row = fingerprint_result.scalar_one_or_none()
            if fingerprint_row:
                fingerprint_row.tmdb_id = tmdb_id
                fingerprint_row.media_type = media_type
                fingerprint_row.show_name = title.strip()
                fingerprint_row.confirmed = True
            else:
                db.add(ReleaseFingerprintRow(
                    fingerprint=release_fingerprint,
                    tmdb_id=tmdb_id,
                    media_type=media_type,
                    show_name=title.strip(),
                    assignments="[]",
                    confirmed=True,
                ))
            await db.commit()

        task = asyncio.create_task(
            self._finish_manual_tmdb_reassignment(session_id, tmdb_id, media_type, title.strip())
        )
        self._background_tasks.append(task)
        await self.log_event(
            "identify",
            f"Session manually reassigned to {title.strip()}; background metadata processing queued",
            session_id=session_id,
        )
        return True

    async def _finish_manual_tmdb_reassignment(
        self,
        session_id: str,
        tmdb_id: int,
        media_type: str,
        title: str,
    ) -> None:
        """Complete slower metadata and filesystem work after a manual reassignment."""
        try:
            omdb_match = await asyncio.to_thread(self.metadata.omdb.get_title, title)
            imdb_id = str(omdb_match["imdbID"]) if omdb_match and omdb_match.get("imdbID") else None
            forced_match = MetadataMatch(
                show_name=title if media_type == "tv" else None,
                movie_title=title if media_type == "movie" else None,
                tmdb_id=tmdb_id,
                imdb_id=imdb_id,
                confidence=1.0,
                evidence=["manual_override"],
                evidence_details={"source": "manual_override"},
            )

            async with async_session() as db:
                result = await db.execute(
                    select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                )
                session = result.scalar_one_or_none()
                if session:
                    session.imdb_id = imdb_id
                    await db.commit()

            poster_url = await asyncio.to_thread(self.metadata.get_poster_url_for_match, forced_match)
            if poster_url:
                async with async_session() as db:
                    result = await db.execute(
                        select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                    )
                    session = result.scalar_one_or_none()
                    if session:
                        session.poster_url = poster_url
                        await db.commit()

            await self._preidentify_episode_assignments(session_id)
            await self._identify_and_rename_titles(session_id, forced_match=forced_match)
            await self._relocate_session_transcodes(session_id)
            await self.log_event(
                "identify",
                f"Background processing completed for manual reassignment to {title}",
                session_id=session_id,
            )
        except Exception as exc:
            logger.exception("Manual metadata reassignment background work failed for %s", session_id)
            await self.log_event(
                "identify",
                f"Background processing failed for manual reassignment to {title}",
                session_id=session_id,
                details={
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )

    async def _adjudicate_metadata_match(
        self,
        match: MetadataMatch,
        candidates: list[dict[str, Any]],
        *,
        session_id: str,
        disc_title: str,
    ) -> tuple[MetadataMatch, dict[str, Any] | None]:
        if not self.advisory.enabled or len(candidates) < 2:
            return match, None
        candidate_payload = [
            {
                "id": candidate.get("tmdb_id"),
                "media_type": candidate.get("media_type"),
                "title": candidate.get("title"),
                "year": candidate.get("year"),
                "evidence_score": candidate.get("score"),
                "matched_evidence": candidate.get("matched_evidence"),
            }
            for candidate in candidates
        ]
        try:
            result = await self.advisory.advise(
                category=PromptCategory.METADATA_RANKING,
                untrusted={
                    "title": disc_title,
                    "candidates": json.dumps(candidate_payload),
                },
                trusted={},
                user_kwargs={
                    "title": disc_title,
                    "candidates_json": json.dumps(candidate_payload),
                },
                session_id=session_id,
                profile_name="reasoning_advisor",
            )
            rankings = result.get("rankings", [])
            if not isinstance(rankings, list):
                return match, {"status": "rejected", "reason": "invalid rankings"}
            allowed = {
                (str(candidate.get("media_type")), int(candidate["tmdb_id"])): candidate
                for candidate in candidates
                if candidate.get("tmdb_id") is not None
            }
            selected = None
            for ranking in sorted(
                (item for item in rankings if isinstance(item, dict)),
                key=lambda item: int(item.get("rank", 999)),
            ):
                key = (str(ranking.get("media_type")), int(ranking["id"])) if ranking.get("id") is not None else None
                if key in allowed:
                    selected = (ranking, allowed[key])
                    break
            if not selected:
                return match, {"status": "rejected", "reason": "selection was not an allowed candidate"}
            ranking, candidate = selected
            confidence = float(ranking.get("confidence", 0))
            if confidence < _llm_recommendation_threshold():
                return match, {"status": "rejected", "reason": "LLM confidence below threshold"}
            selected_match = MetadataMatch(
                show_name=str(candidate["title"]) if candidate.get("media_type") == "tv" else None,
                movie_title=str(candidate["title"]) if candidate.get("media_type") == "movie" else None,
                year=candidate.get("year"),  # type: ignore[arg-type]
                tmdb_id=int(candidate["tmdb_id"]),
                imdb_id=str(candidate["imdb_id"]) if candidate.get("imdb_id") else None,
                confidence=min(0.99, confidence),
                evidence=[str(candidate.get("matched_evidence", ""))],
                evidence_details={
                    "matched_signal": str(candidate.get("matched_evidence", "")),
                    "candidate_score": candidate.get("score", 0.0),
                    "candidate_count": len(candidates),
                    "source": "llm_adjudicated_tmdb_context_search",
                    "llm_confidence": confidence,
                },
                candidate_count=len(candidates),
            )
            return selected_match, {
                "status": "accepted",
                "selected_id": int(candidate["tmdb_id"]),
                "selected_media_type": candidate.get("media_type"),
                "confidence": confidence,
                "reason": str(ranking.get("reason", "")),
            }
        except Exception as exc:
            logger.info("Metadata adjudication unavailable for %s: %s", session_id, exc)
            return match, {"status": "unavailable", "reason": str(exc)}

    def _match_opensubtitles_evidence(
        self,
        show_name: str,
        subtitle_evidence: dict[int, tuple[str, set[tuple[str, str]]]],
        seasons: list[SeasonRecord],
        season_hint: int | None,
    ) -> tuple[dict[int, tuple[int, int]], dict[str, int | bool]]:
        service = OpenSubtitlesService(get_settings().opensubtitles_api_token)
        diagnostics: dict[str, int | bool] = {
            "configured": service.is_configured(),
            "subtitle_titles": len(subtitle_evidence),
            "candidate_episodes": 0,
            "lookups": 0,
            "subtitle_downloads": 0,
            "matches": 0,
        }
        if not service.is_configured() or not subtitle_evidence:
            logger.info(
                "OpenSubtitles episode matching skipped: configured=%s subtitle_titles=%d",
                diagnostics["configured"],
                diagnostics["subtitle_titles"],
            )
            return {}, diagnostics
        candidates = [
            (int(season.get("season_number", 0)), int(episode.get("episode_number", 0)))
            for season in seasons
            if season_hint is None or int(season.get("season_number", 0)) == season_hint
            for episode in season.get("episodes", [])
            if int(episode.get("episode_number", 0)) > 0
        ][:_episode_candidate_limit()]
        diagnostics["candidate_episodes"] = len(candidates)
        matches: dict[int, tuple[int, int]] = {}
        for title_id, (samples, _ranges) in subtitle_evidence.items():
            scored: list[tuple[float, tuple[int, int]]] = []
            for season, episode in candidates:
                diagnostics["lookups"] = int(diagnostics["lookups"]) + 1
                remote = service.fetch_episode_text(show_name, season, episode)
                if remote:
                    diagnostics["subtitle_downloads"] = int(diagnostics["subtitle_downloads"]) + 1
                    scored.append((service.score_episode(samples, remote), (season, episode)))
            if scored:
                scored.sort(reverse=True)
                best_score, best_episode = scored[0]
                second_score = scored[1][0] if len(scored) > 1 else 0.0
                if best_score >= 0.78 and best_score - second_score >= 0.06:
                    matches[title_id] = best_episode
        diagnostics["matches"] = len(matches)
        logger.info(
            "OpenSubtitles episode matching: show=%s lookups=%d downloads=%d matches=%d",
            show_name,
            diagnostics["lookups"],
            diagnostics["subtitle_downloads"],
            diagnostics["matches"],
        )
        return matches, diagnostics

    async def get_episode_review_options(self, session_id: str) -> dict[str, object]:
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            title_result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    # Deleted transcodes retain their source path for possible
                    # re-ripping, but they are no longer reviewable episodes.
                    TitleRow.state.notin_([
                        TitleState.SKIPPED.value,
                        TitleState.DELETED.value,
                    ]),
                )
            )
            titles = list(title_result.scalars())
            attempt_result = await db.execute(
                select(RipAttemptRow)
                .where(RipAttemptRow.title_id.in_([title.id for title in titles]))
                .order_by(RipAttemptRow.created_at.asc())
            ) if titles else None
            original_names = {
                attempt.title_id: attempt.title_name
                for attempt in (attempt_result.scalars() if attempt_result else [])
                if attempt.title_name
            }
            metadata_result = await db.execute(
                select(MetadataMatchRow).where(
                    MetadataMatchRow.title_id.in_([title.id for title in titles])
                )
            ) if titles else None
            metadata_by_title = {
                metadata.title_id: metadata
                for metadata in (metadata_result.scalars() if metadata_result else [])
            }
            assignment_result = await db.execute(
                select(EpisodeAssignmentRow).where(
                    EpisodeAssignmentRow.title_id.in_([title.id for title in titles])
                )
            ) if titles else None
            assignments_by_title = {
                assignment.title_id: assignment
                for assignment in (assignment_result.scalars() if assignment_result else [])
            }
        if not session or session.media_type != "tv" or not session.tmdb_id:
            return {"error": "A TV show must be identified before episode review"}
        seasons = await asyncio.to_thread(
            self._get_tmdb_season_candidates,
            session.tmdb_id,
        )
        return {
            "show_name": session.disc_title,
            "default_season": session.season if session.season is not None else _parse_season_hint([
                session.source_disc_title or "",
                session.disc_title or "",
                session.volume_label or "",
            ]),
            "titles": [
                {
                    "title_id": title.id,
                    "source_title_id": title.source_title_id,
                    "name": title.name,
                    "original_name": original_names.get(title.id) or title.name,
                    "duration_seconds": title.duration_seconds,
                    "episode_excluded": title.episode_excluded,
                    "content_role": title.content_role,
                    "content_role_confidence": title.content_role_confidence,
                    "current_season": (metadata.season if (metadata := metadata_by_title.get(title.id)) else None),
                    "current_episode": metadata.episode if metadata else None,
                    "current_episode_end": metadata.episode_end if metadata else None,
                    "assignment_confidence": (
                        assignments_by_title[title.id].confidence
                        if title.id in assignments_by_title else None
                    ),
                    "assignment_confirmed": (
                        assignments_by_title[title.id].confirmed
                        if title.id in assignments_by_title else False
                    ),
                    "assignment_source": (
                        assignments_by_title[title.id].source
                        if title.id in assignments_by_title else None
                    ),
                    "assignment_evidence": (
                        json.loads(assignments_by_title[title.id].evidence_json or "{}")
                        if title.id in assignments_by_title
                        else {}
                    ),
                }
                for title in titles
                if title.output_file
            ],
            "seasons": seasons,
        }

    async def apply_episode_review(
        self,
        session_id: str,
        assignments: list[dict[str, Any]],
        excluded_title_ids: list[int] | None = None,
        override_detection: bool = False,
    ) -> tuple[bool, str]:
        async with async_session() as db:
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            title_result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.output_file.is_not(None),
                    TitleRow.state.notin_([
                        TitleState.SKIPPED.value,
                        TitleState.DELETED.value,
                    ]),
                )
            )
            titles = list(title_result.scalars())
        if not session or not session.tmdb_id or session.media_type != "tv":
            return False, "A TV show must be identified before episode review"
        seasons = await asyncio.to_thread(
            self._get_tmdb_season_candidates,
            session.tmdb_id,
        )
        episode_lookup = {
            (int(season["season_number"]), int(episode["episode_number"])): episode
            for season in seasons
            for episode in season["episodes"]
        }
        title_by_id = {title.id: title for title in titles}
        try:
            excluded_ids = {int(title_id) for title_id in (excluded_title_ids or [])}
        except (TypeError, ValueError):
            return False, "Invalid excluded title list"
        if not excluded_ids.issubset(title_by_id):
            return False, "Excluded title list contains an unknown title"
        assignment_ids: set[int] = set()
        for item in assignments:
            if not isinstance(item, dict):
                return False, "Invalid episode assignment"
            try:
                assignment_ids.add(int(item.get("title_id", -1)))
            except (TypeError, ValueError):
                return False, "Invalid episode assignment"
        if assignment_ids.intersection(excluded_ids) or assignment_ids | excluded_ids != set(title_by_id):
            return False, "Every output title must be assigned or excluded"
        async with async_session() as db:
            transcode_jobs_result = await db.execute(
                select(TranscodeJobRow).where(
                    TranscodeJobRow.title_id.in_(list(title_by_id))
                )
            )
            transcode_jobs_rows = list(transcode_jobs_result.scalars())
        transcode_jobs = {
            job.title_id: job for job in transcode_jobs_rows
        }
        plans: list[tuple[TitleRow, Path, Path, int, int, int, bool]] = []
        used: set[tuple[int, int]] = set()
        assigned_title_ids: set[int] = set()
        for item in assignments:
            try:
                title = title_by_id[int(item["title_id"])]
                season_number = int(item["season"])
                episode_number = int(item["episode"])
                episode_end = int(item.get("episode_end", episode_number))
            except (KeyError, TypeError, ValueError):
                return False, "Invalid episode assignment"
            if title.id in assigned_title_ids:
                return False, "A title was assigned more than once"
            if episode_end < episode_number:
                return False, "Episode range is invalid"
            keys = [
                (season_number, number)
                for number in range(episode_number, episode_end + 1)
            ]
            episodes = [episode_lookup.get(key) for key in keys]
            if not episodes or any(episode is None for episode in episodes):
                return False, "Assignment references an unknown TMDB episode"
            if used.intersection(keys):
                return False, "An episode was assigned more than once"
            expected = sum(
                int(episode["runtime"]) * 60
                for episode in episodes
                if episode and episode.get("runtime")
            )
            if not override_detection and expected and title.duration_seconds:
                if abs(title.duration_seconds - expected) > max(90, expected * 0.30):
                    return False, f"Title {title.id} duration does not match the selected episode runtime"
            used.update(keys)
            assigned_title_ids.add(title.id)
            old_path = Path(title.output_file or "")
            defer_rename = title.state == TitleState.TRANSCODING.value
            transcode_job = transcode_jobs.get(title.id)
            if transcode_job and transcode_job.output_file and (
                defer_rename or transcode_job.state == TranscodeState.COMPLETE.value
            ):
                new_path_base = Path(transcode_job.output_file)
            else:
                new_path_base = old_path
            if not old_path.exists() and not defer_rename:
                return False, f"Output file is missing for title {title.id}"
            suffix = (
                f"S{season_number:02d}E{episode_number:02d}-E{episode_end:02d}"
                if episode_end != episode_number
                else f"S{season_number:02d}E{episode_number:02d}"
            )
            new_path = new_path_base.with_name(
                f"{_safe_directory_name(_clean_disc_title(session.disc_title or 'Show'))} {suffix}.mkv"
            )
            plans.append((title, old_path, new_path, season_number, episode_number, episode_end, defer_rename))

        existing_paths = {
            old_path
            for _, old_path, _, _, _, _, defer_rename in plans
            if not defer_rename
        }
        for title, old_path, new_path, _, _, _, defer_rename in plans:
            if not defer_rename and new_path != old_path and new_path.exists() and new_path not in existing_paths:
                return False, f"Target filename already exists for title {title.id}"

        staged_paths: list[tuple[Path, Path, Path]] = []
        try:
            for index, (title, old_path, new_path, _, _, _, defer_rename) in enumerate(plans):
                if defer_rename or old_path == new_path:
                    continue
                temporary_path = old_path.with_name(
                    f".discfoundry-rename-{title.id}-{index}.tmp"
                )
                if temporary_path.exists():
                    raise FileExistsError(
                        f"Temporary rename path already exists for title {title.id}"
                    )
                old_path.rename(temporary_path)
                staged_paths.append((temporary_path, old_path, new_path))
            for temporary_path, _, new_path in staged_paths:
                temporary_path.rename(new_path)
        except OSError as exc:
            for temporary_path, old_path, new_path in reversed(staged_paths):
                try:
                    if temporary_path.exists():
                        temporary_path.rename(old_path)
                    elif new_path.exists() and not old_path.exists():
                        new_path.rename(old_path)
                except OSError:
                    logger.exception("Unable to roll back episode rename for %s", old_path)
            return False, f"Unable to rename episode files: {exc}"

        async with async_session() as db:
            for title in titles:
                result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                row = result.scalar_one()
                row.episode_excluded = row.id in excluded_ids
                if row.episode_excluded:
                    row.content_role = "special"
                    row.content_role_confidence = 1.0
                    row.content_role_evidence = json.dumps({
                        "source": "manual_episode_review",
                        "reason": "excluded from episode numbering",
                    })
                    metadata_result = await db.execute(
                        select(MetadataMatchRow).where(MetadataMatchRow.title_id == row.id)
                    )
                    metadata = metadata_result.scalar_one_or_none()
                    if metadata:
                        metadata.evidence_json = json.dumps({
                            "source": "manual_episode_review",
                            "role": "special",
                        })
                    assignment_result = await db.execute(
                        select(EpisodeAssignmentRow).where(
                            EpisodeAssignmentRow.title_id == row.id
                        )
                    )
                    assignment_row = assignment_result.scalar_one_or_none()
                    if assignment_row:
                        await db.delete(assignment_row)
            for title, _, new_path, season_number, episode_number, episode_end, defer_rename in plans:
                result = await db.execute(select(TitleRow).where(TitleRow.id == title.id))
                row = result.scalar_one()
                row.episode_excluded = False
                row.content_role = "episode"
                row.content_role_confidence = 1.0
                row.content_role_evidence = json.dumps({
                    "source": "manual_episode_review",
                })
                if not defer_rename:
                    row.name = new_path.stem
                    row.filename = str(new_path)
                    row.output_file = str(new_path)
                metadata_result = await db.execute(
                    select(MetadataMatchRow).where(MetadataMatchRow.title_id == row.id)
                )
                metadata = metadata_result.scalar_one_or_none()
                if metadata:
                    metadata.show_name = session.disc_title
                    metadata.season = season_number
                    metadata.episode = episode_number
                    metadata.episode_end = episode_end
                    metadata.tmdb_id = session.tmdb_id
                    metadata.confidence = 1.0
                    metadata.confirmed = True
                    metadata.evidence_json = json.dumps({
                        "source": "manual_episode_review",
                        "episode_assignment": {
                            "season": season_number,
                            "episode": episode_number,
                            "episode_end": episode_end,
                        },
                    })
                else:
                    db.add(MetadataMatchRow(
                        title_id=row.id,
                        show_name=session.disc_title,
                        season=season_number,
                        episode=episode_number,
                        episode_end=episode_end,
                        tmdb_id=session.tmdb_id,
                        confidence=1.0,
                        confirmed=True,
                        evidence_json=json.dumps({
                            "source": "manual_episode_review",
                            "episode_assignment": {
                                "season": season_number,
                                "episode": episode_number,
                                "episode_end": episode_end,
                            },
                        }),
                    ))
                assignment_result = await db.execute(
                    select(EpisodeAssignmentRow).where(
                        EpisodeAssignmentRow.title_id == row.id
                    )
                )
                assignment_row = assignment_result.scalar_one_or_none()
                assignment_evidence = json.dumps({
                    "source": "manual_episode_review",
                    "episode_assignment": {
                        "season": season_number,
                        "episode": episode_number,
                        "episode_end": episode_end,
                    },
                })
                if assignment_row:
                    assignment_row.show_name = session.disc_title or ""
                    assignment_row.season = season_number
                    assignment_row.episode = episode_number
                    assignment_row.episode_end = episode_end
                    assignment_row.confidence = 1.0
                    assignment_row.confirmed = True
                    assignment_row.source = "manual_review"
                    assignment_row.evidence_json = assignment_evidence
                    assignment_row.reviewed_at = datetime.now()
                else:
                    db.add(EpisodeAssignmentRow(
                        title_id=row.id,
                        show_name=session.disc_title or "",
                        season=season_number,
                        episode=episode_number,
                        episode_end=episode_end,
                        confidence=1.0,
                        confirmed=True,
                        source="manual_review",
                        evidence_json=assignment_evidence,
                        reviewed_at=datetime.now(),
                    ))
            fingerprint = _release_fingerprint(session, titles)
            fingerprint_result = await db.execute(
                select(ReleaseFingerprintRow).where(
                    ReleaseFingerprintRow.fingerprint == fingerprint
                )
            )
            fingerprint_row = fingerprint_result.scalar_one_or_none()
            assignment_data = json.dumps([
                {
                    "source_title_id": title.source_title_id,
                    "season": season_number,
                    "episode": episode_number,
                    "episode_end": episode_end,
                }
                for title, _, _, season_number, episode_number, episode_end, _ in plans
            ])
            if fingerprint_row:
                fingerprint_row.assignments = assignment_data
                fingerprint_row.confirmed = True
            else:
                db.add(ReleaseFingerprintRow(
                    fingerprint=fingerprint,
                    tmdb_id=session.tmdb_id,
                    media_type="tv",
                    show_name=session.disc_title,
                    assignments=assignment_data,
                    confirmed=True,
                ))
            await db.commit()
        await self._prepare_special_titles(session_id)
        await self._record_media_fingerprints(session_id)
        await self.log_event(
            "identify",
            "Episode assignments manually reviewed and applied",
            session_id=session_id,
        )
        return True, "Episode assignments applied"

    def _get_tmdb_season_candidates(self, tmdb_id: int) -> list[SeasonRecord]:
        candidates: list[SeasonRecord] = []
        season_count = self.metadata.get_show_season_count(tmdb_id) or 20
        for season_number in range(1, season_count + 1):
            data = self.metadata.get_show_season_info(tmdb_id, season_number)
            raw_episodes = data.get("episodes", []) if data else []
            episodes: list[dict[str, Any]] = (
                raw_episodes if isinstance(raw_episodes, list) else []
            )
            if not episodes:
                continue
            candidates.append({
                "season_number": season_number,
                "episodes": [
                    {
                        "episode_number": episode.get("episode_number"),
                        "name": episode.get("name"),
                        "runtime": episode.get("runtime"),
                    }
                    for episode in episodes
                ],
            })
        return candidates

    async def _rename_completed_transcode(self, title_id: int, output_file: str) -> None:
        async with async_session() as db:
            title_result = await db.execute(select(TitleRow).where(TitleRow.id == title_id))
            title = title_result.scalar_one_or_none()
            metadata_result = await db.execute(
                select(MetadataMatchRow).where(MetadataMatchRow.title_id == title_id)
            )
            metadata = metadata_result.scalar_one_or_none()
            if not title or not metadata:
                return

            if metadata.show_name and metadata.season is not None and metadata.episode is not None:
                episode_end = metadata.episode_end or metadata.episode
                suffix = (
                    f"S{metadata.season:02d}E{metadata.episode:02d}-E{episode_end:02d}"
                    if episode_end != metadata.episode
                    else f"S{metadata.season:02d}E{metadata.episode:02d}"
                )
                new_path = (
                    get_settings().transcode_dir
                    / "shows"
                    / (_safe_directory_name(_clean_disc_title(metadata.show_name)) or "unidentified")
                    / f"Season {metadata.season}"
                    / f"{_safe_directory_name(_clean_disc_title(metadata.show_name))} {suffix}.mkv"
                )
            elif metadata.movie_title:
                movie_title = (
                    f"{metadata.movie_title} ({metadata.year})"
                    if metadata.year
                    else metadata.movie_title
                )
                new_path = Path(output_file).with_name(f"{_safe_directory_name(movie_title)}.mkv")
            else:
                return

            old_path = Path(output_file)
            if new_path != old_path:
                if new_path.exists():
                    logger.warning("Transcode rename target already exists: %s", new_path)
                    return
                new_path.parent.mkdir(parents=True, exist_ok=True)
                old_path.rename(new_path)
                title.name = new_path.stem
                title.filename = str(new_path)
                title.output_file = str(new_path)
                job_result = await db.execute(
                    select(TranscodeJobRow).where(TranscodeJobRow.title_id == title_id)
                )
                job = job_result.scalar_one_or_none()
                if job:
                    job.output_file = str(new_path)
                await db.commit()

    async def _relocate_session_transcodes(self, session_id: str) -> None:
        """Move completed transcodes after a manual metadata reassignment."""
        settings = get_settings()
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.output_file.is_not(None),
                )
            )
            titles = list(result.scalars())

        for title in titles:
            if not title.output_file:
                continue
            await self._rename_completed_transcode(title.id, title.output_file)

        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.output_file.is_not(None),
                )
            )
            titles = list(result.scalars())

            for title in titles:
                if not title.output_file:
                    continue
                metadata_result = await db.execute(
                    select(MetadataMatchRow).where(MetadataMatchRow.title_id == title.id)
                )
                metadata = metadata_result.scalar_one_or_none()
                if not metadata:
                    continue

                if metadata.show_name:
                    media_type = "shows"
                    group_name = _clean_disc_title(metadata.show_name)
                elif metadata.movie_title:
                    media_type = "movies"
                    group_name = metadata.movie_title
                else:
                    continue

                target_dir = settings.transcode_dir / media_type / (
                    _safe_directory_name(group_name) or "unidentified"
                )
                if media_type == "shows" and metadata.season is not None:
                    target_dir /= f"Season {metadata.season}"

                old_path = Path(title.output_file)
                new_path = target_dir / old_path.name
                if old_path == new_path or not old_path.exists():
                    continue
                if new_path.exists():
                    logger.warning("Transcode relocation target already exists: %s", new_path)
                    continue

                try:
                    target_dir.mkdir(parents=True, exist_ok=True)
                    old_path.rename(new_path)
                except OSError:
                    logger.exception("Unable to relocate transcode %s", old_path)
                    continue

                old_name = str(old_path)
                new_name = str(new_path)
                title.output_file = new_name
                title.filename = new_name
                job_result = await db.execute(
                    select(TranscodeJobRow).where(TranscodeJobRow.title_id == title.id)
                )
                job = job_result.scalar_one_or_none()
                if job and job.output_file == old_name:
                    job.output_file = new_name
                publish_result = await db.execute(
                    select(PublishJobRow).where(PublishJobRow.title_id == title.id)
                )
                publish_job = publish_result.scalar_one_or_none()
                if publish_job and publish_job.source_file == old_name:
                    publish_job.source_file = new_name

            await db.commit()

    async def rip_title(self, session_id: str, title_id: int) -> None:
        async with async_session() as db:
            title_result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.id == title_id,
                )
            )
            title = title_result.scalar_one_or_none()
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            if not title or not session:
                return
            if session.state not in {
                DiscSessionState.DETECTED.value,
                DiscSessionState.SCANNING.value,
                DiscSessionState.SCANNED.value,
                DiscSessionState.RIPPING.value,
            }:
                return
            device = session.drive_device or ""
            title.state = TitleState.QUEUED.value
            await db.commit()

        await self.log_event(
            "rip",
            f"Rip queued for title {title_id}",
            session_id=session_id,
            title_id=title_id,
        )
        lock = self._rip_locks.setdefault(device, asyncio.Lock())
        async with lock:
            await self._rip_title_unlocked(session_id, title_id)

    async def _rip_title_unlocked(self, session_id: str, title_id: int) -> None:
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.id == title_id,
                )
            )
            title = result.scalar_one_or_none()
            if not title:
                return

            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            disc_session = session_result.scalar_one_or_none()
            device = disc_session.drive_device if disc_session and disc_session.drive_device else ""

            title.state = TitleState.RIPPING.value
            await db.commit()

        await self.log_event("rip", f"Rip started for title {title_id}", session_id=session_id, title_id=title_id)

        try:
            self._set_operation_progress(title_id, "rip", 0, 100)

            def rip_progress(line: str) -> None:
                parsed = self.makemkv.parse_progress_line(line)
                if parsed:
                    self._set_operation_progress(title_id, "rip", *parsed)

            rip_results: list[dict[str, object]] = []
            max_retries = min(5, max(0, get_settings().makemkv_rip_retries))
            for attempt_number in range(max_retries + 1):
                try:
                    rip_result = await asyncio.to_thread(
                        self.makemkv.rip_title,
                        title.source_title_id if title.source_title_id is not None else title.id,
                        device=device,
                        output_dir=str(get_settings().rip_dir / session_id),
                        progress_callback=rip_progress,
                        operation_id=session_id,
                    )
                except Exception as exc:
                    if session_id in self._aborted_sessions:
                        raise
                    rip_result = {
                        "returncode": None,
                        "elapsed_seconds": None,
                        "output_file": None,
                        "error": f"{type(exc).__name__}: {exc}",
                        "output_log": f"{type(exc).__name__}: {exc}",
                    }
                rip_results.append(cast(dict[str, object], rip_result))
                if rip_result.get("returncode") == 0 and rip_result.get("output_file"):
                    break
                if attempt_number < max_retries:
                    await self.log_event(
                        "rip",
                        f"Rip attempt {attempt_number + 1} failed for title {title_id}; retrying",
                        session_id=session_id,
                        title_id=title_id,
                    )

            rip_result = rip_results[-1]

            async with async_session() as db:
                result = await db.execute(
                    select(TitleRow).where(
                        TitleRow.session_id == session_id,
                        TitleRow.id == title_id,
                    )
                )
                title = result.scalar_one_or_none()
                if not title:
                    return

                for attempt_result in rip_results:
                    db.add(RipAttemptRow(
                        title_session_id=session_id,
                        title_id=title_id,
                        title_name=title.name,
                        playlist=title.playlist,
                        returncode=attempt_result.get("returncode"),
                        elapsed_seconds=attempt_result.get("elapsed_seconds"),
                        output_file=attempt_result.get("output_file"),
                        error=attempt_result.get("error"),
                        output_log=attempt_result.get("output_log"),
                    ))

                if rip_result.get("returncode") == 0 and rip_result.get("output_file"):
                    title.state = TitleState.RIPPED.value
                    title.filename = rip_result.get("output_file")  # pyright: ignore[reportAttributeAccessIssue]
                    title.output_file = rip_result.get("output_file")  # pyright: ignore[reportAttributeAccessIssue]
                else:
                    title.state = TitleState.FAILED.value
                    title.error = rip_result.get("error", "Rip failed")  # pyright: ignore[reportAttributeAccessIssue]
                    title.rip_attempts += len(rip_results)

                await db.commit()

            if rip_result.get("returncode") == 0 and rip_result.get("output_file"):
                await self.log_event("rip", f"Rip completed for title {title_id}", session_id=session_id, title_id=title_id)
            else:
                await self.log_event("rip", f"Rip failed for title {title_id}: {rip_result.get('error', 'unknown')}", session_id=session_id, title_id=title_id)

        except Exception as exc:
            aborted = session_id in self._aborted_sessions
            exception_message = f"{type(exc).__name__}: {exc}"
            if aborted and str(exc).startswith("MakeMKV operation aborted"):
                logger.info("Rip aborted for %s:%d", session_id, title_id)
                await self.log_event(
                    "rip",
                    f"Rip aborted for title {title_id}",
                    session_id=session_id,
                    title_id=title_id,
                )
            else:
                logger.exception("Rip failed for %s:%d", session_id, title_id)
                await self.log_event(
                    "rip",
                    f"Rip exception for title {title_id}: {exception_message}",
                    session_id=session_id,
                    title_id=title_id,
                    details={"device": device, "exception_type": type(exc).__name__},
                )
            async with async_session() as db:
                result = await db.execute(
                    select(TitleRow).where(
                        TitleRow.session_id == session_id,
                        TitleRow.id == title_id,
                    )
                )
                title = result.scalar_one_or_none()
                if title:
                    db.add(RipAttemptRow(
                        title_session_id=session_id,
                        title_id=title_id,
                        title_name=title.name,
                        playlist=title.playlist,
                        error=exception_message,
                        output_log=exception_message,
                    ))
                    title.state = (
                        TitleState.SKIPPED.value
                        if session_id in self._aborted_sessions
                        else TitleState.FAILED.value
                    )
                    title.error = (
                        "Aborted by user"
                        if session_id in self._aborted_sessions
                        else exception_message
                    )  # pyright: ignore[reportAttributeAccessIssue]
                    await db.commit()

    async def abort_session(self, session_id: str) -> bool:
        self._aborted_sessions.add(session_id)
        self.makemkv.abort(session_id)
        self.drive_manager.set_session_state(session_id, DriveState.IDLE)

        async with async_session() as db:
            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            if not session:
                return False

            session.state = DiscSessionState.FAILED.value
            titles_result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.state.in_([
                        TitleState.PENDING.value,
                        TitleState.RIPPING.value,
                    ]),
                )
            )
            for title in titles_result.scalars():
                title.state = TitleState.SKIPPED.value
                title.error = "Aborted by user"
            await db.commit()

        await self.log_event("rip", "Session aborted by user", session_id=session_id)
        return True

    async def verify_title(self, session_id: str, title_id: int) -> None:
        self.verification.compute_md5 = get_settings().verification_hash
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.id == title_id,
                )
            )
            title = result.scalar_one_or_none()
            if not title or not title.output_file:
                return

            title.state = TitleState.VERIFYING.value
            await db.commit()

        await self.log_event("verify", f"Verify started for title {title_id}", session_id=session_id, title_id=title_id)

        try:
            vr = self.verification.verify_file(title.output_file)

            async with async_session() as db:
                result = await db.execute(
                    select(TitleRow).where(
                        TitleRow.session_id == session_id,
                        TitleRow.id == title_id,
                    )
                )
                title = result.scalar_one_or_none()
                if not title:
                    return

                if vr.verified:
                    title.state = TitleState.VERIFIED.value

                    media = MediaFileRow(
                        title_id=title_id,
                        title_session_id=session_id,
                        filepath=vr.filepath,
                        filename=Path(vr.filepath).name,
                        file_size_bytes=Path(vr.filepath).stat().st_size if Path(vr.filepath).exists() else None,
                        container_format=vr.container_format,
                        video_codec=vr.video_codec,
                        video_profile=vr.video_profile,
                        video_width=vr.video_width,
                        video_height=vr.video_height,
                        video_bitrate=vr.video_bitrate,
                        video_scan_type=vr.video_scan_type,
                        audio_codec=vr.audio_codec,
                        audio_channels=vr.audio_channels,
                        audio_bitrate=vr.audio_bitrate,
                        duration_seconds=vr.duration_seconds,
                        frame_count=vr.frame_count,
                        md5_hash=vr.md5_hash,
                        verified=True,
                        verified_at=vr.verified_at,
                    )
                    db.add(media)
                else:
                    title.state = TitleState.VERIFY_FAILED.value
                    title.error = vr.error

                await db.commit()

            if vr.verified:
                await self.log_event("verify", f"Verify passed for title {title_id}", session_id=session_id, title_id=title_id)
            else:
                await self.log_event("verify", f"Verify failed for title {title_id}: {vr.error}", session_id=session_id, title_id=title_id)

        except Exception:
            logger.exception("Verify failed for %s:%d", session_id, title_id)
            await self.log_event("verify", f"Verify exception for title {title_id}", session_id=session_id, title_id=title_id)

    async def identify_title(self, session_id: str, title_id: int) -> None:
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(
                    TitleRow.session_id == session_id,
                    TitleRow.id == title_id,
                )
            )
            title = result.scalar_one_or_none()
            if not title:
                return

            title.state = TitleState.IDENTIFYING.value
            await db.commit()

            result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = result.scalar_one_or_none()
            disc_title = session.disc_title if session else "Unknown"

        await self.log_event("identify", f"Identify started for title {title_id}", session_id=session_id, title_id=title_id)

        try:
            match = self.metadata.identify_disc_with_context(
                disc_title or "Unknown",
                volume_label=(session.volume_label or "") if session else "",
                title_names=[title.name] if title.name else [],
                title_durations=[title.duration_seconds] if title.duration_seconds else [],
            )
            if match.show_name:
                match.show_name = _clean_disc_title(match.show_name)

            async with async_session() as db:
                result = await db.execute(
                    select(TitleRow).where(
                        TitleRow.session_id == session_id,
                        TitleRow.id == title_id,
                    )
                )
                title = result.scalar_one_or_none()
                if not title:
                    return

                title.state = TitleState.IDENTIFIED.value

                metadata_result = await db.execute(
                    select(MetadataMatchRow).where(
                        MetadataMatchRow.title_id == title_id
                    )
                )
                meta = metadata_result.scalar_one_or_none()
                values = {
                    "show_name": match.show_name,
                    "movie_title": match.movie_title,
                    "year": match.year,
                    "season": match.season,
                    "episode": match.episode,
                    "tmdb_id": match.tmdb_id,
                    "imdb_id": match.imdb_id,
                    "confidence": match.confidence,
                    "evidence_json": json.dumps({
                        **match.evidence_details,
                        "source": "metadata_identification",
                    }),
                }
                if meta:
                    for key, value in values.items():
                        setattr(meta, key, value)
                else:
                    db.add(MetadataMatchRow(title_id=title_id, **values))
                await db.commit()
            await self._record_media_fingerprints(session_id)
            await self._record_identification_outcome(
                session_id,
                status="identified" if match.tmdb_id else "unidentified",
                phase="title",
                reason=None if match.tmdb_id else "no_canonical_match",
                match=match,
                title_id=title_id,
            )

        except Exception:
            logger.exception("Identify failed for %s:%d", session_id, title_id)
            await self._record_identification_outcome(
                session_id,
                status="failure",
                phase="title",
                reason="identification_exception",
                title_id=title_id,
            )

    def queue_transcode(self, title_id: int) -> None:
        """Queue a transcode behind the configured concurrency limit."""
        self._background_tasks.append(
            asyncio.create_task(
                self.transcode_title(title_id, allow_unidentified_fallback=True)
            )
        )

    async def transcode_title(
        self,
        title_id: int,
        *,
        allow_unidentified_fallback: bool = False,
    ) -> None:
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(TitleRow.id == title_id)
            )
            title = result.scalar_one_or_none()
            if not title or not title.output_file:
                return

            session_id = title.session_id
            title.state = TitleState.TRANSCODING.value
            title.error = None

            settings = get_settings()
            input_file = title.output_file
            metadata_result = await db.execute(
                select(MetadataMatchRow).where(MetadataMatchRow.title_id == title_id)
            )
            metadata = metadata_result.scalar_one_or_none()
            session_result = await db.execute(
                select(DiscSessionRow).where(DiscSessionRow.id == session_id)
            )
            session = session_result.scalar_one_or_none()
            if session and session.media_type == "tv" and not allow_unidentified_fallback and (
                not metadata
                or not metadata.tmdb_id
                or not metadata.show_name
                or metadata.season is None
                or metadata.episode is None
            ):
                title.state = TitleState.IDENTIFIED.value
                title.error = "Waiting for confirmed episode assignment"
                await db.commit()
                await self.log_event(
                    "transcode",
                    f"Transcode held for title {title_id}: waiting for episode assignment",
                    session_id=session_id,
                    title_id=title_id,
                )
                return
            if session and session.media_type == "movie" and not allow_unidentified_fallback and (
                not metadata or not metadata.tmdb_id or not metadata.movie_title
            ):
                title.state = TitleState.IDENTIFIED.value
                title.error = "Waiting for confirmed movie identification"
                await db.commit()
                return
            show_name = metadata.show_name if metadata else None
            movie_title = metadata.movie_title if metadata else None
            season = metadata.season if metadata else None
            season_hint = _parse_season_hint([
                session.source_disc_title or "",
                session.volume_label or "",
                title.name or "",
            ]) if session else None
            if session and (session.media_type == "tv" or season_hint is not None):
                show_name = show_name or session.disc_title
                if season is None:
                    season = season_hint
            elif session and session.media_type == "movie":
                movie_title = movie_title or session.disc_title

            if show_name:
                media_type = "shows"
                group_name = show_name
            elif movie_title:
                media_type = "movies"
                group_name = movie_title
            else:
                media_type = "unidentified"
                group_name = title.name or Path(input_file).stem
            output_dir = settings.transcode_dir / media_type / (
                _safe_directory_name(group_name) or "unidentified"
            )
            if media_type == "shows" and season is not None:
                output_dir /= f"Season {season}"
            output_name = Path(input_file).stem + "_transcoded.mkv"
            output_file = str(output_dir / output_name)

            job_result = await db.execute(
                select(TranscodeJobRow).where(TranscodeJobRow.title_id == title_id)
            )
            job = job_result.scalar_one_or_none()
            if job is None:
                job = TranscodeJobRow(title_id=title_id)
                db.add(job)
            elif job.state != "complete" and job.output_file:
                try:
                    Path(job.output_file).unlink(missing_ok=True)
                except OSError:
                    logger.warning("Unable to remove interrupted transcode output %s", job.output_file)
            job.input_file = input_file
            job.output_file = output_file
            job.state = "pending"
            job.error = None
            job.elapsed_seconds = None
            await db.commit()

        await self.log_event(
            "transcode",
            f"Transcode queued for title {title_id}",
            session_id=session_id,
            title_id=title_id,
        )

        try:
            job_input_file = job.input_file
            job_output_file = job.output_file
            if not job_input_file or not job_output_file:
                return
            self._set_operation_progress(title_id, "transcode", 0, 100, status="queued")

            def transcode_progress(current: int, maximum: int) -> None:
                self._set_operation_progress(title_id, "transcode", current, maximum)

            async with self._get_transcode_semaphore():
                self._set_operation_progress(title_id, "transcode", 0, 100)
                async with async_session() as db:
                    encoding_q = await db.execute(
                        select(TranscodeJobRow).where(TranscodeJobRow.title_id == title_id)
                    )
                    encoding_job = encoding_q.scalar_one_or_none()
                    if not encoding_job:
                        return
                    encoding_job.state = TranscodeState.ENCODING.value
                    await db.commit()

                await self.log_event(
                    "transcode",
                    f"Transcode started for title {title_id}",
                    session_id=session_id,
                    title_id=title_id,
                )
                result = await asyncio.to_thread(
                    self.transcode.transcode,
                    job_input_file,
                    job_output_file,
                    progress_callback=transcode_progress,
                )

            async with async_session() as db:
                result_q = await db.execute(
                    select(TranscodeJobRow).where(TranscodeJobRow.title_id == title_id)
                )
                job = result_q.scalar_one_or_none()
                if not job:
                    return

                job.state = result.get("status", "failed")  # pyright: ignore[reportAttributeAccessIssue]
                job.elapsed_seconds = result.get("elapsed_seconds")  # pyright: ignore[reportAttributeAccessIssue]
                job.error = result.get("error")  # pyright: ignore[reportAttributeAccessIssue]

                title_q = await db.execute(
                    select(TitleRow).where(TitleRow.id == title_id)
                )
                title = title_q.scalar_one_or_none()
                if title:
                    if result.get("status") == "complete":
                        title.state = TitleState.TRANSCODED.value
                        title.error = str(result.get("warning")) if result.get("warning") else None
                        title.output_file = result.get("output_file")  # pyright: ignore[reportAttributeAccessIssue]
                    else:
                        title.state = TitleState.TRANSCODE_FAILED.value
                        title.error = result.get("error", "Transcode failed")  # pyright: ignore[reportAttributeAccessIssue]

                await db.commit()

            if result.get("status") == "complete":
                completed_output = result.get("output_file")
                if isinstance(completed_output, str) and completed_output:
                    await self._rename_completed_transcode(title_id, completed_output)
                await self.log_event(
                    "transcode",
                    f"Transcode completed for title {title_id}",
                    session_id=session_id,
                    title_id=title_id,
                )
            else:
                await self.log_event(
                    "transcode",
                    f"Transcode failed for title {title_id}",
                    session_id=session_id,
                    title_id=title_id,
                    details={
                        "error": result.get("error"),
                        "returncode": result.get("returncode"),
                        "input_file": job_input_file,
                        "output_file": job_output_file,
                    },
                )

        except Exception as exc:
            logger.exception("Transcode failed for title %d", title_id)
            await self.log_event(
                "transcode",
                f"Transcode exception for title {title_id}",
                session_id=session_id,
                title_id=title_id,
                details={
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )

    async def delete_unpublished_transcode(self, title_id: int) -> tuple[bool, str]:
        """Delete a completed, unpublished transcode and reset its title for retry."""
        settings = get_settings()
        async with async_session() as db:
            title_result = await db.execute(select(TitleRow).where(TitleRow.id == title_id))
            title = title_result.scalar_one_or_none()
            job_result = await db.execute(
                select(TranscodeJobRow).where(TranscodeJobRow.title_id == title_id)
            )
            job = job_result.scalar_one_or_none()
            publish_result = await db.execute(
                select(PublishJobRow).where(PublishJobRow.title_id == title_id)
            )
            publish_job = publish_result.scalar_one_or_none()

            if not title or title.state != TitleState.TRANSCODED.value or not job:
                return False, "Only completed transcodes can be deleted"
            if publish_job:
                return False, "Published or previously published transcodes cannot be deleted here"
            if job.state != TranscodeState.COMPLETE.value or not job.output_file:
                return False, "Transcode output is not complete"

            output_path = Path(job.output_file).resolve()
            transcode_root = settings.transcode_dir.resolve()
            try:
                output_path.relative_to(transcode_root)
            except ValueError:
                return False, "Transcode output is outside DiscFoundry storage"
            if output_path.exists() and not output_path.is_file():
                return False, "Transcode output is not a regular file"

            try:
                output_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Unable to delete transcode output %s: %s", output_path, exc)
                return False, f"Unable to delete transcode output: {exc}"

            for parent in (output_path.parent, output_path.parent.parent):
                try:
                    parent.rmdir()
                except OSError:
                    break

            source_path = Path(job.input_file)
            if source_path.is_file():
                title.output_file = job.input_file
                title.filename = job.input_file
                title.state = TitleState.DELETED.value
                title.error = "Transcode deleted manually"
            else:
                title.output_file = None
                title.filename = None
                title.state = TitleState.DELETED.value
                title.error = "Transcode output deleted manually; re-rip required"
            await db.delete(job)
            await db.commit()

        await self.log_event(
            "transcode",
            f"Deleted unpublished transcode for title {title_id}",
            session_id=title.session_id,
            title_id=title_id,
        )
        return True, "Transcode deleted"

    async def publish_title(self, title_id: int, library: str = "") -> None:
        async with async_session() as db:
            result = await db.execute(
                select(TitleRow).where(TitleRow.id == title_id)
            )
            title = result.scalar_one_or_none()
            if not title or not title.output_file:
                return

            metadata_result = await db.execute(
                select(MetadataMatchRow).where(MetadataMatchRow.title_id == title_id)
            )
            metadata = metadata_result.scalar_one_or_none()
            if title.state != TitleState.TRANSCODED.value or not metadata or not metadata.tmdb_id:
                logger.warning(
                    "Publish blocked for title %d: requires transcoding and valid identification",
                    title_id,
                )
                return

            title.state = TitleState.PUBLISHING.value

            job = PublishJobRow(
                title_id=title_id,
                source_file=title.output_file,
            )
            db.add(job)
            await db.commit()

        await self.log_event(
            "publish",
            f"Publish started for title {title_id}",
            session_id=title.session_id,
            title_id=title_id,
        )
        try:
            publish_session_id = title.session_id
            publish_library = library or ("TV Shows" if metadata.show_name else "Movies")
            pub_result = await asyncio.to_thread(
                self.publishing.publish_for_title,
                title.name or f"title_{title_id}",
                job.source_file,
                show_name=metadata.show_name,
                season=metadata.season,
                episode=metadata.episode,
                episode_end=metadata.episode_end,
                library=publish_library,
                tmdb_id=metadata.tmdb_id,
                imdb_id=metadata.imdb_id,
                year=metadata.year,
                trigger_refresh=False,
            )

            async with async_session() as db:
                job_q = await db.execute(
                    select(PublishJobRow).where(PublishJobRow.title_id == title_id)
                )
                job = job_q.scalar_one_or_none()
                if not job:
                    return

                job.state = pub_result.get("status", "failed")  # pyright: ignore[reportAttributeAccessIssue]
                job.target_path = pub_result.get("target_path")  # pyright: ignore[reportAttributeAccessIssue]
                job.error = pub_result.get("error")  # pyright: ignore[reportAttributeAccessIssue]

                title_q = await db.execute(
                    select(TitleRow).where(TitleRow.id == title_id)
                )
                title = title_q.scalar_one_or_none()
                if title:
                    if pub_result.get("status") == "complete":
                        title.state = TitleState.PUBLISHED.value
                    else:
                        title.state = TitleState.FAILED.value
                        title.error = pub_result.get("error", "Publish failed")  # pyright: ignore[reportAttributeAccessIssue]

                await db.commit()

            await self._refresh_session_if_publish_complete(
                publish_session_id,
                publish_library,
            )

            if pub_result.get("status") == "complete":
                source_path = Path(job.source_file)
                target_path_value = pub_result.get("target_path")
                target_path = Path(str(target_path_value)) if target_path_value else None
                if target_path and source_path != target_path:
                    try:
                        source_path.unlink()
                        logger.info("Removed published transcode source: %s", source_path)
                    except FileNotFoundError:
                        logger.info("Published transcode source already absent: %s", source_path)
                    except OSError:
                        logger.exception("Could not remove published transcode source: %s", source_path)
                await self.log_event(
                    "publish",
                    f"Publish completed for title {title_id}",
                    session_id=title.session_id if title else None,
                    title_id=title_id,
                )
            else:
                await self.log_event(
                    "publish",
                    f"Publish failed for title {title_id}",
                    session_id=title.session_id if title else None,
                    title_id=title_id,
                )

        except Exception:
            logger.exception("Publish failed for title %d", title_id)
            await self.log_event("publish", f"Publish exception for title {title_id}", title_id=title_id)

    async def _refresh_session_if_publish_complete(
        self,
        session_id: str,
        library: str,
    ) -> None:
        lock = self._publish_refresh_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            async with async_session() as db:
                pending_result = await db.execute(
                    select(TitleRow.id)
                    .join(MetadataMatchRow, MetadataMatchRow.title_id == TitleRow.id)
                    .where(
                        TitleRow.session_id == session_id,
                        TitleRow.state.in_([
                            TitleState.TRANSCODED.value,
                            TitleState.PUBLISHING.value,
                        ]),
                        MetadataMatchRow.tmdb_id.is_not(None),
                    )
                    .limit(1)
                )
                has_pending = pending_result.scalar_one_or_none() is not None
                if has_pending:
                    return

                title_result = await db.execute(
                    select(TitleRow.state).where(TitleRow.session_id == session_id)
                )
                title_states = list(title_result.scalars())
                if title_states and TitleState.PUBLISHED.value in title_states and all(
                    state in {TitleState.PUBLISHED.value, TitleState.SKIPPED.value}
                    for state in title_states
                ):
                    session_result = await db.execute(
                        select(DiscSessionRow).where(DiscSessionRow.id == session_id)
                    )
                    session = session_result.scalar_one_or_none()
                    if session:
                        session.state = DiscSessionState.PUBLISHED.value
                        await db.commit()

            refreshed = await asyncio.to_thread(self.publishing.refresh_library, library)
            await self.log_event(
                "publish",
                "Triggered Jellyfin refresh after session publish batch",
                session_id=session_id,
                details={"library": library, "refreshed": refreshed},
            )

    async def get_queue_status(self) -> QueueStatus:
        async with async_session() as db:
            total_rips = await db.execute(
                select(func.count()).select_from(TitleRow).where(
                    TitleRow.state.in_([
                        TitleState.PENDING.value,
                        TitleState.QUEUED.value,
                        TitleState.RIPPING.value,
                    ])
                )
            )
            active_rips = await db.execute(
                select(func.count()).select_from(TitleRow).where(
                    TitleRow.state == TitleState.RIPPING.value
                )
            )
            total_transcodes = await db.execute(
                select(func.count()).select_from(TranscodeJobRow).where(
                    TranscodeJobRow.state.in_([
                        TranscodeState.PENDING.value,
                        TranscodeState.ENCODING.value,
                    ])
                )
            )
            active_transcodes = await db.execute(
                select(func.count()).select_from(TranscodeJobRow).where(
                    TranscodeJobRow.state == TranscodeState.ENCODING.value
                )
            )

            return QueueStatus(
                total_rips=total_rips.scalar() or 0,
                active_rips=active_rips.scalar() or 0,
                total_transcodes=total_transcodes.scalar() or 0,
                active_transcodes=active_transcodes.scalar() or 0,
            )

    async def log_event(
        self,
        event_type: str,
        message: str,
        *,
        session_id: str | None = None,
        title_id: int | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        async with async_session() as db:
            if session_id:
                session_result = await db.execute(
                    select(DiscSessionRow.id).where(DiscSessionRow.id == session_id)
                )
                if session_result.scalar_one_or_none() is None:
                    logger.warning(
                        "Skipping event for missing session %s: %s",
                        session_id,
                        message,
                    )
                    return
            if title_id is not None:
                title_result = await db.execute(
                    select(TitleRow.id).where(TitleRow.id == title_id)
                )
                if title_result.scalar_one_or_none() is None:
                    logger.warning(
                        "Logging event without missing title %s: %s",
                        title_id,
                        message,
                    )
                    title_id = None
            event = EventRow(
                session_id=session_id,
                title_id=title_id,
                event_type=event_type,
                message=message,
                details=json.dumps(details, default=str) if details else None,
            )
            db.add(event)
            await db.commit()
        severity = "normal"
        lowered_message = message.lower()
        if any(marker in lowered_message for marker in ("failed", "failure", "error", "exception")):
            severity = "error"
        elif any(marker in lowered_message for marker in ("warning", "aborted", "skipped")):
            severity = "warning"
        await asyncio.to_thread(send_desktop_notification, event_type, message, severity)

    async def _record_identification_outcome(
        self,
        session_id: str,
        *,
        status: str,
        phase: str,
        reason: str | None = None,
        match: MetadataMatch | None = None,
        candidates: list[dict[str, Any]] | None = None,
        title_id: int | None = None,
    ) -> None:
        """Persist compact, machine-readable identification telemetry."""
        details: dict[str, object] = {
            "status": status,
            "phase": phase,
            "reason": reason,
            "confidence": match.confidence if match else 0.0,
            "tmdb_id": match.tmdb_id if match else None,
            "media_type": (
                "tv" if match and match.show_name
                else "movie" if match and match.movie_title
                else None
            ),
            "candidate_count": len(candidates or []),
            "aggressiveness": _identification_aggressiveness(),
            "candidates": [
                {
                    "tmdb_id": candidate.get("tmdb_id"),
                    "media_type": candidate.get("media_type"),
                    "title": candidate.get("title"),
                    "score": candidate.get("score"),
                    "matched_evidence": candidate.get("matched_evidence"),
                    "evidence_scores": candidate.get("evidence_scores", {}),
                }
                for candidate in (candidates or [])[:10]
            ],
        }
        await self.log_event(
            "identification_outcome",
            f"Identification {status} for {phase}",
            session_id=session_id,
            title_id=title_id,
            details=details,
        )


_coordinator: ApplicationCoordinator | None = None


def get_coordinator() -> ApplicationCoordinator:
    global _coordinator
    if _coordinator is None:
        _coordinator = ApplicationCoordinator()
    return _coordinator

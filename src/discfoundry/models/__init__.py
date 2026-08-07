from __future__ import annotations

import enum
import uuid
from datetime import datetime

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# State enums
# ---------------------------------------------------------------------------

class DriveState(str, enum.Enum):
    IDLE = "idle"
    SCANNING = "scanning"
    RIPPING = "ripping"
    TRANSCODING = "transcoding"
    EJECTING = "ejecting"
    ERROR = "error"
    OFFLINE = "offline"


class DiscSessionState(str, enum.Enum):
    DETECTED = "detected"
    SCANNING = "scanning"
    SCANNED = "scanned"
    RIPPING = "ripping"
    RIP_COMPLETE = "rip_complete"
    VERIFYING = "verifying"
    IDENTIFYING = "identifying"
    TRANSCODING = "transcoding"
    PUBLISHING = "publishing"
    COMPLETE = "complete"
    PUBLISHED = "published"
    FAILED = "failed"


class TitleState(str, enum.Enum):
    PENDING = "pending"
    QUEUED = "queued"
    RIPPING = "ripping"
    RIPPED = "ripped"
    VERIFYING = "verifying"
    VERIFIED = "verified"
    VERIFY_FAILED = "verify_failed"
    IDENTIFYING = "identifying"
    IDENTIFIED = "identified"
    TRANSCODING = "transcoding"
    TRANSCODED = "transcoded"
    TRANSCODE_FAILED = "transcode_failed"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    DELETED = "deleted"
    SKIPPED = "skipped"


class TranscodeState(str, enum.Enum):
    PENDING = "pending"
    ENCODING = "encoding"
    COMPLETE = "complete"
    FAILED = "failed"


class PublishState(str, enum.Enum):
    PENDING = "pending"
    PUBLISHING = "publishing"
    COMPLETE = "complete"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class DriveInfo(BaseModel):
    device: str
    name: str = ""
    type: str = "rom"
    brand: str | None = None
    model: str | None = None
    revision: str | None = None
    media_types: list[str] = Field(default_factory=list)
    speed: int | None = None
    state: DriveState = DriveState.IDLE
    disc_label: str | None = None
    current_session_id: str | None = None


class TitleInfo(BaseModel):
    id: int
    name: str | None = None
    chapters: int | None = None
    duration_text: str | None = None
    duration_seconds: int | None = None
    size_text: str | None = None
    size_bytes: int | None = None
    playlist: str | None = None
    segment_count: int | None = None
    segments: str | None = None
    filename: str | None = None


class RipResult(BaseModel):
    title_id: int
    filename: str | None = None
    playlist: str | None = None
    duration_seconds: int | None = None
    status: str
    returncode: int | None = None
    elapsed_seconds: float | None = None
    output_file: str | None = None
    error: str | None = None


class ScanResult(BaseModel):
    disc_title: str
    volume_id: str
    titles: list[TitleInfo]


class MetadataMatch(BaseModel):
    show_name: str | None = None
    movie_title: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None
    tmdb_id: int | None = None
    imdb_id: str | None = None
    confidence: float = 0.0
    evidence: list[str] = Field(default_factory=list)
    evidence_details: dict[str, object] = Field(default_factory=dict)
    candidate_count: int = 0


class EpisodeEvidence(BaseModel):
    """Explainable evidence supporting one episode mapping."""

    runtime: float | None = None
    weighted_score: float | None = None
    title_order: float | None = None
    continuity: float | None = None
    season_hint: float | None = None
    episode_hint: float | None = None
    source: str = "deterministic"


class EpisodeAssignment(BaseModel):
    """Validated episode mapping shared by automatic and manual review paths."""

    title_id: int
    season: int
    episode: int
    episode_end: int | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    confirmed: bool = False
    source: str = "deterministic"
    evidence: EpisodeEvidence = Field(default_factory=EpisodeEvidence)


class TranscodeResult(BaseModel):
    input_file: str
    output_file: str | None = None
    status: str
    elapsed_seconds: float | None = None
    error: str | None = None


class PipelineEvent(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    timestamp: datetime = Field(default_factory=datetime.now)
    session_id: str | None = None
    title_id: int | None = None
    event_type: str
    message: str
    details: dict[str, object] | None = None


class QueueStatus(BaseModel):
    total_rips: int = 0
    active_rips: int = 0
    total_transcodes: int = 0
    active_transcodes: int = 0
    total_publishes: int = 0
    active_publishes: int = 0


# ---------------------------------------------------------------------------
# LLM advisory schemas
# ---------------------------------------------------------------------------

class LLMAdvisoryRequest(BaseModel):
    """Incoming request for an LLM advisory call."""

    category: str
    untrusted: dict[str, str] | None = None
    trusted: dict[str, str] | None = None
    user_message: str | None = None
    session_id: str | None = None
    title_id: int | None = None
    profile_name: str = "reasoning_advisor"
    # Phase 2: error explanation and summary fields
    error_message: str | None = None
    error_context: dict[str, str] | None = None
    session_summary: dict[str, str] | None = None


class LLMAdvisoryResponse(BaseModel):
    """Response from the LLM advisory service."""

    model_config = ConfigDict(from_attributes=True)

    request_id: int
    state: str
    category: str
    response: dict[str, Any] | None = None
    model_name: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: float | None = None
    error: str | None = None


class LLMHealthResponse(BaseModel):
    """Health check response for the LLM subsystem."""

    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    status: str = "unknown"
    latency_ms: float | None = None
    models_available: list[str] = Field(default_factory=list)
    error: str | None = None

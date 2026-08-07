from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from typing import AsyncGenerator, AsyncIterator

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Integer, String, Text, delete, insert, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from discfoundry.config import apply_database_settings, database_settings_values, get_settings


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# ORM models – SQLAlchemy 2.0 Mapped[] style
# ---------------------------------------------------------------------------

class DriveRow(Base):
    __tablename__ = "drives"

    device: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    state: Mapped[str] = mapped_column(String(32), default="idle")
    disc_label: Mapped[str | None] = mapped_column(String(255))
    current_session_id: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class DiscSessionRow(Base):
    __tablename__ = "disc_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    drive_device: Mapped[str | None] = mapped_column(String(64), ForeignKey("drives.device"))
    volume_label: Mapped[str | None] = mapped_column(String(255))
    disc_title: Mapped[str | None] = mapped_column(String(255))
    source_disc_title: Mapped[str | None] = mapped_column(String(255))
    volume_id: Mapped[str | None] = mapped_column(String(255))
    disc_fingerprint: Mapped[str | None] = mapped_column(String(128), index=True)
    poster_url: Mapped[str | None] = mapped_column(String(512))
    tmdb_id: Mapped[int | None] = mapped_column()
    season: Mapped[int | None] = mapped_column()
    imdb_id: Mapped[str | None] = mapped_column(String(32))
    media_type: Mapped[str | None] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(32), default="detected")
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    titles: Mapped[list[TitleRow]] = relationship("TitleRow", back_populates="session", lazy="selectin")
    events: Mapped[list[EventRow]] = relationship("EventRow", back_populates="session", lazy="selectin")


class TitleRow(Base):
    __tablename__ = "disc_titles"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_title_id: Mapped[int | None] = mapped_column()
    session_id: Mapped[str] = mapped_column(String(64), ForeignKey("disc_sessions.id"))
    name: Mapped[str | None] = mapped_column(String(255))
    chapters: Mapped[int | None] = mapped_column()
    duration_text: Mapped[str | None] = mapped_column(String(32))
    duration_seconds: Mapped[int | None] = mapped_column()
    size_text: Mapped[str | None] = mapped_column(String(32))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    playlist: Mapped[str | None] = mapped_column(String(128))
    segment_count: Mapped[int | None] = mapped_column()
    segments: Mapped[str | None] = mapped_column(String(255))
    filename: Mapped[str | None] = mapped_column(String(512))
    output_file: Mapped[str | None] = mapped_column(String(1024))
    episode_excluded: Mapped[bool] = mapped_column(default=False, nullable=False)
    content_role: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    content_role_confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    content_role_evidence: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(32), default="pending")
    rip_attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    session: Mapped[DiscSessionRow] = relationship("DiscSessionRow", back_populates="titles")
    media_file: Mapped[MediaFileRow | None] = relationship("MediaFileRow", back_populates="title", uselist=False, lazy="selectin")
    transcode_job: Mapped[TranscodeJobRow | None] = relationship("TranscodeJobRow", back_populates="title", uselist=False, lazy="selectin")
    publish_job: Mapped[PublishJobRow | None] = relationship("PublishJobRow", back_populates="title", uselist=False, lazy="selectin")
    metadata_match: Mapped[MetadataMatchRow | None] = relationship("MetadataMatchRow", back_populates="title", uselist=False, lazy="selectin")
    episode_assignment: Mapped[EpisodeAssignmentRow | None] = relationship("EpisodeAssignmentRow", back_populates="title", uselist=False, lazy="selectin")


class MediaFileRow(Base):
    __tablename__ = "media_files"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("disc_titles.id"), unique=True)
    title_session_id: Mapped[str] = mapped_column(String(64))
    filepath: Mapped[str] = mapped_column(String(1024))
    filename: Mapped[str | None] = mapped_column(String(512))
    file_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    container_format: Mapped[str | None] = mapped_column(String(32))
    video_codec: Mapped[str | None] = mapped_column(String(64))
    video_profile: Mapped[str | None] = mapped_column(String(64))
    video_width: Mapped[int | None] = mapped_column()
    video_height: Mapped[int | None] = mapped_column()
    video_bitrate: Mapped[int | None] = mapped_column()
    video_scan_type: Mapped[str | None] = mapped_column(String(32))
    audio_codec: Mapped[str | None] = mapped_column(String(64))
    audio_channels: Mapped[int | None] = mapped_column()
    audio_bitrate: Mapped[int | None] = mapped_column()
    duration_seconds: Mapped[int | None] = mapped_column()
    frame_count: Mapped[int | None] = mapped_column()
    md5_hash: Mapped[str | None] = mapped_column(String(128))
    sha256_hash: Mapped[str | None] = mapped_column(String(256))
    verified: Mapped[bool] = mapped_column(default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    verify_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)

    title: Mapped[TitleRow] = relationship("TitleRow", back_populates="media_file")


class RipAttemptRow(Base):
    __tablename__ = "rip_attempts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title_session_id: Mapped[str] = mapped_column(String(64))
    title_id: Mapped[int] = mapped_column()
    title_name: Mapped[str | None] = mapped_column(String(255))
    playlist: Mapped[str | None] = mapped_column(String(128))
    returncode: Mapped[int | None] = mapped_column()
    elapsed_seconds: Mapped[float | None] = mapped_column(Float)
    output_file: Mapped[str | None] = mapped_column(String(1024))
    error: Mapped[str | None] = mapped_column(Text)
    output_log: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)


class TranscodeJobRow(Base):
    __tablename__ = "transcode_jobs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("disc_titles.id"), unique=True)
    input_file: Mapped[str] = mapped_column(String(1024))
    output_file: Mapped[str | None] = mapped_column(String(1024))
    preset: Mapped[str] = mapped_column(String(128), default="slow")
    encoder: Mapped[str] = mapped_column(String(128), default="x265_10bit")
    quality: Mapped[int] = mapped_column(default=20)
    state: Mapped[str] = mapped_column(String(32), default="pending")
    elapsed_seconds: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    title: Mapped[TitleRow] = relationship("TitleRow", back_populates="transcode_job")


class PublishJobRow(Base):
    __tablename__ = "publish_jobs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("disc_titles.id"), unique=True)
    source_file: Mapped[str] = mapped_column(String(1024))
    target_path: Mapped[str | None] = mapped_column(String(1024))
    library_id: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32), default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    title: Mapped[TitleRow] = relationship("TitleRow", back_populates="publish_job")


class MetadataMatchRow(Base):
    __tablename__ = "metadata_matches"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("disc_titles.id"), unique=True)
    show_name: Mapped[str | None] = mapped_column(String(255))
    movie_title: Mapped[str | None] = mapped_column(String(255))
    year: Mapped[int | None] = mapped_column()
    season: Mapped[int | None] = mapped_column()
    episode: Mapped[int | None] = mapped_column()
    episode_end: Mapped[int | None] = mapped_column()
    tmdb_id: Mapped[int | None] = mapped_column()
    imdb_id: Mapped[str | None] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    confirmed: Mapped[bool] = mapped_column(default=False)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)

    title: Mapped[TitleRow] = relationship("TitleRow", back_populates="metadata_match")


class EpisodeAssignmentRow(Base):
    __tablename__ = "episode_assignments"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("disc_titles.id"), unique=True)
    show_name: Mapped[str] = mapped_column(String(255))
    season: Mapped[int] = mapped_column()
    episode: Mapped[int] = mapped_column()
    episode_end: Mapped[int | None] = mapped_column()
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    confirmed: Mapped[bool] = mapped_column(default=False, nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="deterministic")
    evidence_json: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)

    title: Mapped[TitleRow] = relationship("TitleRow", back_populates="episode_assignment")


class ReleaseFingerprintRow(Base):
    __tablename__ = "release_fingerprints"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    content_fingerprint: Mapped[str | None] = mapped_column(String(128), index=True)
    tmdb_id: Mapped[int] = mapped_column()
    media_type: Mapped[str] = mapped_column(String(32))
    show_name: Mapped[str | None] = mapped_column(String(255))
    season: Mapped[int | None] = mapped_column()
    assignments: Mapped[str] = mapped_column(Text)
    confirmed: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)


class MediaFingerprintRow(Base):
    """Stable identity learned from a confirmed disc, movie, or episode."""

    __tablename__ = "media_fingerprints"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    content_fingerprint: Mapped[str | None] = mapped_column(String(128), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64))
    title_id: Mapped[int | None] = mapped_column()
    tmdb_id: Mapped[int | None] = mapped_column()
    imdb_id: Mapped[str | None] = mapped_column(String(32))
    media_type: Mapped[str | None] = mapped_column(String(32))
    title: Mapped[str | None] = mapped_column(String(255))
    year: Mapped[int | None] = mapped_column()
    season: Mapped[int | None] = mapped_column()
    episode: Mapped[int | None] = mapped_column()
    episode_end: Mapped[int | None] = mapped_column()
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    confirmed: Mapped[bool] = mapped_column(default=False, nullable=False)
    evidence_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    session_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("disc_sessions.id"))
    title_id: Mapped[int | None] = mapped_column()
    event_type: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)

    session: Mapped[DiscSessionRow | None] = relationship("DiscSessionRow", back_populates="events")


class LLMRequestRow(Base):
    __tablename__ = "llm_requests"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    request_type: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32), default="requested")
    context: Mapped[str | None] = mapped_column(Text)
    prompt: Mapped[str | None] = mapped_column(Text)
    response_text: Mapped[str | None] = mapped_column(Text)
    response_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(String(128))
    provider_id: Mapped[str | None] = mapped_column(String(64))
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    session_id: Mapped[str | None] = mapped_column(String(64))
    title_id: Mapped[int | None] = mapped_column()
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


class LLMRecommendationRow(Base):
    __tablename__ = "llm_recommendations"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("llm_requests.id"))
    rec_type: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(128))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    reasoning: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[str | None] = mapped_column(Text)
    accepted: Mapped[bool | None] = mapped_column()
    session_id: Mapped[str | None] = mapped_column(String(64))
    title_id: Mapped[int | None] = mapped_column()
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now)

    request: Mapped[LLMRequestRow] = relationship("LLMRequestRow")


class SettingsRow(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

_engine = None
_session_factory = None

HISTORY_TABLES = frozenset({
    "llm_recommendations", "events", "publish_jobs", "transcode_jobs",
    "metadata_matches", "episode_assignments", "media_files", "rip_attempts",
    "media_fingerprints",
    "llm_requests", "disc_titles", "disc_sessions",
})
MIGRATION_TABLES = tuple(Base.metadata.tables)


def _migrate_schema(connection) -> None:
    title_columns = {
        column["name"]
        for column in inspect(connection).get_columns("disc_titles")
    }
    if "source_title_id" not in title_columns:
        connection.execute(
            text("ALTER TABLE disc_titles ADD COLUMN source_title_id INTEGER")
        )
    if "episode_excluded" not in title_columns:
        connection.execute(
            text("ALTER TABLE disc_titles ADD COLUMN episode_excluded BOOLEAN NOT NULL DEFAULT FALSE")
        )
    if "content_role" not in title_columns:
        connection.execute(
            text("ALTER TABLE disc_titles ADD COLUMN content_role VARCHAR(32) NOT NULL DEFAULT 'unknown'")
        )
    if "content_role_confidence" not in title_columns:
        connection.execute(
            text("ALTER TABLE disc_titles ADD COLUMN content_role_confidence FLOAT NOT NULL DEFAULT 0")
        )
    if "content_role_evidence" not in title_columns:
        connection.execute(
            text("ALTER TABLE disc_titles ADD COLUMN content_role_evidence TEXT")
        )
    session_columns = {
        column["name"]
        for column in inspect(connection).get_columns("disc_sessions")
    }
    if "poster_url" not in session_columns:
        connection.execute(
            text("ALTER TABLE disc_sessions ADD COLUMN poster_url VARCHAR(512)")
        )
    if "tmdb_id" not in session_columns:
        connection.execute(
            text("ALTER TABLE disc_sessions ADD COLUMN tmdb_id INTEGER")
        )
    if "season" not in session_columns:
        connection.execute(
            text("ALTER TABLE disc_sessions ADD COLUMN season INTEGER")
        )
    if "imdb_id" not in session_columns:
        connection.execute(
            text("ALTER TABLE disc_sessions ADD COLUMN imdb_id VARCHAR(32)")
        )
    if "source_disc_title" not in session_columns:
        connection.execute(
            text("ALTER TABLE disc_sessions ADD COLUMN source_disc_title VARCHAR(255)")
        )
    if "disc_fingerprint" not in session_columns:
        connection.execute(
            text("ALTER TABLE disc_sessions ADD COLUMN disc_fingerprint VARCHAR(128)")
        )
    metadata_columns = {
        column["name"]
        for column in inspect(connection).get_columns("metadata_matches")
    }
    if "episode_end" not in metadata_columns:
        connection.execute(
            text("ALTER TABLE metadata_matches ADD COLUMN episode_end INTEGER")
        )
    if "evidence_json" not in metadata_columns:
        connection.execute(
            text("ALTER TABLE metadata_matches ADD COLUMN evidence_json TEXT")
        )
    if "imdb_id" not in metadata_columns:
        connection.execute(
            text("ALTER TABLE metadata_matches ADD COLUMN imdb_id VARCHAR(32)")
        )
    assignment_columns = {
        column["name"]
        for column in inspect(connection).get_columns("episode_assignments")
    }
    if "episode_end" not in assignment_columns:
        connection.execute(text("ALTER TABLE episode_assignments ADD COLUMN episode_end INTEGER"))
    if "confidence" not in assignment_columns:
        connection.execute(text("ALTER TABLE episode_assignments ADD COLUMN confidence FLOAT NOT NULL DEFAULT 0"))
    if "confirmed" not in assignment_columns:
        connection.execute(text("ALTER TABLE episode_assignments ADD COLUMN confirmed BOOLEAN NOT NULL DEFAULT FALSE"))
    if "source" not in assignment_columns:
        connection.execute(text("ALTER TABLE episode_assignments ADD COLUMN source VARCHAR(64) NOT NULL DEFAULT 'deterministic'"))
    if "evidence_json" not in assignment_columns:
        connection.execute(text("ALTER TABLE episode_assignments ADD COLUMN evidence_json TEXT"))
    if "reviewed_at" not in assignment_columns:
        datetime_type = DateTime().compile(dialect=connection.dialect)
        connection.execute(text(
            f"ALTER TABLE episode_assignments ADD COLUMN reviewed_at {datetime_type}"
        ))
    release_columns = {
        column["name"]
        for column in inspect(connection).get_columns("release_fingerprints")
    }
    if "content_fingerprint" not in release_columns:
        connection.execute(
            text("ALTER TABLE release_fingerprints ADD COLUMN content_fingerprint VARCHAR(128)")
        )
    if "confirmed" not in release_columns:
        connection.execute(
            text("ALTER TABLE release_fingerprints ADD COLUMN confirmed BOOLEAN NOT NULL DEFAULT FALSE")
        )
    media_fingerprint_columns = {
        column["name"]
        for column in inspect(connection).get_columns("media_fingerprints")
    }
    if "content_fingerprint" not in media_fingerprint_columns:
        connection.execute(
            text("ALTER TABLE media_fingerprints ADD COLUMN content_fingerprint VARCHAR(128)")
        )
    if "confirmed" not in media_fingerprint_columns:
        connection.execute(
            text("ALTER TABLE media_fingerprints ADD COLUMN confirmed BOOLEAN NOT NULL DEFAULT FALSE")
        )


async def init_db() -> None:
    global _engine, _session_factory
    settings = get_settings()
    if _engine is not None:
        await close_db()
    _engine = create_async_engine(settings.resolved_database_url, echo=False)
    _session_factory = async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        await conn.run_sync(_migrate_schema)
    await load_database_settings()


async def load_database_settings() -> None:
    """Load persisted runtime settings, importing legacy env values once."""
    if _session_factory is None:
        return
    async with _session_factory() as session:
        result = await session.execute(select(SettingsRow))
        rows = list(result.scalars())
        if rows:
            apply_database_settings({row.key: row.value or "null" for row in rows})
            return

    await save_database_settings()


async def save_database_settings() -> None:
    """Replace persisted runtime settings with the current configuration."""
    if _session_factory is None:
        return
    values = database_settings_values()
    async with _session_factory() as session:
        await session.execute(delete(SettingsRow))
        session.add_all([
            SettingsRow(key=key, value=value)
            for key, value in values.items()
        ])
        await session.commit()


def _postgres_database_url(settings) -> str:
    from sqlalchemy.engine import URL

    return URL.create(
        "postgresql+psycopg",
        username=settings.postgres_username,
        password=settings.postgres_password,
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_database,
    ).render_as_string(hide_password=False)


async def setup_postgres(*, migrate_sqlite: bool = True) -> dict[str, object]:
    """Create/configure PostgreSQL and optionally copy the local SQLite data."""
    from sqlalchemy.engine import URL

    settings = get_settings()
    if not settings.postgres_host or not settings.postgres_username:
        raise ValueError("PostgreSQL host and username are required")

    admin_url = URL.create(
        "postgresql+psycopg",
        username=settings.postgres_username,
        password=settings.postgres_password,
        host=settings.postgres_host,
        port=settings.postgres_port,
        database="postgres",
    ).render_as_string(hide_password=False)
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin_engine.connect() as conn:
            exists = await conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": settings.postgres_database},
            )
            if exists.scalar_one_or_none() is None:
                identifier = settings.postgres_database.replace('"', '""')
                await conn.execute(text(f'CREATE DATABASE "{identifier}"'))
    finally:
        await admin_engine.dispose()

    target_engine = create_async_engine(_postgres_database_url(settings), echo=False)
    migrated_rows = 0
    source_had_data = False
    target_had_data = False
    try:
        async with target_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

            def migrate_postgres_types(connection) -> None:
                if connection.dialect.name != "postgresql":
                    return
                connection.execute(text(
                    "ALTER TABLE disc_titles ALTER COLUMN size_bytes TYPE BIGINT"
                ))
                connection.execute(text(
                    "ALTER TABLE media_files ALTER COLUMN file_size_bytes TYPE BIGINT"
                ))

            await conn.run_sync(migrate_postgres_types)
        target_had_data = await _has_database_data(target_engine)

        source_engine = create_async_engine(settings.sqlite_database_url, echo=False)
        try:
            await _ensure_schema(source_engine)
            source_had_data = await _has_database_data(source_engine)
            if migrate_sqlite and source_had_data and not target_had_data:
                migrated_rows = await _copy_database(source_engine, target_engine)
        finally:
            await source_engine.dispose()
    finally:
        await target_engine.dispose()

    settings.database_backend = "postgres"
    return {
        "migrated_rows": migrated_rows,
        "sqlite_had_data": source_had_data,
        "postgres_had_data": target_had_data,
    }


async def switch_to_sqlite(*, migrate_postgres: bool = True) -> dict[str, object]:
    """Optionally copy PostgreSQL data back before activating SQLite."""
    settings = get_settings()
    if settings.database_backend != "postgres":
        settings.database_backend = "sqlite"
        return {"migrated_rows": 0, "postgres_had_data": False}

    postgres_engine = create_async_engine(_postgres_database_url(settings), echo=False)
    sqlite_engine = create_async_engine(settings.sqlite_database_url, echo=False)
    migrated_rows = 0
    postgres_had_data = False
    try:
        await _ensure_schema(sqlite_engine)
        postgres_had_data = await _has_database_data(postgres_engine)
        if migrate_postgres and postgres_had_data:
            await _clear_migration_data(sqlite_engine)
            migrated_rows = await _copy_database(postgres_engine, sqlite_engine)
    finally:
        await postgres_engine.dispose()
        await sqlite_engine.dispose()

    settings.database_backend = "sqlite"
    return {
        "migrated_rows": migrated_rows,
        "postgres_had_data": postgres_had_data,
    }


async def _ensure_schema(engine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_schema)


async def _has_database_data(engine) -> bool:
    async with engine.connect() as conn:
        for table_name in MIGRATION_TABLES:
            count = await conn.execute(text(f'SELECT COUNT(*) FROM "{table_name}"'))
            if count.scalar_one() > 0:
                return True
    return False


async def _copy_database(source_engine, target_engine) -> int:
    rows_copied = 0
    async with source_engine.connect() as source, target_engine.begin() as target:
        for table in Base.metadata.sorted_tables:
            if table.name not in MIGRATION_TABLES:
                continue
            rows = (await source.execute(select(table))).mappings().all()
            if not rows:
                continue
            if table.name == "disc_sessions":
                drive_devices = {
                    str(row["drive_device"])
                    for row in rows
                    if row.get("drive_device")
                }
                if drive_devices:
                    existing_drives = await target.execute(select(DriveRow.device))
                    known_devices = set(existing_drives.scalars())
                    missing_drives = drive_devices - known_devices
                    if missing_drives:
                        await target.execute(
                            insert(DriveRow),
                            [
                                {
                                    "device": device,
                                    "name": "",
                                    "state": "idle",
                                }
                                for device in missing_drives
                            ],
                        )
            await target.execute(table.insert(), [dict(row) for row in rows])
            rows_copied += len(rows)

        # Explicit IDs were copied, so advance PostgreSQL sequences past them.
        if target.dialect.name == "postgresql":
            for table in Base.metadata.sorted_tables:
                if table.name not in MIGRATION_TABLES:
                    continue
                for column in table.primary_key.columns:
                    if isinstance(column.type, Integer) and column.autoincrement:
                        await target.execute(text(
                            "SELECT setval(pg_get_serial_sequence(:table_name, :column_name), "
                            "COALESCE((SELECT MAX(\"" + column.name + "\") FROM \"" + table.name + "\"), 1), "
                            "EXISTS (SELECT 1 FROM \"" + table.name + "\"))"
                        ), {"table_name": table.name, "column_name": column.name})
    return rows_copied


async def _clear_migration_data(engine) -> None:
    async with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name in MIGRATION_TABLES:
                await conn.execute(delete(table))


async def clear_database_history() -> None:
    """Clear history in the active store and the configured local SQLite store."""
    settings = get_settings()
    engines = []
    if _engine is not None:
        engines.append(_engine)
    if settings.database_backend != "postgres" and settings.postgres_host and settings.postgres_username:
        postgres_engine = create_async_engine(_postgres_database_url(settings), echo=False)
        engines.append(postgres_engine)
    if settings.database_backend == "postgres":
        sqlite_engine = create_async_engine(settings.sqlite_database_url, echo=False)
        engines.append(sqlite_engine)
    try:
        for engine in engines:
            # A secondary store may predate newer tables such as the learned
            # fingerprint index. Bring it up to the current schema before
            # issuing deletes during a reset.
            await _ensure_schema(engine)
            async with engine.begin() as conn:
                # Delete dependents before their parent rows. PostgreSQL enforces
                # the foreign keys that SQLite may leave disabled by default.
                for table in reversed(Base.metadata.sorted_tables):
                    if table.name in HISTORY_TABLES:
                        await conn.execute(delete(table))
    finally:
        for engine in engines[1:]:
            await engine.dispose()


@asynccontextmanager
async def async_session() -> AsyncIterator[AsyncSession]:
    """Context-managed database session for direct use."""
    if _session_factory is None:
        await init_db()
    assert _session_factory is not None
    async with _session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields a session (auto-commits on success)."""
    if _session_factory is None:
        await init_db()
    assert _session_factory is not None
    async with _session_factory() as session:
        yield session


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None

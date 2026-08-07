from __future__ import annotations

import pytest
from typing import cast
from sqlalchemy import event, func, inspect, select
from sqlalchemy.ext.asyncio import AsyncEngine

from discfoundry import database
from discfoundry.config import apply_database_settings, database_settings_values, get_settings


def test_database_settings_exclude_bootstrap_values() -> None:
    settings = get_settings()
    values = database_settings_values(settings)

    assert "data_dir" not in values
    assert "database_backend" not in values
    assert "postgres_password" not in values
    assert values["handbrake_preset"] == '"slow"'

    original = settings.handbrake_preset
    try:
        apply_database_settings({"handbrake_preset": '"fast"'}, settings)
        assert settings.handbrake_preset == "fast"
    finally:
        settings.handbrake_preset = original


@pytest.mark.anyio
async def test_clear_database_history_deletes_children_before_parents(tmp_path) -> None:
    settings = get_settings()
    original_settings = (
        settings.database_backend,
        settings.database_url,
        settings.data_dir,
        settings.postgres_host,
        settings.postgres_username,
        settings.postgres_password,
    )
    settings.database_backend = "sqlite"
    settings.database_url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    settings.data_dir = tmp_path
    settings.postgres_host = ""
    settings.postgres_username = ""
    settings.postgres_password = ""
    await database.close_db()
    await database.init_db()

    try:
        assert database._engine is not None
        engine = database._engine

        @event.listens_for(engine.sync_engine, "connect")
        def enable_foreign_keys(dbapi_connection, connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        await engine.dispose()  # pyright: ignore[reportGeneralTypeIssues]
        async with database.async_session() as db:
            db.add(database.DriveRow(device="/dev/sr1", state="idle"))
            await db.flush()
            db.add(database.DiscSessionRow(
                id="session-1", drive_device="/dev/sr1", state="complete"
            ))
            await db.flush()
            db.add(database.TitleRow(id=1, session_id="session-1", state="published"))
            db.add(database.EventRow(session_id="session-1", event_type="test", message="event"))
            db.add(database.LLMRequestRow(id=1, request_type="test"))
            await db.flush()
            db.add(database.LLMRecommendationRow(
                request_id=1, rec_type="test", action="none"
            ))

        await database.clear_database_history()

        async with database.async_session() as db:
            for model in (
                database.DiscSessionRow,
                database.TitleRow,
                database.EventRow,
                database.LLMRequestRow,
                database.LLMRecommendationRow,
            ):
                result = await db.execute(select(func.count()).select_from(model))
                assert result.scalar_one() == 0
            result = await db.execute(select(func.count()).select_from(database.DriveRow))
            assert result.scalar_one() == 1
    finally:
        await database.close_db()
        (
            settings.database_backend,
            settings.database_url,
            settings.data_dir,
            settings.postgres_host,
            settings.postgres_username,
            settings.postgres_password,
        ) = original_settings


@pytest.mark.anyio
async def test_clear_database_history_creates_new_history_tables_before_reset(tmp_path) -> None:
    settings = get_settings()
    original = (settings.database_backend, settings.database_url, settings.data_dir)
    settings.database_backend = "sqlite"
    settings.database_url = f"sqlite+aiosqlite:///{tmp_path / 'reset.db'}"
    settings.data_dir = tmp_path
    await database.close_db()
    await database.init_db()

    try:
        async with database.async_session() as db:
            db.add(database.MediaFingerprintRow(
                fingerprint="disc-fingerprint",
                kind="disc",
            ))
        await database.clear_database_history()
        async with database.async_session() as db:
            result = await db.execute(select(database.MediaFingerprintRow))
            assert result.scalars().all() == []
    finally:
        await database.close_db()
        settings.database_backend, settings.database_url, settings.data_dir = original


@pytest.mark.anyio
async def test_database_settings_round_trip(tmp_path) -> None:
    settings = get_settings()
    original = (settings.database_backend, settings.database_url, settings.data_dir, settings.handbrake_preset)
    settings.database_backend = "sqlite"
    settings.database_url = f"sqlite+aiosqlite:///{tmp_path / 'settings.db'}"
    settings.data_dir = tmp_path
    settings.handbrake_preset = "fast"
    await database.close_db()
    await database.init_db()

    try:
        settings.handbrake_preset = "slow"
        await database.load_database_settings()
        assert settings.handbrake_preset == "fast"

        async with database.async_session() as db:
            rows = (await db.execute(select(database.SettingsRow))).scalars().all()
            keys = {row.key for row in rows}
        assert "handbrake_preset" in keys
        assert "database_backend" not in keys
    finally:
        await database.close_db()
        settings.database_backend, settings.database_url, settings.data_dir, settings.handbrake_preset = original


@pytest.mark.anyio
async def test_migrates_legacy_release_fingerprint_schema(tmp_path) -> None:
    settings = get_settings()
    original = (settings.database_backend, settings.database_url, settings.data_dir)
    settings.database_backend = "sqlite"
    settings.database_url = f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}"
    settings.data_dir = tmp_path
    await database.close_db()

    try:
        from sqlalchemy import text

        from sqlalchemy.ext.asyncio import create_async_engine

        legacy_engine = create_async_engine(settings.database_url)
        async with legacy_engine.begin() as connection:
            await connection.execute(text(
                "CREATE TABLE release_fingerprints ("
                "id INTEGER PRIMARY KEY, fingerprint VARCHAR(128) UNIQUE NOT NULL, "
                "tmdb_id INTEGER NOT NULL, media_type VARCHAR(32) NOT NULL, "
                "show_name VARCHAR(255), season INTEGER, assignments TEXT NOT NULL, "
                "created_at DATETIME)"
            ))
            await connection.execute(text(
                "CREATE TABLE media_fingerprints ("
                "id INTEGER PRIMARY KEY, fingerprint VARCHAR(128) UNIQUE NOT NULL, "
                "kind VARCHAR(32) NOT NULL, confidence FLOAT NOT NULL DEFAULT 0, "
                "created_at DATETIME)"
            ))
        await legacy_engine.dispose()

        await database.init_db()

        engine = cast(AsyncEngine, cast(object, database._engine))
        async with engine.connect() as connection:
            columns = await connection.run_sync(
                lambda sync_connection: {
                    column["name"]
                    for column in inspect(sync_connection).get_columns("release_fingerprints")
                }
            )
            media_columns = await connection.run_sync(
                lambda sync_connection: {
                    column["name"]
                    for column in inspect(sync_connection).get_columns("media_fingerprints")
                }
            )
        assert "content_fingerprint" in columns
        assert "confirmed" in media_columns
    finally:
        await database.close_db()
        settings.database_backend, settings.database_url, settings.data_dir = original

from __future__ import annotations

import pytest

from discfoundry.config import get_settings


@pytest.fixture(autouse=True)
def isolate_application_database(tmp_path):
    """Prevent tests from opening or modifying the configured application DB."""
    settings = get_settings()
    original = {
        "database_backend": settings.database_backend,
        "database_url": settings.database_url,
        "data_dir": settings.data_dir,
        "postgres_host": settings.postgres_host,
        "postgres_port": settings.postgres_port,
        "postgres_database": settings.postgres_database,
        "postgres_username": settings.postgres_username,
        "postgres_password": settings.postgres_password,
    }
    settings.database_backend = "sqlite"
    settings.database_url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    settings.data_dir = tmp_path
    settings.postgres_host = ""
    settings.postgres_port = 5432
    settings.postgres_database = ""
    settings.postgres_username = ""
    settings.postgres_password = ""
    settings.ensure_directories()
    try:
        yield
    finally:
        for key, value in original.items():
            setattr(settings, key, value)

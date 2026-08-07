from __future__ import annotations

import os
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProviderSettings(BaseModel):
    provider: Literal["openai-compatible"] = "openai-compatible"
    base_url: str = "http://localhost:8080/v1"
    api_key: str = "not-needed"
    timeout_seconds: int = 120
    max_retries: int = 2


class LLMProfileSettings(BaseModel):
    model: str = ""
    temperature: float = 0.0
    max_tokens: int = 1024


class LLMConcurrencySettings(BaseModel):
    max_concurrent_requests: int = 4
    request_queue_size: int = 64


class LLMPolicySettings(BaseModel):
    require_structured_output: bool = True
    max_context_tokens: int = 8192
    sanitize_untrusted_text: bool = True
    allow_network_fetch: bool = False


class LLMSettings(BaseModel):
    enabled: bool = False
    provider: LLMProviderSettings = LLMProviderSettings()
    profiles: dict[str, LLMProfileSettings] = {
        "reasoning_advisor": LLMProfileSettings(model=""),
        "assistant_chat": LLMProfileSettings(model=""),
        "vision_ocr": LLMProfileSettings(model=""),
        "embedding_model": LLMProfileSettings(model=""),
    }
    concurrency: LLMConcurrencySettings = LLMConcurrencySettings()
    policies: LLMPolicySettings = LLMPolicySettings()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DISCFOUNDRY_",
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    data_dir: Path = Path.home() / "discfoundry"
    database_url: str = "sqlite+aiosqlite:///discfoundry.db"
    database_backend: Literal["sqlite", "postgres"] = "sqlite"
    postgres_host: str = ""
    postgres_port: int = 5432
    postgres_database: str = "discfoundry"
    postgres_username: str = ""
    postgres_password: str = ""

    makemkv_minlength: int = 1200
    makemkv_scan_timeout_minutes: int = 15
    makemkv_title_timeout_minutes: int = 60
    makemkv_rip_retries: int = 2
    verification_auto: bool = True
    verification_hash: bool = False

    handbrake_preset: str = "slow"
    handbrake_quality: int = 20
    handbrake_encoder: str = "x265_10bit"
    handbrake_cpu_cores: int = os.cpu_count() or 1
    transcode_max_concurrent: int = 1
    handbrake_preserve_chapters: bool = True
    handbrake_fail_on_missing_chapters: bool = True
    handbrake_subtitle_mode: Literal["all", "forced", "none"] = "all"
    handbrake_subtitle_default: Literal["none", "first"] = "none"
    handbrake_subtitle_languages: str = ""

    # Per-source profiles. The legacy handbrake_* values above remain as CLI defaults.
    handbrake_dvd_preset: str = "fast"
    handbrake_dvd_quality: int = 22
    handbrake_dvd_encoder: str = "x264"
    handbrake_dvd_cpu_cores: int = os.cpu_count() or 1
    handbrake_dvd_preserve_chapters: bool = True
    handbrake_dvd_fail_on_missing_chapters: bool = True
    handbrake_dvd_subtitle_mode: Literal["all", "forced", "none"] = "all"
    handbrake_dvd_subtitle_default: Literal["none", "first"] = "none"
    handbrake_dvd_subtitle_languages: str = ""

    handbrake_bluray_preset: str = "slow"
    handbrake_bluray_quality: int = 20
    # H.264 keeps browser previews smooth and seekable; HEVC support varies by browser.
    handbrake_bluray_encoder: str = "x264"
    handbrake_bluray_cpu_cores: int = os.cpu_count() or 1
    handbrake_bluray_preserve_chapters: bool = True
    handbrake_bluray_fail_on_missing_chapters: bool = True
    handbrake_bluray_subtitle_mode: Literal["all", "forced", "none"] = "all"
    handbrake_bluray_subtitle_default: Literal["none", "first"] = "none"
    handbrake_bluray_subtitle_languages: str = ""

    handbrake_uhd_preset: str = "slow"
    handbrake_uhd_quality: int = 20
    handbrake_uhd_encoder: str = "x265_10bit"
    handbrake_uhd_cpu_cores: int = os.cpu_count() or 1
    handbrake_uhd_preserve_chapters: bool = True
    handbrake_uhd_fail_on_missing_chapters: bool = True
    handbrake_uhd_subtitle_mode: Literal["all", "forced", "none"] = "all"
    handbrake_uhd_subtitle_default: Literal["none", "first"] = "none"
    handbrake_uhd_subtitle_languages: str = ""

    tmdb_api_key: str = ""
    tvdb_api_key: str = ""
    tvdb_pin: str = ""
    omdb_api_key: str = ""
    opensubtitles_api_token: str = ""

    jellyfin_url: str = ""
    jellyfin_api_key: str = ""
    jellyfin_media_path: str = ""
    jellyfin_movies_path: str = ""
    jellyfin_shows_path: str = ""

    dedupe_threshold: float = 5.0
    dedupe_enabled: bool = True
    title_selection_policy: Literal["all", "main"] = "all"
    metadata_auto_accept_threshold: float = 0.95
    episode_auto_accept_threshold: float = 0.97
    llm_recommendation_threshold: float = 0.75
    identification_aggressiveness: Literal["conservative", "balanced", "aggressive"] = "balanced"

    web_host: str = "0.0.0.0"
    web_port: int = 8320
    ui_theme: str = "valenforge-dark"
    notifications_enabled: bool = False
    notifications_session: bool = True
    notifications_session_start: bool = True
    notifications_session_complete: bool = True
    notifications_ripping: bool = True
    notifications_ripping_start: bool = True
    notifications_ripping_complete: bool = True
    notifications_transcoding: bool = True
    notifications_transcoding_start: bool = True
    notifications_transcoding_complete: bool = True
    notifications_publishing: bool = True
    notifications_publishing_start: bool = True
    notifications_publishing_complete: bool = True

    llm: LLMSettings = LLMSettings()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "discfoundry.db"

    @property
    def rip_dir(self) -> Path:
        return self.data_dir / "rips"

    @property
    def transcode_dir(self) -> Path:
        return self.data_dir / "transcode"

    @property
    def publish_dir(self) -> Path:
        return self.data_dir / "publish"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_directories(self) -> None:
        for attr in ("data_dir", "rip_dir", "transcode_dir", "publish_dir", "log_dir"):
            getattr(self, attr).mkdir(parents=True, exist_ok=True)

    @property
    def resolved_database_url(self) -> str:
        if self.database_backend == "postgres":
            from sqlalchemy.engine import URL

            return URL.create(
                "postgresql+psycopg",
                username=self.postgres_username,
                password=self.postgres_password,
                host=self.postgres_host,
                port=self.postgres_port,
                database=self.postgres_database,
            ).render_as_string(hide_password=False)
        if self.database_url.startswith("sqlite"):
            url = self.database_url
            if "///" in url and ":/" not in url.split("///")[1]:
                db_file = self.data_dir / url.split("///")[1]
                db_file.parent.mkdir(parents=True, exist_ok=True)
                url = f"sqlite+aiosqlite:///{db_file}"
            return url
        return self.database_url

    @property
    def sqlite_database_url(self) -> str:
        db_file = self.db_path
        db_file.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite+aiosqlite:///{db_file}"


# These values must be available before the database can be opened. Everything
# else is persisted in the active database after startup.
BOOTSTRAP_FIELDS = frozenset({
    "data_dir",
    "database_url",
    "database_backend",
    "postgres_host",
    "postgres_port",
    "postgres_database",
    "postgres_username",
    "postgres_password",
})


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
        # Remove the retired profile from older environment files.
        _settings.llm.profiles.pop("fast_classifier", None)
        _settings.ensure_directories()
    return _settings


def is_containerized() -> bool:
    """Return whether DiscFoundry is running under the container deployment."""
    return os.getenv("DISCFOUNDRY_CONTAINERIZED", "").casefold() in {"1", "true", "yes"}


def _flatten_settings(obj: BaseModel, prefix: str = "DISCFOUNDRY_") -> dict[str, str]:
    """Recursively flatten a Pydantic model into env-var key/value pairs."""
    env: dict[str, str] = {}
    for field_name, field_info in obj.model_fields.items():
        value = getattr(obj, field_name)
        key = f"{prefix}{field_name}".upper()
        if isinstance(value, BaseModel):
            env.update(_flatten_settings(value, f"{key}__"))
        elif isinstance(value, dict):
            for k, v in value.items():
                dict_prefix = f"{key}__{k}".upper()
                if isinstance(v, BaseModel):
                    env.update(_flatten_settings(v, f"{dict_prefix}__"))
                else:
                    env[dict_prefix] = str(v)
        else:
            env[key] = str(value)
    return env


def _flatten_database_settings(obj: BaseModel, prefix: str = "") -> dict[str, str]:
    values: dict[str, str] = {}
    for field_name in obj.__class__.model_fields:
        value = getattr(obj, field_name)
        path = f"{prefix}.{field_name}" if prefix else field_name
        if not prefix and field_name in BOOTSTRAP_FIELDS:
            continue
        if isinstance(value, BaseModel):
            values.update(_flatten_database_settings(value, path))
        elif isinstance(value, dict):
            for key, item in value.items():
                item_path = f"{path}.{key}"
                if isinstance(item, BaseModel):
                    values.update(_flatten_database_settings(item, item_path))
                else:
                    values[item_path] = json.dumps(item)
        else:
            values[path] = json.dumps(value)
    return values


def database_settings_values(settings: Settings | None = None) -> dict[str, str]:
    """Return non-bootstrap settings in a database-safe, typed representation."""
    return _flatten_database_settings(settings or get_settings())


def apply_database_settings(values: dict[str, str], settings: Settings | None = None) -> None:
    """Overlay persisted settings onto the in-memory configuration object."""
    target = settings or get_settings()
    for path, encoded_value in values.items():
        try:
            value: Any = json.loads(encoded_value)
        except (TypeError, json.JSONDecodeError):
            value = encoded_value

        parts = path.split(".")
        current: Any = target
        for part in parts[:-1]:
            if isinstance(current, dict):
                current = current.setdefault(part, {})
            else:
                current = getattr(current, part, None)
            if current is None:
                break
        else:
            leaf = parts[-1]
            if isinstance(current, dict):
                current[leaf] = value
            elif hasattr(current, leaf):
                setattr(current, leaf, value)


def save_settings_to_env() -> None:
    """Write only database bootstrap settings back to the .env file."""
    settings = get_settings()
    env_lines = []
    for key in sorted(BOOTSTRAP_FIELDS):
        value = getattr(settings, key)
        env_lines.append(f"DISCFOUNDRY_{key.upper()}={value}")
    env_path = Path(".env")
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")

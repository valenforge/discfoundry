from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


_themes_dir = Path(__file__).parent


def _validate_theme(theme: Any, source: str) -> dict[str, Any]:
    if not isinstance(theme, dict):
        raise ValueError(f"Theme file {source} must contain a mapping")
    theme_id = theme.get("id")
    if not isinstance(theme_id, str) or not theme_id:
        raise ValueError(f"Theme file {source} is missing a valid id")
    if not isinstance(theme.get("name"), str) or not theme["name"]:
        raise ValueError(f"Theme file {source} is missing a valid name")
    colors = theme.get("colors")
    if not isinstance(colors, dict) or not colors:
        raise ValueError(f"Theme file {source} is missing a colors mapping")
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in colors.items()):
        raise ValueError(f"Theme file {source} colors must be string key/value pairs")
    fonts = theme.get("fonts")
    if fonts is not None and (
        not isinstance(fonts, dict)
        or not fonts
        or any(not isinstance(key, str) or not isinstance(value, str) for key, value in fonts.items())
    ):
        raise ValueError(f"Theme file {source} fonts must be a non-empty string key/value mapping")
    return theme


def load_themes(custom_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    themes: dict[str, dict[str, Any]] = {}
    paths = list(_themes_dir.glob("*.yaml")) + list(_themes_dir.glob("*.yml"))
    if custom_dir and custom_dir.is_dir():
        paths.extend(custom_dir.glob("*.yaml"))
        paths.extend(custom_dir.glob("*.yml"))
    for path in sorted(paths):
        with path.open(encoding="utf-8") as stream:
            theme = _validate_theme(yaml.safe_load(stream) or {}, str(path))
        theme_id = theme["id"]
        themes[theme_id] = theme
    return themes


def get_theme(theme_id: str) -> dict[str, Any] | None:
    return load_themes().get(theme_id)


def import_theme(filename: str, content: str, custom_dir: Path) -> dict[str, Any]:
    safe_name = Path(filename).name
    if safe_name != filename or safe_name.rsplit(".", 1)[-1].lower() not in {"yaml", "yml"}:
        raise ValueError("Theme imports must use a .yaml or .yml filename")
    if len(content.encode("utf-8")) > 1_000_000:
        raise ValueError("Theme file is too large")

    theme = _validate_theme(yaml.safe_load(content) or {}, filename)
    if theme["id"] in load_themes(custom_dir):
        raise ValueError(f"A theme with id '{theme['id']}' already exists")
    custom_dir.mkdir(parents=True, exist_ok=True)
    destination = custom_dir / safe_name
    destination.write_text(content, encoding="utf-8")
    return theme

"""The daemon settings file `mirror.toml` (CFG-25)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mirror.core.context import Context
from mirror.core.tomlconf import load_toml

DEFAULT_PORT = 4280
SETTINGS_FILE_NAME = "mirror.toml"


@dataclass(frozen=True)
class Settings:
    port: int = DEFAULT_PORT
    path: Path | None = None


def load_settings(ctx: Context) -> Settings:
    path = ctx.config_dir() / SETTINGS_FILE_NAME
    if not path.exists():
        return Settings()
    document = load_toml(path)
    port = document.table("server").integer("port", DEFAULT_PORT, minimum=1024, maximum=65535)
    document.finish()
    return Settings(port=port, path=path)

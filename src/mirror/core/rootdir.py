"""The override file `mirror.env` and the resolution of the mirror root (CFG-15 to CFG-22)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from mirror.core.context import Context
from mirror.core.errors import ConfigError

ENV_FILE_NAME = "mirror.env"
ROOT_VARIABLE = "MIRROR_ROOT"

_REFERENCE = re.compile(r"\$\{MIRROR_ROOT\}|\$MIRROR_ROOT(?![A-Za-z0-9_])")


@dataclass(frozen=True)
class RootResolution:
    root: Path
    origin: str
    files_read: tuple[Path, ...]


def _expand_home(value: str, home: Path) -> str:
    if value == "~" or value.startswith("~/"):
        return str(home) + value[1:]
    return value


def read_env_file(path: Path, home: Path) -> dict[str, str]:
    """`{}` when the file is missing. The one accepted key is returned as `ROOT`."""
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path}: not valid UTF-8") from exc

    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        written, equals, value = line.partition("=")
        written = written.strip()
        value = value.strip()
        if not equals:
            raise ConfigError(f"{path}:{number}: expected KEY=VALUE")
        key = written.removeprefix("MIRROR_")
        if key != "ROOT":
            raise ConfigError(f"{path}:{number}: unknown key {written}")
        if key in values:
            raise ConfigError(f"{path}:{number}: repeated key {written}")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if not value:
            raise ConfigError(f"{path}:{number}: empty value for {written}")
        value = _expand_home(value, home)
        if not Path(value).is_absolute():
            raise ConfigError(f"{path}:{number}: {written} is not an absolute path: {value}")
        values[key] = value
    return values


def resolve_root(config_value: str, ctx: Context) -> RootResolution:
    env_file = ctx.config_dir() / ENV_FILE_NAME
    files_read = (env_file,) if env_file.exists() else ()
    override = read_env_file(env_file, ctx.home).get("ROOT")
    if override is not None:
        return RootResolution(Path(override), "override file", files_read)

    value = config_value
    origin = "config"
    if _REFERENCE.search(value):
        from_environment = ctx.environ.get(ROOT_VARIABLE, "")
        if not from_environment:
            raise ConfigError(
                "[mirror] root uses $MIRROR_ROOT, which is not set "
                "(set it in the environment or in ~/.config/databeets/mirror.env)"
            )
        value = _REFERENCE.sub(lambda _: from_environment, value)
        origin = "environment"
    value = _expand_home(value, ctx.home)
    if "$" in value:
        raise ConfigError(f"[mirror] root: only $MIRROR_ROOT is expanded, got {value}")
    if not Path(value).is_absolute():
        raise ConfigError(f'[mirror] root: not an absolute path: "{value}"')
    return RootResolution(Path(value), origin, files_read)

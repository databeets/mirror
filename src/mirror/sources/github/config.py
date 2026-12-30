"""The config file of the github source (CFG)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mirror.core.context import Context
from mirror.core.errors import ConfigError
from mirror.core.rootdir import resolve_root
from mirror.core.schedule import parse_schedule
from mirror.core.tomlconf import Table, load_toml
from mirror.sources.github.layout import Layout

CONFIG_FILE_NAME = "mirror-github.toml"
ALIAS_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"

_RESERVED_ALIASES = ("readme.md", "index.json")  # <root>/README.md, metadata/index.json (LAY-2)


@dataclass(frozen=True)
class OrgConfig:
    alias: str
    github: str
    mode: str
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    allow_large: tuple[str, ...]
    include_forks: bool


@dataclass(frozen=True)
class MetadataConfig:
    enabled: bool
    tier: str
    max_age_days: float
    budget: int
    workers: int


@dataclass(frozen=True)
class GitHubConfig:
    path: Path
    files_read: tuple[Path, ...]
    root: Path
    root_from: str
    workers: int
    clone: str
    size_cap_mb: int
    schedule: tuple[str, ...]
    rate_sleep_seconds: float
    transport: str
    orgs: Mapping[str, OrgConfig]
    roster_path: str
    metadata: MetadataConfig

    @property
    def layout(self) -> Layout:
        return Layout(self.root)


def search_paths(ctx: Context) -> list[Path]:
    return [ctx.cwd / CONFIG_FILE_NAME, ctx.config_dir() / CONFIG_FILE_NAME]


def find_config(ctx: Context, explicit: Path | None = None) -> Path | None:
    """`explicit` is returned as is, whether or not it exists."""
    if explicit is not None:
        return explicit
    return next((path for path in search_paths(ctx) if path.is_file()), None)


def load_config(ctx: Context, explicit: Path | None = None) -> GitHubConfig:
    path = find_config(ctx, explicit)
    if path is not None:
        path = ctx.cwd / path
    if path is None or not path.exists():
        tried = search_paths(ctx) if path is None else [path]
        raise ConfigError(f"no config file found; tried: {', '.join(map(str, tried))}")

    document = load_toml(path)
    mirror = document.table("mirror", required=True)
    root_value = mirror.string("root", required=True)
    workers = mirror.integer("workers", 8, minimum=1, maximum=32)
    clone = mirror.string("clone", "blobless", choices=("blobless", "shallow", "full"))
    size_cap_mb = mirror.integer("size_cap_mb", 1024, minimum=1)
    try:
        schedule = parse_schedule(mirror.string_or_list("schedule", ("06:15",)))
    except ValueError as exc:
        raise ConfigError(f"{path.name}: [mirror] schedule: {exc}") from exc
    rate_sleep_seconds = mirror.number("rate_sleep_seconds", 0, minimum=0)
    transport = mirror.string("transport", "ssh", choices=("ssh", "https"))
    orgs = _read_orgs(document)
    roster_path = document.table("roster").string("path", "")
    metadata = _read_metadata(document.table("metadata"))
    document.finish()

    resolution = resolve_root(root_value, ctx)
    return GitHubConfig(
        path=path,
        files_read=(path, *resolution.files_read),
        root=resolution.root,
        root_from=resolution.origin,
        workers=workers,
        clone=clone,
        size_cap_mb=size_cap_mb,
        schedule=schedule,
        rate_sleep_seconds=rate_sleep_seconds,
        transport=transport,
        orgs=orgs,
        roster_path=roster_path,
        metadata=metadata,
    )


def _read_metadata(table: Table) -> MetadataConfig:
    return MetadataConfig(
        enabled=table.boolean("enabled", True),
        tier=table.string("tier", "core", choices=("core", "full")),
        max_age_days=table.number("max_age_days", 7, minimum=0),
        budget=table.integer("budget", 1500, minimum=1),
        workers=table.integer("workers", 4, minimum=1, maximum=16),
    )


def _read_orgs(document: Table) -> dict[str, OrgConfig]:
    file = document.file.name
    tables = document.tables("orgs")
    if not tables:
        raise ConfigError(f"{file}: [orgs]: at least one org must be configured")
    orgs: dict[str, OrgConfig] = {}
    aliases: dict[str, str] = {}  # lower case -> as written
    logins: dict[str, str] = {}  # lower case -> alias
    for alias in sorted(tables, key=str.lower):
        if not re.fullmatch(ALIAS_PATTERN, alias) or alias.lower() in _RESERVED_ALIASES:
            raise ConfigError(f'{file}: [orgs] "{alias}" cannot be used as an alias')
        other = aliases.setdefault(alias.lower(), alias)
        if other != alias:
            raise ConfigError(f"{file}: [orgs] {other} and {alias} differ only in letter case")
        org = _read_org(alias, tables[alias])
        other = logins.setdefault(org.github.lower(), alias)
        if other != alias:
            raise ConfigError(
                f"{file}: [orgs.{alias}] github: {org.github} is already mirrored as {other}"
            )
        orgs[alias] = org
    return orgs


def _read_org(alias: str, table: Table) -> OrgConfig:
    where = f"{table.file.name}: [{table.name}]"
    github = table.string("github", required=True)
    if not github.strip():
        raise ConfigError(f"{where} github: must not be empty")
    org = OrgConfig(
        alias=alias,
        github=github,
        mode=table.string("mode", choices=("explicit", "all-non-archived"), required=True),
        include=table.string_list("include"),
        exclude=table.string_list("exclude"),
        allow_large=table.string_list("allow_large"),
        include_forks=table.boolean("include_forks", True),
    )
    for key in ("include", "exclude", "allow_large"):
        for name in getattr(org, key):
            if not name or re.search(r"[\s/]", name):
                raise ConfigError(f'{where} {key}: not a repository name: "{name}"')
    excluded = {name.lower() for name in org.exclude}
    for name in org.include:
        if name.lower() in excluded:
            raise ConfigError(f"{where} {name} is in both include and exclude")
    return org


def config_to_dict(config: GitHubConfig) -> dict[str, Any]:
    """The object of CFG-30."""
    return {
        "source": "github",
        "config_path": str(config.path),
        "files_read": [str(path) for path in config.files_read],
        "root": str(config.root),
        "root_from": config.root_from,
        "mirror": {
            "workers": config.workers,
            "clone": config.clone,
            "size_cap_mb": config.size_cap_mb,
            "schedule": list(config.schedule),
            "rate_sleep_seconds": config.rate_sleep_seconds,
            "transport": config.transport,
        },
        "orgs": {
            alias: {
                "github": org.github,
                "mode": org.mode,
                "include": list(org.include),
                "exclude": list(org.exclude),
                "allow_large": list(org.allow_large),
                "include_forks": org.include_forks,
            }
            for alias, org in config.orgs.items()
        },
        "roster": {"path": config.roster_path},
        "metadata": {
            "enabled": config.metadata.enabled,
            "tier": config.metadata.tier,
            "max_age_days": config.metadata.max_age_days,
            "budget": config.metadata.budget,
            "workers": config.metadata.workers,
        },
    }

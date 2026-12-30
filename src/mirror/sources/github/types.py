"""Types shared by the sync side and the metadata side of the github source."""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mirror.core.context import Context
    from mirror.core.progressfile import ProgressFile
    from mirror.sources.github.api import GitHub
    from mirror.sources.github.config import GitHubConfig
    from mirror.sources.github.manifest import Manifest

ALIAS_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
REPO_NAME_PATTERN = r"^[A-Za-z0-9._-]+$"
LOGIN_PATTERN = r"^[A-Za-z0-9_-]+$"


@dataclass(frozen=True)
class MetadataOptions:
    org: str | None = None
    only: str | None = None
    limit: int | None = None
    tier: str = "core"
    max_age_days: float = 7
    budget: int = 1500
    workers: int = 4
    force: bool = False
    diff: bool = False
    quiet: bool = False
    verbose: bool = False
    trigger: str = "command"


@dataclass
class MetadataResult:
    counts: dict[str, int]
    github_requests: int
    request_limit: int | None
    failures: list[dict[str, str]]
    stopped: str | None
    record_path: Path | None
    exit_status: int


class MetadataStep(Protocol):
    def __call__(
        self,
        ctx: Context,
        config: GitHubConfig,
        manifest: Manifest,
        github: GitHub,
        options: MetadataOptions,
        *,
        progress: ProgressFile,
        cancel: threading.Event,
    ) -> MetadataResult: ...


class MetadataPlanLine(Protocol):
    def __call__(self, ctx: Context, config: GitHubConfig, keys: Sequence[str]) -> str:
        """The last line of the plan output (PLAN-7, BUD-9) for the candidate keys."""
        ...


def is_alias(text: str) -> bool:
    """Whether the text can name the folder of an org (CFG-8)."""
    return re.fullmatch(ALIAS_PATTERN, text) is not None


def is_repo_name(text: str) -> bool:
    """Whether the text can be a repository name, and so one path component (GH-8)."""
    return re.fullmatch(REPO_NAME_PATTERN, text) is not None and text not in (".", "..")


def is_login(text: str) -> bool:
    return re.fullmatch(LOGIN_PATTERN, text) is not None


def key_matches(only: str, key: str) -> bool:
    """Whether `--only` (a name or alias/name, any letter case) selects the key (CLI-7)."""
    wanted, key = only.lower(), key.lower()
    return key == wanted if "/" in wanted else split_key(key)[1] == wanted


def split_key(key: str) -> tuple[str, str]:
    alias, slash, name = key.partition("/")
    if not alias or not slash or not name or "/" in name:
        raise ValueError(f"not an <alias>/<name> key: {key}")
    return alias, name

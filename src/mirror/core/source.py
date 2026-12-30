"""The interface every kind of mirror implements."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from mirror.core.context import Context
from mirror.core.disk import DiskMeter


class Source(Protocol):
    name: str
    """The CLI word, for example "github"."""
    title: str
    """For people, for example "GitHub repositories"."""
    item_kinds: tuple[str, ...]
    """Collections served under /sources/<name>/<kind>, for example ("repositories",)."""

    def main(self, argv: Sequence[str], ctx: Context) -> int:
        """Run `mirror <name> <argv...>` and return the exit code."""
        ...

    def find_config(self, ctx: Context, explicit: Path | None = None) -> Path | None:
        """The config file by the search order, or None. `explicit` is returned as is."""
        ...

    def schedule(self, ctx: Context, config_path: Path) -> tuple[str, ...]:
        """Raises ConfigError."""
        ...

    def sync_args(self, config_path: Path) -> list[str]:
        """Arguments after the executable for a scheduled sync."""
        ...

    def launch_env(self, ctx: Context, config_path: Path) -> dict[str, str]:
        """Extra EnvironmentVariables for a plist (LA-5). Raises ConfigError."""
        ...

    def status(
        self,
        ctx: Context,
        config_path: Path | None,
        *,
        disk: DiskMeter,
        only: str | None = None,
    ) -> dict[str, Any]:
        """The source status object (STAT-3). Never raises for config or manifest problems.

        `only` narrows to one sub-unit (for github: an org alias).
        """
        ...

    def render_status(self, status: Mapping[str, Any]) -> list[str]:
        """The text lines of STAT-9 or STAT-11 for a status object."""
        ...

    def list_runs(
        self, ctx: Context, config_path: Path, *, limit: int, kind: str | None = None
    ) -> list[dict[str, Any]]:
        """Newest first. Raises ConfigError, and ValueError for an unknown kind."""
        ...

    def get_run(self, ctx: Context, config_path: Path, run_id: str) -> dict[str, Any] | None: ...

    def list_items(
        self, ctx: Context, config_path: Path, kind: str, filters: Mapping[str, str]
    ) -> list[dict[str, Any]]:
        """Raises ValueError for an invalid filter value and ConfigError for a bad config."""
        ...

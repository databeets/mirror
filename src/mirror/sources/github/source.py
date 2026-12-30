"""The github source behind the interface of `mirror.core.source`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from mirror.core.context import Context
from mirror.core.disk import DiskMeter
from mirror.core.rootdir import ROOT_VARIABLE
from mirror.sources.github import config as config_module
from mirror.sources.github import status as status_module
from mirror.sources.github.manifest import Manifest


class GitHubSource:
    name = status_module.SOURCE_NAME
    title = status_module.SOURCE_TITLE
    item_kinds = ("repositories",)

    def main(self, argv: Sequence[str], ctx: Context) -> int:
        from mirror.sources.github import cli

        return cli.main(argv, ctx)

    def find_config(self, ctx: Context, explicit: Path | None = None) -> Path | None:
        return config_module.find_config(ctx, explicit)

    def schedule(self, ctx: Context, config_path: Path) -> tuple[str, ...]:
        return config_module.load_config(ctx, config_path).schedule

    def sync_args(self, config_path: Path) -> list[str]:
        return [self.name, "sync", "--config", str(config_path)]

    def launch_env(self, ctx: Context, config_path: Path) -> dict[str, str]:
        config = config_module.load_config(ctx, config_path)
        if config.root_from != "environment":
            return {}
        return {ROOT_VARIABLE: ctx.environ[ROOT_VARIABLE]}

    def status(
        self,
        ctx: Context,
        config_path: Path | None,
        *,
        disk: DiskMeter,
        only: str | None = None,
    ) -> dict[str, Any]:
        return status_module.source_status(ctx, config_path, disk=disk, org=only)

    def render_status(self, status: Mapping[str, Any]) -> list[str]:
        return status_module.render_status(status)

    def list_runs(
        self, ctx: Context, config_path: Path, *, limit: int, kind: str | None = None
    ) -> list[dict[str, Any]]:
        layout = config_module.load_config(ctx, config_path).layout
        return status_module.list_runs(layout, limit=limit, kind=kind)

    def get_run(self, ctx: Context, config_path: Path, run_id: str) -> dict[str, Any] | None:
        return status_module.get_run(config_module.load_config(ctx, config_path).layout, run_id)

    def list_items(
        self, ctx: Context, config_path: Path, kind: str, filters: Mapping[str, str]
    ) -> list[dict[str, Any]]:
        if kind not in self.item_kinds:
            raise ValueError(f"unknown kind: {kind}")
        layout = config_module.load_config(ctx, config_path).layout
        return status_module.list_repositories(
            Manifest.load(layout.manifest_path),
            org=filters.get("org"),
            status=filters.get("status"),
        )

"""A fake source for the server tests, registered in place of the real registry."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mirror.core import registry
from mirror.core.context import Context
from mirror.core.errors import ConfigError


class FakeSource:
    """The Source protocol with canned answers. Records every call."""

    item_kinds = ("things",)

    def __init__(self, ctx: Context, name: str = "fake") -> None:
        self.name = name
        self.title = f"The {name} source"
        self.config: Path | None = ctx.cwd / f"mirror-{name}.toml"
        self.slots: tuple[str, ...] = ("06:15",)
        self.config_error: str | None = None
        self.runs: list[dict[str, Any]] = []
        self.items: list[dict[str, Any]] = []
        self.env: dict[str, str] = {}
        self.calls: list[tuple[Any, ...]] = []

    def main(self, argv, ctx):
        raise AssertionError("the server never runs a source command")

    def find_config(self, ctx, explicit=None):
        return explicit if explicit is not None else self.config

    def _load(self) -> None:
        if self.config_error:
            raise ConfigError(self.config_error)

    def schedule(self, ctx, config_path):
        self.calls.append(("schedule", config_path))
        self._load()
        return self.slots

    def sync_args(self, config_path):
        return [self.name, "sync", "--config", str(config_path)]

    def launch_env(self, ctx, config_path):
        self._load()
        return dict(self.env)

    def status(self, ctx, config_path, *, disk, only=None):
        self.calls.append(("status", config_path))
        reading = None if config_path is None else disk.measure(self.name, [ctx.home])
        return {
            "source": self.name,
            "title": self.title,
            "configured": config_path is not None,
            "config_path": None if config_path is None else str(config_path),
            "config_error": None if config_path is None else self.config_error,
            "disk": None if reading is None else {"bytes": sum(reading.bytes_by_path.values())},
        }

    def render_status(self, status):
        return [self.name]

    def list_runs(self, ctx, config_path, *, limit, kind=None):
        self.calls.append(("list_runs", config_path, limit, kind))
        self._load()
        return [run for run in self.runs if kind in (None, run["kind"])][:limit]

    def get_run(self, ctx, config_path, run_id):
        self.calls.append(("get_run", config_path, run_id))
        self._load()
        return next((run for run in self.runs if run["id"] == run_id), None)

    def list_items(self, ctx, config_path, kind, filters):
        self.calls.append(("list_items", config_path, kind, dict(filters)))
        self._load()
        if filters.get("status") == "bogus":
            raise ValueError("unknown status: bogus")
        return list(self.items)


@pytest.fixture
def registered() -> dict[str, FakeSource]:
    return {}


@pytest.fixture
def add_source(
    ctx: Context, registered: dict[str, FakeSource], monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], FakeSource]:
    monkeypatch.setattr(registry, "all_sources", lambda: dict(sorted(registered.items())))

    def add(name: str) -> FakeSource:
        registered[name] = FakeSource(ctx, name)
        return registered[name]

    return add


@pytest.fixture
def source(add_source: Callable[[str], FakeSource]) -> FakeSource:
    return add_source("fake")

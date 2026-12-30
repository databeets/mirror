from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mirror import __version__
from mirror.cli import all_status, main, parse_source_configs
from mirror.core import registry
from mirror.core.errors import LockBusy, UsageError


class FakeSource:
    def __init__(self, name: str) -> None:
        self.name = name
        self.title = f"Title of {name}"
        self.calls = []
        self.action = lambda: 7

    def main(self, argv, ctx):
        self.calls.append(list(argv))
        return self.action()

    def find_config(self, ctx, explicit=None):
        return explicit

    def status(self, ctx, config_path, *, disk, only=None):
        return {"source": self.name, "path": str(config_path)}

    def render_status(self, status):
        return [f"{status['source']} at {status['path']}"]


@pytest.fixture(autouse=True)
def sources(monkeypatch):
    found = {name: FakeSource(name) for name in ("alpha", "beta")}
    monkeypatch.setattr(registry, "all_sources", lambda: found)
    return found


def test_cli_2_version(ctx):
    assert main(["--version"], ctx) == 0
    assert ctx.stdout.getvalue() == f"mirror {__version__}\n"


def test_cli_2_sources(ctx):
    assert main(["sources"], ctx) == 0
    assert ctx.stdout.getvalue() == "alpha  Title of alpha\nbeta  Title of beta\n"


def test_cli_1_source_word_dispatches(ctx, sources):
    assert main(["beta", "sync", "--x"], ctx) == 7
    assert sources["beta"].calls == [["sync", "--x"]]


@pytest.mark.parametrize("argv", [[], ["nope"]])
def test_cli_8_usage_on_stderr(ctx, argv):
    assert main(argv, ctx) == 2
    assert "usage: mirror" in ctx.stderr.getvalue()
    assert ctx.stdout.getvalue() == ""


def test_help_goes_to_stdout(ctx):
    assert main(["--help"], ctx) == 0
    assert "sources: alpha, beta" in ctx.stdout.getvalue()


@pytest.mark.parametrize("word", ["serve", "launchagent"])
def test_serve_and_launchagent_go_to_the_server_package(ctx, monkeypatch, word):
    calls = []
    fake = SimpleNamespace(
        serve_command=lambda argv, ctx: calls.append(("serve", list(argv))) or 3,
        launchagent_command=lambda argv, ctx: calls.append(("launchagent", list(argv))) or 3,
    )
    monkeypatch.setitem(sys.modules, "mirror.server.commands", fake)
    assert main([word, "--port", "5000"], ctx) == 3
    assert calls == [(word, ["--port", "5000"])]


def test_gen_10_and_exit_3_errors(ctx, sources):
    def busy():
        raise LockBusy("another run is running", kind=None, pid=None)

    sources["alpha"].action = busy
    assert main(["alpha"], ctx) == 2
    assert ctx.stderr.getvalue() == "mirror: error: another run is running\n"


def test_keyboard_interrupt_outside_a_run(ctx, sources):
    def interrupted():
        raise KeyboardInterrupt

    sources["alpha"].action = interrupted
    assert main(["alpha"], ctx) == 1


def test_cli_4_source_configs():
    assert parse_source_configs(["alpha=/a=b.toml", "beta=x"]) == {
        "alpha": Path("/a=b.toml"),
        "beta": Path("x"),
    }
    for bad in (["alpha"], ["alpha="], ["nope=/x"], ["alpha=/x", "alpha=/y"]):
        with pytest.raises(UsageError):
            parse_source_configs(bad)


def test_api_10_all_status(ctx):
    assert all_status(ctx, {"alpha": Path("/a")}, disk=None) == {
        "generated_at": "2026-10-25T13:15:00Z",
        "version": __version__,
        "sources": {
            "alpha": {"source": "alpha", "path": "/a"},
            "beta": {"source": "beta", "path": "None"},
        },
    }


def test_stat_11_status_command(ctx):
    assert main(["status", "--config", "alpha=/a"], ctx) == 0
    assert ctx.stdout.getvalue() == "alpha at /a\nbeta at None\n"
    assert main(["status", "--config", "nope=/a"], ctx) == 2
    assert "unknown source: nope" in ctx.stderr.getvalue()


def test_stat_11_status_json(ctx):
    assert main(["status", "--json"], ctx) == 0
    assert list(json.loads(ctx.stdout.getvalue())["sources"]) == ["alpha", "beta"]

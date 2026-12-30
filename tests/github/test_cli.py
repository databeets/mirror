from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import mirror.sources.github as package
from mirror.cli import main
from mirror.core.testing import ok
from mirror.sources.github.types import MetadataOptions, MetadataResult

ACME = '[orgs.acme]\ngithub = "acme"\nmode = "all-non-archived"\n'


@pytest.fixture
def metadata(monkeypatch):
    """Stands in for the metadata module, which has its own tests."""
    fake = SimpleNamespace(calls=[])

    def run_metadata(ctx, config, manifest, github, options, *, progress, cancel):
        fake.calls.append(options)
        counts = dict.fromkeys(
            ("refreshed", "skipped_fresh", "skipped_budget", "failed", "not_cloned"), 0
        )
        return MetadataResult(counts, 0, None, [], None, None, 0)

    def metadata_command(ctx, config, options):
        fake.calls.append(options)
        ctx.runner.run(["gh", "auth", "status"])
        return 1

    fake.run_metadata = run_metadata
    fake.metadata_command = metadata_command
    fake.plan_line = lambda ctx, config, keys: f"Metadata: {len(keys)}"
    monkeypatch.setattr(package, "metadata", fake, raising=False)
    return fake


@pytest.fixture
def run(world, metadata):
    world.config(ACME)
    return lambda *args: main(["github", *args], world.ctx)


def test_cli_8_no_command(run, world):
    assert run() == 2
    assert "usage: mirror github" in world.err
    assert world.out == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["sync", "--quiet", "--verbose"], "not allowed with"),
        (["metadata", "--quiet", "--verbose"], "not allowed with"),
        (["sync", "--limit", "0"], "expected an integer of 1 or more"),
        (["metadata", "--budget", "1.5"], "expected an integer of 1 or more"),
        (["metadata", "--max-age", "-1"], "expected a number of 0 or more"),
        (["metadata", "--max-age", "nan"], "expected a number of 0 or more"),
        (["metadata", "--tier", "all"], "invalid choice"),
        (["sync", "--force"], "unrecognized arguments"),
        (["plan", "--org", "nope"], "unknown org alias: nope"),
        (["sync", "--org", "nope"], "unknown org alias: nope"),
        (["metadata", "--org", "nope"], "unknown org alias: nope"),
        (["status", "--org", "nope"], "unknown org alias: nope"),
        (["dance"], "invalid choice"),
    ],
)
def test_cli_usage_errors_exit_2(run, world, args, message):
    assert run(*args) == 2
    assert world.err.startswith("mirror: error: ")
    assert message in world.err
    assert world.runner.calls == []


def test_help_exits_0(run, world):
    assert run("sync", "--help") == 0
    assert "--force-retire" in "\n".join(world.out)


def test_plan_command(run, world):
    world.repo("acme/api")
    assert run("plan", "--verbose") == 0
    assert world.out[1:3] == ["  to clone: 1 (100 KiB)", "    api 100 KiB"]
    assert world.out[-1] == "Metadata: 1"


def test_sync_command(run, world, metadata):
    world.repo("acme/api")
    world.repo("acme/web")
    assert run("sync", "--only", "acme/API", "--verbose") == 0
    assert world.entry("acme/api").last_status == "cloned"
    assert metadata.calls == [MetadataOptions(only="acme/API", verbose=True, trigger="sync")]
    text = "\n".join(world.out)
    assert "$ gh auth status\nexit 0\n" in text
    assert "ssh_url" not in text
    assert world.runner.trace is None


def test_exit_2_and_3_of_sync(run, world):
    world.org_errors["acme"] = (502, "Server Error")
    assert run("sync") == 1
    assert run("sync", "--only", "x") == 2
    assert "mirror: error: no repository matches --only x" in world.err


def test_metadata_command_gets_config_values_and_options(run, world, metadata):
    assert run("metadata") == 1
    assert metadata.calls == [MetadataOptions()]
    metadata.calls.clear()
    args = "--org acme --only api --limit 3 --tier full --max-age 0 --budget 9 --force --diff"
    run("metadata", *args.split(), "--quiet")
    assert metadata.calls == [
        MetadataOptions(
            org="acme",
            only="api",
            limit=3,
            tier="full",
            max_age_days=0,
            budget=9,
            force=True,
            diff=True,
            quiet=True,
        )
    ]


def test_meta_10_verbose_metadata_shows_no_output(run, world):
    world.runner.on(["gh", "auth", "status"], ok("Logged in"))
    run("metadata", "--verbose")
    assert world.out == ["$ gh auth status", "exit 0"]


def test_status_command(run, world):
    world.have("acme/api")
    world.runner.on(["du", "-sk"], ok(f"2048\t{world.root}/acme\n"))
    assert run("status", "--json") == 0
    status = json.loads(world.ctx.stdout.getvalue())
    assert status["orgs"]["acme"]["disk_bytes"] == 2048 * 1024
    assert run("status", "--org", "acme") == 0
    assert f"github mirror at {world.root} (2.0 MiB)" in world.out
    assert not world.runner.calls_matching(["gh"])


def test_stat_10_status_without_usable_config(run, world):
    path = world.ctx.cwd / "mirror-github.toml"
    path.write_text("[mirror]\nroot = 5\n")
    assert run("status", "--json") == 2
    assert json.loads(world.ctx.stdout.getvalue())["config_error"]
    assert run("status", "--org", "acme") == 2
    assert world.out[-1].startswith("github: config error: mirror-github.toml: ")
    path.unlink()
    assert run("status") == 2
    assert world.out[-1] == "github: not configured"


def test_cfg_30_config_command(run, world):
    assert run("config", "--json") == 0
    data = json.loads(world.ctx.stdout.getvalue())
    assert (data["source"], data["root_from"]) == ("github", "config")
    assert run("config") == 0
    assert f"root = {world.root} (from config)" in world.out
    assert "[orgs.acme]" in world.out and "workers = 8" in world.out
    assert world.runner.calls == []
    assert not world.root.exists()


def test_cfg_2_config_option(run, world, tmp_path):
    other = tmp_path / "other.toml"
    assert run("config", "--config", str(other)) == 2
    assert world.err == f"mirror: error: no config file found; tried: {other}\n"
    other.write_text((world.ctx.cwd / "mirror-github.toml").read_text())
    assert run("config", "--config", str(other)) == 0
    assert f"config_path = {other}" in world.out


def test_launchagent_command_calls_the_server_package(run, world, monkeypatch):
    commands = pytest.importorskip("mirror.server.commands")
    calls = []
    monkeypatch.setattr(
        commands, "source_launchagent_command", lambda *args: calls.append(args) or 0
    )
    assert run("launchagent") == 0
    assert calls == [(package.SOURCE, world.ctx.cwd / "mirror-github.toml", world.ctx)]

from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from mirror.core.errors import ConfigError, MirrorError, UsageError
from mirror.core.launchagent import launch_path
from mirror.server import commands

MIRROR = "/opt/mirror/bin/mirror"


@pytest.fixture
def served(monkeypatch):
    calls = []

    def fake_serve(ctx, **options):
        calls.append(options)
        return 0

    monkeypatch.setattr(commands, "serve", fake_serve)
    return calls


def settings(ctx, text):
    ctx.config_dir().mkdir(parents=True, exist_ok=True)
    (ctx.config_dir() / "mirror.toml").write_text(text)


def plist(ctx):
    return plistlib.loads(ctx.stdout.getvalue().encode())


def test_dmn_12_port_precedence(ctx, source, served):
    commands.serve_command([], ctx)
    settings(ctx, "[server]\nport = 5000\n")
    commands.serve_command([], ctx)
    commands.serve_command(["--port", "6000"], ctx)
    assert [call["port"] for call in served] == [4280, 5000, 6000]


def test_cfg_25_a_bad_settings_file(ctx, source, served):
    settings(ctx, "[server]\nprot = 5000\n")
    with pytest.raises(ConfigError):
        commands.serve_command([], ctx)


def test_serve_options(ctx, source, served):
    assert commands.serve_command([], ctx) == 0
    commands.serve_command(["--no-schedule", "--config", "fake=rel.toml"], ctx)
    assert served[0] == {"port": 4280, "configs": {}, "schedule": True}
    assert served[1]["schedule"] is False
    assert served[1]["configs"] == {"fake": ctx.cwd / "rel.toml"}


@pytest.mark.parametrize(
    "argv",
    [["--port", "1023"], ["--port", "65536"], ["--port", "abc"], ["--port"], ["--bogus"],
     ["--config", "fake"], ["--config", "nope=/x"],
     ["--config", "fake=/a", "--config", "fake=/b"], ["extra"]],
)
def test_cli_4_cli_6_usage_errors(ctx, source, served, argv):
    for command in (commands.serve_command, commands.launchagent_command):
        with pytest.raises(UsageError):
            command(argv, ctx)
    assert served == []


def test_help_goes_to_the_context_stream(ctx, source):
    with pytest.raises(SystemExit) as info:
        commands.serve_command(["--help"], ctx)
    assert info.value.code == 0 and "--no-schedule" in ctx.stdout.getvalue()


def test_la_1_la_2_daemon_plist(ctx, add_source, runner):
    add_source("beta").env = {"MIRROR_ROOT": "/data"}
    add_source("alpha")
    add_source("gone").config = None
    before = sorted(ctx.home.rglob("*"))
    assert commands.launchagent_command([], ctx) == 0
    job = plist(ctx)
    assert job == {
        "Label": "xyz.databeets.mirror",
        "ProgramArguments": [
            MIRROR, "serve",
            "--config", f"alpha={ctx.cwd / 'mirror-alpha.toml'}",
            "--config", f"beta={ctx.cwd / 'mirror-beta.toml'}",
        ],
        "KeepAlive": True,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": str(ctx.home / "Library/Logs/databeets/mirror.out.log"),
        "StandardErrorPath": str(ctx.home / "Library/Logs/databeets/mirror.err.log"),
        "EnvironmentVariables": {
            "PATH": launch_path(Path(MIRROR)),
            "MIRROR_ROOT": "/data",
        },
    }
    hints = ctx.stderr.getvalue()
    assert "mirror launchagent > ~/Library/LaunchAgents/xyz.databeets.mirror.plist\n" in hints
    assert "# run now" not in hints and hints.endswith("installation\n")
    assert sorted(ctx.home.rglob("*")) == before and runner.calls == []


def test_la_2_port_and_explicit_config(ctx, source):
    source.config = None
    commands.launchagent_command(["--port", "5000", "--config", "fake=my.toml"], ctx)
    assert plist(ctx)["ProgramArguments"][1:] == [
        "serve", "--config", f"fake={ctx.cwd / 'my.toml'}", "--port", "5000",
    ]


def test_la_4_the_executable_must_be_known(ctx, source):
    ctx.executable = None
    for run in (
        lambda: commands.launchagent_command([], ctx),
        lambda: commands.source_launchagent_command(source, None, ctx),
    ):
        with pytest.raises(MirrorError) as info:
            run()
        assert info.value.exit_code == 2
    assert ctx.stdout.getvalue() == ""


def test_la_6_config_errors_and_no_config(ctx, source):
    source.config_error = "bad"
    with pytest.raises(ConfigError, match="bad"):
        commands.launchagent_command([], ctx)
    with pytest.raises(ConfigError, match="bad"):
        commands.source_launchagent_command(source, None, ctx)
    source.config = None
    with pytest.raises(ConfigError, match="no config file"):
        commands.launchagent_command([], ctx)
    with pytest.raises(ConfigError, match="no config file"):
        commands.source_launchagent_command(source, None, ctx)
    assert ctx.stdout.getvalue() == ""


def test_la_3_la_7_schedule_plist(ctx, source):
    source.slots = ("06:15", "18:05")
    source.env = {"MIRROR_ROOT": "/data"}
    assert commands.source_launchagent_command(source, Path("c.toml"), ctx) == 0
    job = plist(ctx)
    assert job["Label"] == "xyz.databeets.mirror.fake"
    assert job["ProgramArguments"] == [MIRROR, "fake", "sync", "--config", str(ctx.cwd / "c.toml")]
    assert job["StartCalendarInterval"] == [
        {"Hour": 6, "Minute": 15},
        {"Hour": 18, "Minute": 5},
    ]
    assert job["RunAtLoad"] is False
    assert job["EnvironmentVariables"]["MIRROR_ROOT"] == "/data"
    hints = ctx.stderr.getvalue()
    assert "mirror fake launchagent > " in hints
    assert "launchctl kickstart gui/$(id -u)/xyz.databeets.mirror.fake\n" in hints


def test_la_3_empty_schedule(ctx, source):
    source.slots = ()
    with pytest.raises(ConfigError) as info:
        commands.source_launchagent_command(source, None, ctx)
    assert str(info.value) == "[mirror] schedule is empty; nothing to schedule"
    assert info.value.exit_code == 2

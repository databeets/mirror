from __future__ import annotations

import plistlib
from pathlib import Path

from mirror.core.launchagent import (
    DAEMON_LABEL,
    FIXED_PATH,
    install_hints,
    launch_path,
    render_daemon_plist,
    render_schedule_plist,
    source_label,
)

EXE = Path("/opt/mirror/bin/mirror")
HOME = Path("/Users/me")


def test_la_2_daemon_plist():
    text = render_daemon_plist(
        executable=EXE,
        home=HOME,
        configs={"jira": Path("/c/j.toml"), "github": Path("/c/g.toml")},
        port=None,
        extra_env={"MIRROR_ROOT": "/data"},
    )
    assert text.startswith("<?xml")
    assert plistlib.loads(text.encode()) == {
        "Label": "xyz.databeets.mirror",
        "ProgramArguments": [
            str(EXE), "serve", "--config", "github=/c/g.toml", "--config", "jira=/c/j.toml",
        ],
        "KeepAlive": True,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": "/Users/me/Library/Logs/databeets/mirror.out.log",
        "StandardErrorPath": "/Users/me/Library/Logs/databeets/mirror.err.log",
        "EnvironmentVariables": {
            "PATH": f"/opt/mirror/bin:{FIXED_PATH}",
            "MIRROR_ROOT": "/data",
        },
    }


def test_la_2_port_only_when_given():
    text = render_daemon_plist(executable=EXE, home=HOME, configs={}, port=5000, extra_env={})
    arguments = plistlib.loads(text.encode())["ProgramArguments"]
    assert arguments == [str(EXE), "serve", "--port", "5000"]


def test_la_3_schedule_plist():
    text = render_schedule_plist(
        source="github",
        executable=EXE,
        home=HOME,
        program_args=["github", "sync", "--config", "/c/a&b.toml"],
        schedule=("06:05",),
        extra_env={},
    )
    assert plistlib.loads(text.encode()) == {
        "Label": "xyz.databeets.mirror.github",
        "ProgramArguments": [str(EXE), "github", "sync", "--config", "/c/a&b.toml"],
        "StartCalendarInterval": [{"Hour": 6, "Minute": 5}],
        "RunAtLoad": False,
        "StandardOutPath": "/Users/me/Library/Logs/databeets/mirror-github.out.log",
        "StandardErrorPath": "/Users/me/Library/Logs/databeets/mirror-github.err.log",
        "EnvironmentVariables": {"PATH": f"/opt/mirror/bin:{FIXED_PATH}"},
    }


def test_la_5_executable_folder_comes_first_and_only_once():
    assert launch_path(EXE) == f"/opt/mirror/bin:{FIXED_PATH}"
    assert launch_path(Path("/usr/local/bin/mirror")) == (
        "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    )


def test_la_7_hints():
    label = source_label("github")
    text = install_hints(label=label, command="mirror github launchagent", kickstart=True)
    assert text.splitlines() == [
        "# install",
        "mkdir -p ~/Library/Logs/databeets ~/Library/LaunchAgents",
        "mirror github launchagent > ~/Library/LaunchAgents/xyz.databeets.mirror.github.plist",
        "launchctl bootstrap gui/$(id -u) "
        "~/Library/LaunchAgents/xyz.databeets.mirror.github.plist",
        "# run now",
        "launchctl kickstart gui/$(id -u)/xyz.databeets.mirror.github",
        "# status",
        "launchctl print gui/$(id -u)/xyz.databeets.mirror.github",
        "# stop and unload",
        "launchctl bootout gui/$(id -u)/xyz.databeets.mirror.github",
        "# generate again after changing the schedule, the config path or the mirror installation",
    ]
    daemon = install_hints(label=DAEMON_LABEL, command="mirror launchagent", kickstart=False)
    assert "kickstart" not in daemon and "# run now" not in daemon

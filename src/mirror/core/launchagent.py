"""macOS LaunchAgent property lists (LA). Rendering only: nothing is installed."""

from __future__ import annotations

import plistlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DAEMON_LABEL = "xyz.databeets.mirror"
FIXED_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def source_label(source: str) -> str:
    return f"{DAEMON_LABEL}.{source}"


def log_paths(home: Path, stem: str) -> tuple[Path, Path]:
    folder = home / "Library" / "Logs" / "databeets"
    return folder / f"{stem}.out.log", folder / f"{stem}.err.log"


def launch_path(executable: Path) -> str:
    """The folder of the `mirror` executable, then FIXED_PATH without repeating it (LA-5)."""
    own = str(executable.parent)
    return ":".join([own, *(folder for folder in FIXED_PATH.split(":") if folder != own)])


def render_daemon_plist(
    *,
    executable: Path,
    home: Path,
    configs: Mapping[str, Path],
    port: int | None,
    extra_env: Mapping[str, str],
) -> str:
    arguments = ["serve"]
    for source in sorted(configs):
        arguments += ["--config", f"{source}={configs[source]}"]
    if port is not None:
        arguments += ["--port", str(port)]
    job = _job(DAEMON_LABEL, executable, arguments, log_paths(home, "mirror"), extra_env)
    return _render({**job, "KeepAlive": True, "RunAtLoad": True, "ProcessType": "Background"})


def render_schedule_plist(
    *,
    source: str,
    executable: Path,
    home: Path,
    program_args: Sequence[str],
    schedule: Sequence[str],
    extra_env: Mapping[str, str],
) -> str:
    logs = log_paths(home, f"mirror-{source}")
    job = _job(source_label(source), executable, program_args, logs, extra_env)
    slots = [{"Hour": int(slot[:2]), "Minute": int(slot[3:])} for slot in schedule]
    return _render({**job, "StartCalendarInterval": slots, "RunAtLoad": False})


def install_hints(*, label: str, command: str, kickstart: bool) -> str:
    """The text of LA-7, without a final newline."""
    plist = f"~/Library/LaunchAgents/{label}.plist"
    lines = [
        "# install",
        "mkdir -p ~/Library/Logs/databeets ~/Library/LaunchAgents",
        f"{command} > {plist}",
        f"launchctl bootstrap gui/$(id -u) {plist}",
    ]
    if kickstart:
        lines += ["# run now", f"launchctl kickstart gui/$(id -u)/{label}"]
    lines += [
        "# status",
        f"launchctl print gui/$(id -u)/{label}",
        "# stop and unload",
        f"launchctl bootout gui/$(id -u)/{label}",
        "# generate again after changing the schedule, the config path or the mirror installation",
    ]
    return "\n".join(lines)


def _job(
    label: str,
    executable: Path,
    arguments: Sequence[str],
    logs: tuple[Path, Path],
    extra_env: Mapping[str, str],
) -> dict[str, Any]:
    return {
        "Label": label,
        "ProgramArguments": [str(executable), *arguments],
        "StandardOutPath": str(logs[0]),
        "StandardErrorPath": str(logs[1]),
        "EnvironmentVariables": {"PATH": launch_path(executable), **extra_env},
    }


def _render(job: Mapping[str, Any]) -> str:
    return plistlib.dumps(dict(job), sort_keys=True).decode("utf-8")

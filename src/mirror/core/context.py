"""Everything the program takes from its surroundings, in one object.

`real_context` is the only place that touches the process environment, the standard streams, the
home folder and the system clock.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Protocol, TextIO

from mirror.core.runner import Runner, SubprocessRunner


class Clock(Protocol):
    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...

    def local_zone(self) -> tzinfo: ...


class _SystemZone(tzinfo):
    """The machine's time zone, with the offset that applies on each date.

    `datetime.now().astimezone().tzinfo` is only today's fixed offset, which is wrong for slots
    on the other side of a daylight-saving change.
    """

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        if dt is None:
            return None
        return dt.replace(tzinfo=None).astimezone().utcoffset()

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        if dt is None:
            return None
        return dt.replace(tzinfo=None).astimezone().tzname()

    def fromutc(self, dt: datetime) -> datetime:
        local = dt.replace(tzinfo=timezone.utc).astimezone()
        offset = local.utcoffset()
        result = local.replace(tzinfo=self, fold=0)
        if result.utcoffset() != offset:
            result = result.replace(fold=1)
        return result


class SystemClock:
    """Clock over the real system."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def local_zone(self) -> tzinfo:
        time.tzset()  # a long-running daemon notices when the machine changes time zone
        return _SystemZone()


@dataclass
class Context:
    runner: Runner
    stdout: TextIO
    stderr: TextIO
    home: Path
    cwd: Path
    environ: Mapping[str, str]
    clock: Clock
    executable: Path | None = None
    pid: int = 0

    def config_dir(self) -> Path:
        return self.home / ".config" / "databeets"

    def out(self, text: str = "") -> None:
        try:
            self.stdout.write(text + "\n")
            self.stdout.flush()
        except BrokenPipeError:  # the reader is gone (DMN-11); the run goes on
            self.stdout = open(os.devnull, "w")

    def warn(self, text: str) -> None:
        self._err(f"warning: {text}")

    def error(self, text: str) -> None:
        self._err(f"mirror: error: {text}")

    def _err(self, text: str) -> None:
        try:
            self.stderr.write(text + "\n")
            self.stderr.flush()
        except BrokenPipeError:
            self.stderr = open(os.devnull, "w")


def _find_executable(argv0: str, pinned: str = "") -> Path | None:
    # A wrapper script (a Homebrew formula's, say) names the stable command to run it by in
    # MIRROR_EXECUTABLE: its own argv[0] is a versioned path that an upgrade removes.
    if pinned and Path(pinned).is_absolute() and Path(pinned).is_file():
        return Path(pinned)
    # Under `python -m mirror` argv[0] is __main__.py, which cannot be run as a command.
    started_as = Path(argv0)
    if started_as.name == "mirror" and started_as.is_file():
        return started_as.resolve()
    found = shutil.which("mirror")
    return Path(found).resolve() if found else None


def real_context() -> Context:
    return Context(
        runner=SubprocessRunner(),
        stdout=sys.stdout,
        stderr=sys.stderr,
        home=Path.home(),
        cwd=Path.cwd(),
        environ=os.environ,
        clock=SystemClock(),
        executable=_find_executable(sys.argv[0] if sys.argv else "", os.environ.get("MIRROR_EXECUTABLE", "")),
        pid=os.getpid(),
    )

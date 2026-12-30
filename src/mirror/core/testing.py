"""Test doubles shared by all test suites. Standard library only."""

from __future__ import annotations

import io
import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Union

from mirror.core.context import Context
from mirror.core.runner import Result, TraceHook

DEFAULT_START = datetime(2026, 10, 25, 13, 15, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Call:
    args: tuple[str, ...]
    cwd: Path | None
    env: Mapping[str, str] | None
    timeout: float | None = None


Responder = Union[Result, Callable[[Call], Result]]


class FakeRunner:
    """Runner double. Matches a call to the registered rule with the longest argument prefix;
    among equal lengths the rule registered last wins. An unmatched call raises AssertionError."""

    def __init__(self) -> None:
        self.trace: TraceHook | None = None
        self.calls: list[Call] = []
        self._rules: list[tuple[tuple[str, ...], Responder]] = []
        self._lock = threading.Lock()

    def on(self, prefix: Sequence[str], responder: Responder) -> None:
        with self._lock:
            self._rules.append((tuple(prefix), responder))

    def on_gh_api(
        self, path: str, data: Any = None, *, status: int | None = None, message: str = ""
    ) -> None:
        if status is None:
            self.on(["gh", "api", path], ok(json.dumps(data)))
        else:
            self.on(["gh", "api", path], fail(1, f"gh: {message} (HTTP {status})\n"))

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result:
        call = Call(tuple(args), cwd, None if env is None else dict(env), timeout)
        with self._lock:
            self.calls.append(call)
            responder = self._find(call.args)
        # Called without the lock, so that responders of parallel calls can wait for each other.
        result = responder(call) if callable(responder) else responder
        result = replace(result, args=call.args)
        if self.trace is not None:
            self.trace(result, cwd)
        return result

    def calls_matching(self, prefix: Sequence[str]) -> list[Call]:
        wanted = tuple(prefix)
        with self._lock:
            return [call for call in self.calls if call.args[: len(wanted)] == wanted]

    def _find(self, args: tuple[str, ...]) -> Responder:
        best: tuple[tuple[str, ...], Responder] | None = None
        for rule in self._rules:
            prefix = rule[0]
            if args[: len(prefix)] == prefix and (best is None or len(prefix) >= len(best[0])):
                best = rule
        if best is None:
            raise AssertionError(f"unexpected command: {args}")
        return best[1]


def ok(stdout: str = "", stderr: str = "") -> Result:
    return Result((), 0, stdout, stderr)


def fail(returncode: int = 1, stderr: str = "", stdout: str = "") -> Result:
    return Result((), returncode, stdout, stderr)


class FakeClock:
    """Clock double. sleep() advances the time and never blocks."""

    def __init__(self, start: datetime, zone: tzinfo = timezone.utc) -> None:
        self._now = start.astimezone(timezone.utc)
        self._monotonic = 0.0
        self._zone = zone
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def monotonic(self) -> float:
        with self._lock:
            return self._monotonic

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)

    def local_zone(self) -> tzinfo:
        return self._zone

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += timedelta(seconds=seconds)
            self._monotonic += seconds

    def set(self, when: datetime) -> None:
        """Change the wall clock only, like a machine that slept or had its clock corrected."""
        with self._lock:
            self._now = when.astimezone(timezone.utc)


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def make_context(
    tmp_path: Path,
    *,
    runner: FakeRunner | None = None,
    clock: FakeClock | None = None,
    environ: Mapping[str, str] | None = None,
    tty: bool = False,
) -> Context:
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    home.mkdir(parents=True, exist_ok=True)
    cwd.mkdir(parents=True, exist_ok=True)
    return Context(
        runner=runner if runner is not None else FakeRunner(),
        stdout=_Stream(tty),
        stderr=_Stream(tty),
        home=home,
        cwd=cwd,
        environ=dict(environ or {}),
        clock=clock if clock is not None else FakeClock(DEFAULT_START),
        executable=Path("/opt/mirror/bin/mirror"),
        pid=os.getpid(),
    )

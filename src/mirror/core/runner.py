"""The one way external programs are started."""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mirror.core.context import Context

RC_NOT_FOUND = 127
RC_TIMEOUT = 124

_TERMINATE_GRACE_SECONDS = 5.0
_USERINFO = re.compile(r"([a-z][a-z0-9+.-]*://)[^/?#\s]*@", re.IGNORECASE)


@dataclass(frozen=True)
class Result:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return self.returncode == 0


TraceHook = Callable[[Result, "Path | None"], None]


class Runner(Protocol):
    trace: TraceHook | None

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result: ...


class SubprocessRunner:
    """Runner over subprocess. Thread-safe. Never raises for command outcomes.

    Every command gets its own session. A Ctrl-C in the terminal therefore reaches only
    `mirror`, which lets the operations in flight finish (SYNC-40), and a timeout can end the
    whole process group: `git` leaves helpers such as `ssh` that would keep the pipes open.
    """

    def __init__(self, trace: TraceHook | None = None) -> None:
        self.trace = trace

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result:
        argv = tuple(args)
        started = time.monotonic()
        returncode, stdout, stderr = _execute(argv, cwd, env, timeout)
        result = Result(
            args=argv,
            returncode=returncode,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
            duration_seconds=time.monotonic() - started,
        )
        trace = self.trace
        if trace is not None:
            trace(result, cwd)
        return result


def _execute(
    argv: tuple[str, ...],
    cwd: Path | None,
    env: Mapping[str, str] | None,
    timeout: float | None,
) -> tuple[int, bytes, bytes]:
    try:
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=None if env is None else dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        if cwd is not None and not os.path.isdir(cwd):
            return RC_NOT_FOUND, b"", f"working folder not found: {cwd}".encode()
        return RC_NOT_FOUND, b"", f"program not found: {argv[0]}".encode()
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stdout = _end(process)
        return RC_TIMEOUT, stdout, f"timed out after {timeout:g} s".encode()
    except BaseException:
        _end(process)
        raise
    return process.returncode, stdout, stderr


def _end(process: subprocess.Popen[bytes]) -> bytes:
    """End the process group, politely first so that git removes its lock files."""
    _signal_group(process, signal.SIGTERM)
    try:
        return process.communicate(timeout=_TERMINATE_GRACE_SECONDS)[0]
    except subprocess.TimeoutExpired:
        _signal_group(process, signal.SIGKILL)
        return process.communicate()[0]


def _signal_group(process: subprocess.Popen[bytes], signum: int) -> None:
    try:
        os.killpg(process.pid, signum)
    except (ProcessLookupError, PermissionError):
        pass


_GIT_REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)


def git_env(ctx: Context) -> dict[str, str]:
    """The environment of every git command (SYNC-8)."""
    env = dict(ctx.environ)
    # Variables that point git at another repository must not reach a command meant for a mirror clone.
    for name in _GIT_REPOSITORY_VARIABLES:
        env.pop(name, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    return env


def redact_urls(text: str) -> str:
    """Hide the `user:password@` part of every URL in the text (SEC-6)."""
    return _USERINFO.sub(r"\1<redacted>@", text)


def quote_command(args: Sequence[str]) -> str:
    """The command for display: shell-quoted, without credentials in URLs."""
    return shlex.join(redact_urls(arg) for arg in args)

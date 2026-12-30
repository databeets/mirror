"""The live progress file (PROG)."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mirror.core.context import Context
from mirror.core.jsonio import read_json_or, write_json_atomic
from mirror.core.timeutil import utc_iso

_MIN_WRITE_INTERVAL_SECONDS = 1.0


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OverflowError):
        return False
    return True


class ProgressFile:
    """Writes progress.json. Thread-safe; throttled to one write a second.

    A change held back by the throttle is written by the next `update` call after the second has
    passed, so callers that wait should call `update()` without arguments now and then.
    """

    def __init__(self, path: Path, *, kind: str, ctx: Context) -> None:
        self.path = path
        self.kind = kind
        self._ctx = ctx
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None
        self._changed = False
        self._last_write = 0.0

    def start(self, *, phase: str) -> None:
        with self._lock:
            self._data = {
                "schema_version": 1,
                "kind": self.kind,
                "pid": self._ctx.pid,
                "started": utc_iso(self._ctx.clock.now()),
                "phase": phase,
                "done": 0,
                "total": 0,
                "failed": 0,
                "current": None,
                "github_requests": 0,
            }
            self._write()

    def set_phase(self, phase: str, *, total: int) -> None:
        with self._lock:
            if self._data is None:
                return
            self._data.update(phase=phase, done=0, total=total, failed=0, current=None)
            self._write()

    def update(
        self,
        *,
        done: int | None = None,
        failed: int | None = None,
        current: str | None = None,
        github_requests: int | None = None,
        total: int | None = None,
    ) -> None:
        """None leaves a field as it is."""
        given = {
            "done": done,
            "failed": failed,
            "current": current,
            "github_requests": github_requests,
            "total": total,
        }
        with self._lock:
            if self._data is None:
                return
            for key, value in given.items():
                if value is not None and self._data[key] != value:
                    self._data[key] = value
                    self._changed = True
            elapsed = self._ctx.clock.monotonic() - self._last_write
            if self._changed and elapsed >= _MIN_WRITE_INTERVAL_SECONDS:
                self._write()

    def close(self) -> None:
        with self._lock:
            if self._data is None:
                return
            self._data = None
            self.path.unlink(missing_ok=True)

    def _write(self) -> None:
        now = utc_iso(self._ctx.clock.now())
        write_json_atomic(self.path, {**(self._data or {}), "updated": now})
        self._last_write = self._ctx.clock.monotonic()
        self._changed = False


def read_progress(
    path: Path, *, alive: Callable[[int], bool] = pid_alive
) -> dict[str, Any] | None:
    data = read_json_or(path, None)
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or not alive(pid):
        return None
    return data

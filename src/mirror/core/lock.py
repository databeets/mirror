"""The run lock (LOCK)."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path

from mirror.core.context import Context
from mirror.core.errors import LockBusy
from mirror.core.jsonio import read_json_or
from mirror.core.timeutil import utc_iso


class RunLock:
    """Exclusive non-blocking flock on a file (LOCK-2). Usable as a context manager."""

    def __init__(self, path: Path, *, kind: str, label: str, ctx: Context) -> None:
        self.path = path
        self.kind = kind
        self.label = label
        self._ctx = ctx
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            raise RuntimeError("the lock is already held by this object")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise self._busy() from None
            # Written in place: replacing the file would leave the lock on the old one.
            holder = {
                "kind": self.kind,
                "pid": self._ctx.pid,
                "started": utc_iso(self._ctx.clock.now()),
            }
            os.ftruncate(fd, 0)
            os.write(fd, (json.dumps(holder, indent=2, sort_keys=True) + "\n").encode())
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            os.ftruncate(fd, 0)  # so that no later reader takes this run for the holder
        finally:
            os.close(fd)

    def __enter__(self) -> RunLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    def _busy(self) -> LockBusy:
        holder = read_json_or(self.path, None)
        if isinstance(holder, dict):
            kind, pid = holder.get("kind"), holder.get("pid")
            what = {"sync": "sync", "metadata": "metadata run"}.get(str(kind))
            if what is not None and isinstance(pid, int):
                message = f"another {self.label} {what} is running (pid {pid})"
                return LockBusy(message, kind=kind, pid=pid)
        return LockBusy(f"another {self.label} run is running", kind=None, pid=None)

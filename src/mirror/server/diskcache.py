"""Disk usage for the daemon: requests never wait for `du` (API-20)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from mirror.core.context import Context
from mirror.core.disk import DiskMeter, DiskReading


@dataclass
class _Entry:
    paths: tuple[Path, ...] = ()  # the paths of the latest request
    reading: DiskReading | None = None
    measured_paths: tuple[Path, ...] = ()
    generation: int = 0  # raised by invalidate()
    measured_generation: int = 0
    running: bool = False


def _start_daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


class CachedDiskMeter:
    """A DiskMeter that answers from its cache and measures in the background. Thread-safe."""

    def __init__(
        self,
        inner: DiskMeter,
        ctx: Context,
        *,
        max_age_seconds: float = 300.0,
        start_thread: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._inner = inner
        self._ctx = ctx
        self._max_age = max_age_seconds
        self._start_thread = start_thread or _start_daemon_thread
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}

    def measure(self, key: str, paths: Sequence[Path]) -> DiskReading | None:
        with self._lock:
            entry = self._entries.setdefault(key, _Entry())
            entry.paths = tuple(paths)
            cached = entry.reading
            # A reading of another root says nothing about this one.
            if cached is not None and not set(entry.paths) & set(entry.measured_paths):
                cached = None
            start = not entry.running and self._is_stale(entry)
            if start:
                entry.running = True
        if start:
            self._launch(key, entry)
        return cached

    def invalidate(self, key: str) -> None:
        """Make the next measure() start a new measurement."""
        with self._lock:
            self._entries.setdefault(key, _Entry()).generation += 1

    def _is_stale(self, entry: _Entry) -> bool:
        if entry.reading is None or entry.measured_generation != entry.generation:
            return True
        if entry.measured_paths != entry.paths:
            return True
        age = (self._ctx.clock.now() - entry.reading.measured_at).total_seconds()
        return not 0 <= age <= self._max_age

    def _launch(self, key: str, entry: _Entry) -> None:
        try:
            self._start_thread(lambda: self._run(key, entry))
        except BaseException:
            entry.running = False
            raise

    def _run(self, key: str, entry: _Entry) -> None:
        again = False
        try:
            with self._lock:
                paths, generation = entry.paths, entry.generation
            reading = self._inner.measure(key, paths)
            with self._lock:
                if reading is not None:
                    entry.reading = reading
                    entry.measured_paths = paths
                    entry.measured_generation = generation
                # Invalidated while `du` was running: the result is already out of date.
                again = entry.generation != generation
        finally:
            with self._lock:
                entry.running = again
        if again:
            self._launch(key, entry)

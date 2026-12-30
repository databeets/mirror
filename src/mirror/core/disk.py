"""Disk usage through `du` (STAT-7)."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from mirror.core.context import Context


@dataclass(frozen=True)
class DiskReading:
    bytes_by_path: Mapping[str, int]
    measured_at: datetime


class DiskMeter(Protocol):
    def measure(self, key: str, paths: Sequence[Path]) -> DiskReading | None:
        """`key` identifies the caller (the source name). None means "not measured yet"."""
        ...


class DuMeter:
    """Synchronous: runs `du -sk` on every call. Never raises."""

    def __init__(self, ctx: Context, *, timeout: float = 600.0) -> None:
        self._ctx = ctx
        self._timeout = timeout

    def measure(self, key: str, paths: Sequence[Path]) -> DiskReading | None:
        existing = [str(path) for path in paths if os.path.exists(path)]
        sizes: dict[str, int] = {}
        if existing:
            result = self._ctx.runner.run(
                ["du", "-sk", *existing], env=dict(self._ctx.environ), timeout=self._timeout
            )
            for line in result.stdout.splitlines():
                kib, tab, path = line.partition("\t")
                if tab and path in existing and kib.strip().isdecimal():
                    sizes[path] = int(kib) * 1024
        return DiskReading(sizes, self._ctx.clock.now())

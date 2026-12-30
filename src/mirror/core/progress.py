"""Item lines and the progress line on stdout (OUT-2 to OUT-6)."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass

from mirror.core.context import Context
from mirror.core.timeutil import format_elapsed

_ERASE_TO_END = "\x1b[K"


@dataclass
class ProgressState:
    done: int = 0
    total: int = 0
    failed: int = 0
    current: str = ""
    elapsed_seconds: float = 0.0
    requests: int = 0
    request_limit: int = 0


def sync_progress_line(state: ProgressState) -> str:
    percent = state.done * 100 // state.total if state.total else 0
    line = (
        f"sync {state.done}/{state.total} ({percent}%), failed {state.failed}, "
        f"elapsed {format_elapsed(state.elapsed_seconds)}"
    )
    return f"{line}, {state.current}" if state.current else line


def metadata_progress_line(state: ProgressState) -> str:
    line = (
        f"metadata {state.done}/{state.total}, "
        f"requests {state.requests}/{state.request_limit}, "
        f"elapsed {format_elapsed(state.elapsed_seconds)}"
    )
    return f"{line}, current: {state.current}" if state.current else line


class Reporter:
    """Per-item lines plus a progress line. Thread-safe. Terminal or plain by stream.isatty().

    The reporter has no thread of its own: whoever waits for the workers calls `tick` at least
    once a second. The progress line exists between `start` and `finish`; `line`, `always` and
    `warn` work at any time.
    """

    def __init__(
        self,
        ctx: Context,
        *,
        formatter: Callable[[ProgressState], str],
        quiet: bool = False,
        every_items: int = 25,
        every_seconds: float = 15.0,
    ) -> None:
        self.state = ProgressState()
        self._ctx = ctx
        self._formatter = formatter
        self._quiet = quiet
        self._every_items = every_items
        self._every_seconds = every_seconds
        self._terminal = ctx.stdout.isatty()
        self._lock = threading.RLock()
        self._active = False
        self._drawn = False
        self._started = 0.0
        self._last_emit = 0.0
        self._ended_since_emit = 0

    def start(self, total: int) -> None:
        with self._lock:
            self.state.done = self.state.failed = 0
            self.state.total = total
            self.state.current = ""
            self._started = self._last_emit = self._ctx.clock.monotonic()
            self._ended_since_emit = 0
            self._active = True
            self._draw()

    def line(self, text: str) -> None:
        if not self._quiet:
            self.always(text)

    def always(self, text: str) -> None:
        with self._lock:
            self._clear()
            self._ctx.out(text)
            self._draw()

    def warn(self, text: str) -> None:
        """`Context.warn` without garbling the progress line; shown even when quiet."""
        with self._lock:
            self._clear()
            self._ctx.stdout.flush()
            self._ctx.warn(text)
            self._draw()

    def begin(self, current: str) -> None:
        with self._lock:
            self.state.current = current
            self._draw()

    def end(self, *, failed: bool = False) -> None:
        with self._lock:
            self.state.done += 1
            if failed:
                self.state.failed += 1
            self._ended_since_emit += 1
            self.tick()

    def set_requests(self, spent: int, limit: int) -> None:
        with self._lock:
            self.state.requests = spent
            self.state.request_limit = limit

    def tick(self) -> None:
        with self._lock:
            if self._terminal:
                self._draw()
            elif self._active and not self._quiet:
                now = self._ctx.clock.monotonic()
                if (
                    self._ended_since_emit >= self._every_items
                    or now - self._last_emit >= self._every_seconds
                ):
                    self._ctx.out(self._text())
                    self._last_emit = now
                    self._ended_since_emit = 0

    def finish(self, summary: str) -> None:
        with self._lock:
            self._clear()
            self._active = False
            self._ctx.out(summary)

    def _text(self) -> str:
        self.state.elapsed_seconds = self._ctx.clock.monotonic() - self._started
        return self._formatter(self.state)

    def _draw(self) -> None:
        if not (self._terminal and self._active) or self._quiet:
            return
        text = self._text()
        width = self._width()
        if width:
            text = text[: width - 1]  # a wrapped line could not be rewritten in place
        self._ctx.stdout.write(f"\r{text}{_ERASE_TO_END}")
        self._ctx.stdout.flush()
        self._drawn = True

    def _clear(self) -> None:
        if self._drawn:
            self._ctx.stdout.write(f"\r{_ERASE_TO_END}")
            self._drawn = False

    def _width(self) -> int:
        try:
            return os.get_terminal_size(self._ctx.stdout.fileno()).columns
        except (OSError, ValueError):  # io.UnsupportedOperation is both
            return 0

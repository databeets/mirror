"""Scheduled syncs, each one a child process (DMN-3 to DMN-9, DMN-13)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mirror.core.context import Context
from mirror.core.errors import ConfigError
from mirror.core.schedule import missed_slot, next_slot, slots_between
from mirror.core.source import Source
from mirror.core.timeutil import parse_utc


@dataclass
class ScheduledSource:
    name: str
    config_path: Path | None
    """The explicit path from --config, or None for the search order."""
    running: bool = False
    last_error: str | None = None
    """The last config error that was logged."""


def _start_daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


class Scheduler:
    def __init__(
        self,
        ctx: Context,
        sources: Mapping[str, Source],
        configs: Mapping[str, Path],
        *,
        log: Callable[[str], None],
        on_finished: Callable[[str], None] | None = None,
        start_thread: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._ctx = ctx
        self._sources = dict(sorted(sources.items()))
        self._states = {name: ScheduledSource(name, configs.get(name)) for name in self._sources}
        self._log_line = log
        self._on_finished = on_finished
        self._start_thread = start_thread or _start_daemon_thread
        self._previous: datetime | None = None
        self._fired: dict[str, datetime] = {}
        # Keeps log lines and the relayed output of children from interleaving.
        self._output = threading.RLock()

    def tick(self) -> list[str]:
        """One pass at the current time; returns the names of the sources it started."""
        now = self._ctx.clock.now()
        previous, self._previous = self._previous, now
        started = []
        for name, source in self._sources.items():
            try:
                if self._tick_source(source, self._states[name], previous, now):
                    started.append(name)
            except Exception as exc:  # one broken source must not stop the others
                self._not_scheduled(self._states[name], str(exc) or type(exc).__name__)
        return started

    def next_run(self, name: str) -> datetime | None:
        try:
            path = self._config_path(name)
            if path is None:
                return None
            schedule = self._sources[name].schedule(self._ctx, path)
        except ConfigError:
            return None
        return next_slot(schedule, self._ctx.clock.now(), self._ctx.clock.local_zone())

    def is_running(self, name: str) -> bool:
        return self._states[name].running

    def run_forever(self, stop: threading.Event, *, interval: float = 30.0) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # the scheduler thread must survive
                self._log(f"scheduler error: {exc}")
            stop.wait(interval)

    def _config_path(self, name: str) -> Path | None:
        found = self._sources[name].find_config(self._ctx, self._states[name].config_path)
        return None if found is None else self._ctx.cwd / found

    def _tick_source(
        self,
        source: Source,
        state: ScheduledSource,
        previous: datetime | None,
        now: datetime,
    ) -> bool:
        path = self._config_path(state.name)
        if path is None:
            state.last_error = None
            return False
        schedule = source.schedule(self._ctx, path)
        zone = self._ctx.clock.local_zone()
        if previous is None:  # DMN-13
            missed = missed_slot(schedule, self._last_sync(source, path), now, zone)
            due = [] if missed is None else [missed]
        else:
            due = slots_between(schedule, previous, now, zone)
        state.last_error = None
        # A wall clock set back must not fire a slot a second time.
        fired = self._fired.get(state.name)
        due = [slot for slot in due if fired is None or slot[0] > fired]
        if not due:
            return False
        instant, hhmm = due[-1]
        self._fired[state.name] = instant
        if state.running:
            self._log(f"{state.name}: slot {hhmm} skipped, a sync is still running")
            return False
        return self._start(source, state, path, hhmm)

    def _last_sync(self, source: Source, path: Path) -> datetime | None:
        records = source.list_runs(self._ctx, path, limit=1, kind="sync")
        if not records:
            return None
        try:
            return parse_utc(records[0].get("started"))
        except (TypeError, ValueError):
            return None

    def _not_scheduled(self, state: ScheduledSource, message: str) -> None:
        if message != state.last_error:
            state.last_error = message
            self._log(f"{state.name}: not scheduled: {message}")

    def _start(self, source: Source, state: ScheduledSource, path: Path, hhmm: str) -> bool:
        if self._ctx.executable is None:
            self._log(f"{state.name}: cannot start a sync: the mirror command was not found")
            return False
        command = [str(self._ctx.executable), *source.sync_args(path)]
        self._log(f"{state.name}: starting scheduled sync (slot {hhmm})")
        state.running = True
        try:
            self._start_thread(lambda: self._run_child(state, command))
        except BaseException:
            state.running = False
            raise
        return True

    def _run_child(self, state: ScheduledSource, command: list[str]) -> None:
        try:
            began = self._ctx.clock.monotonic()
            result = self._ctx.runner.run(command, env=dict(self._ctx.environ))
            seconds = self._ctx.clock.monotonic() - began
            with self._output:
                self._relay(result.stdout, self._ctx.stdout)
                self._relay(result.stderr, self._ctx.stderr)
                self._log(
                    f"{state.name}: sync finished with exit {result.returncode} in {seconds:.1f} s"
                )
        finally:
            state.running = False
        if self._on_finished is not None:
            try:
                self._on_finished(state.name)
            except Exception as exc:
                self._log(f"{state.name}: could not refresh after the sync: {exc}")

    def _relay(self, text: str, stream) -> None:
        if text:
            stream.write(text if text.endswith("\n") else text + "\n")
            stream.flush()

    def _log(self, message: str) -> None:
        with self._output:
            self._log_line(message)

"""`mirror serve`: the scheduler and the HTTP server in one process (DMN)."""

from __future__ import annotations

import signal
import threading
from collections.abc import Mapping
from pathlib import Path

from mirror.core import registry
from mirror.core.context import Context
from mirror.core.disk import DuMeter
from mirror.core.errors import MirrorError
from mirror.core.timeutil import utc_iso
from mirror.server.diskcache import CachedDiskMeter
from mirror.server.httpapi import ApiState, make_server
from mirror.server.scheduler import Scheduler

_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def serve(
    ctx: Context,
    *,
    port: int,
    configs: Mapping[str, Path],
    schedule: bool = True,
    stop: threading.Event | None = None,
) -> int:
    """Run until `stop` is set, or until SIGINT or SIGTERM when `stop` is None."""
    if schedule and ctx.executable is None:
        raise MirrorError(
            "cannot determine the path of the mirror command, which scheduled syncs need; "
            "install mirror or use --no-schedule"
        )
    sources = registry.all_sources()
    disk = CachedDiskMeter(DuMeter(ctx), ctx)
    state = ApiState(
        ctx=ctx,
        sources=sources,
        configs=configs,
        disk=disk,
        started=ctx.clock.now(),
        port=port,
        scheduler_enabled=schedule,
    )
    try:
        server = make_server(state)
    except OSError as exc:
        raise MirrorError(f"cannot listen on 127.0.0.1:{port}: {exc.strerror or exc}") from exc

    def log(message: str) -> None:
        ctx.out(f"{utc_iso(ctx.clock.now())} {message}")

    def refresh_disk(name: str) -> None:
        disk.invalidate(name)
        source = sources[name]
        # Asking for the status is what tells the meter which paths to measure.
        source.status(ctx, source.find_config(ctx, configs.get(name)), disk=disk)

    received: list[int] = []
    previous_handlers = {}
    try:
        if stop is None:
            stop = threading.Event()
            if threading.current_thread() is threading.main_thread():
                for signum in _SIGNALS:
                    # Only a note: Event.set() inside a handler can deadlock with wait().
                    previous_handlers[signum] = signal.signal(
                        signum, lambda number, _frame: received.append(number)
                    )
        log(f"serving on http://127.0.0.1:{state.port}")
        serving = threading.Thread(target=server.serve_forever, args=(0.2,), daemon=True)
        serving.start()
        try:
            if schedule:
                scheduler = Scheduler(
                    ctx, sources, configs, log=log, on_finished=refresh_disk
                )
                threading.Thread(target=scheduler.run_forever, args=(stop,), daemon=True).start()
            while not received and not stop.wait(0.2):
                pass
        finally:
            stop.set()
            server.shutdown()
    finally:
        server.server_close()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    return 0

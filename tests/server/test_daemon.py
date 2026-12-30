from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import threading
import time

import pytest

from mirror.core.errors import MirrorError
from mirror.core.testing import ok
from mirror.server import daemon


def wait_for(condition, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        threading.Event().wait(0.01)


def port_of(ctx) -> int:
    wait_for(lambda: "serving on" in ctx.stdout.getvalue())
    return int(ctx.stdout.getvalue().split("127.0.0.1:")[1].split()[0])


def fetch(port: int, path: str) -> dict:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", path)
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


@pytest.fixture
def running(ctx):
    started = []

    def start(**options):
        stop, result = threading.Event(), []
        thread = threading.Thread(
            target=lambda: result.append(
                daemon.serve(ctx, port=0, configs={}, stop=stop, **options)
            ),
            daemon=True,
        )
        thread.start()
        started.append((stop, thread))
        return stop, thread, result

    yield start
    for stop, thread in started:
        stop.set()
        thread.join(10)


def test_dmn_1_dmn_9_serves_until_stopped(ctx, source, runner, running):
    stop, thread, result = running(schedule=False)
    port = port_of(ctx)
    assert ctx.stdout.getvalue() == (
        f"2026-10-25T13:15:00Z serving on http://127.0.0.1:{port}\n"
    )
    assert fetch(port, "/api/v1/health")["scheduler"] is False
    stop.set()
    thread.join(10)
    assert result == [0] and runner.calls == []
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_dmn_1_scheduler_starts_the_catch_up_sync_and_refreshes_disk(
    ctx, source, runner, running
):
    runner.on(["/opt/mirror/bin/mirror"], ok("child output\n"))
    runner.on(["du"], ok(f"4\t{ctx.home}\n"))
    running()
    port = port_of(ctx)
    wait_for(lambda: "sync finished with exit 0" in ctx.stdout.getvalue())
    assert "Z fake: starting scheduled sync (slot 06:15)\n" in ctx.stdout.getvalue()
    assert "child output\n" in ctx.stdout.getvalue()
    wait_for(lambda: runner.calls_matching(["du"]))  # API-20: measured when a sync ends
    wait_for(lambda: fetch(port, "/api/v1/sources/fake/status")["disk"] == {"bytes": 4096})
    assert fetch(port, "/api/v1/health")["scheduler"] is True


def test_dmn_10_port_in_use(ctx, source):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        with pytest.raises(MirrorError, match=rf"^cannot listen on 127\.0\.0\.1:{port}: .+") as info:
            daemon.serve(ctx, port=port, configs={}, stop=threading.Event())
    assert info.value.exit_code == 2
    assert ctx.stdout.getvalue() == ""


def test_dmn_6_scheduling_needs_the_executable(ctx, source):
    ctx.executable = None
    with pytest.raises(MirrorError, match="--no-schedule"):
        daemon.serve(ctx, port=0, configs={}, stop=threading.Event())


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_dmn_11_signals_stop_the_daemon(ctx, source, signum):
    before = signal.getsignal(signum)

    def send():
        wait_for(lambda: "serving on" in ctx.stdout.getvalue())  # the handlers are in place
        os.kill(os.getpid(), signum)

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    assert daemon.serve(ctx, port=0, configs={}, schedule=False) == 0
    sender.join(10)
    assert signal.getsignal(signum) == before


def test_dmn_11_a_child_that_outlives_the_daemon_can_still_write(ctx):
    """The daemon reads a child's output through pipes, which close when the daemon exits."""
    for name in ("stdout", "stderr"):
        read_end, write_end = os.pipe()
        os.close(read_end)
        stream = os.fdopen(write_end, "w")
        setattr(ctx, name, stream)
        write = ctx.out if name == "stdout" else ctx.warn
        write("first")
        write("second")
        assert getattr(ctx, name) is not stream
        getattr(ctx, name).close()
        with pytest.raises(BrokenPipeError):
            stream.close()

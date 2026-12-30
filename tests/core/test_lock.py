from __future__ import annotations

import json
import subprocess
import sys

import pytest

from mirror.core.errors import EXIT_CANNOT_RUN, LockBusy
from mirror.core.lock import RunLock


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "sync.lock"


def lock(path, ctx, kind="sync") -> RunLock:
    return RunLock(path, kind=kind, label="mirror github", ctx=ctx)


def test_lock_2_content_while_held_and_reuse_after_release(path, ctx):
    with lock(path, ctx):
        assert json.loads(path.read_text()) == {
            "kind": "sync",
            "pid": ctx.pid,
            "started": "2026-10-25T13:15:00Z",
        }
    assert path.exists()
    with lock(path, ctx, "metadata"):
        assert json.loads(path.read_text())["kind"] == "metadata"


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("sync", "another mirror github sync is running (pid {pid})"),
        ("metadata", "another mirror github metadata run is running (pid {pid})"),
    ],
)
def test_lock_3_message_names_the_holder(path, ctx, kind, message):
    with lock(path, ctx, kind):
        with pytest.raises(LockBusy) as caught:
            lock(path, ctx).acquire()
        assert str(caught.value) == message.format(pid=ctx.pid)
        assert (caught.value.kind, caught.value.pid) == (kind, ctx.pid)
        assert caught.value.exit_code == EXIT_CANNOT_RUN
        # The refused attempt did not disturb the holder.
        assert json.loads(path.read_text())["kind"] == kind


@pytest.mark.parametrize("content", ["", "{", "[]", '{"kind": "other", "pid": 1}'])
def test_lock_3_unreadable_content(path, ctx, content):
    with lock(path, ctx):
        path.write_text(content)
        with pytest.raises(LockBusy) as caught:
            lock(path, ctx).acquire()
    assert str(caught.value) == "another mirror github run is running"
    assert (caught.value.kind, caught.value.pid) == (None, None)


def test_release_is_idempotent_and_follows_errors(path, ctx):
    held = lock(path, ctx)
    held.release()
    with pytest.raises(RuntimeError, match="boom"):
        with held:
            raise RuntimeError("boom")
    held.release()
    lock(path, ctx).acquire()


def test_lock_2_released_when_the_process_dies(path, ctx):
    path.parent.mkdir()
    code = (
        "import fcntl, os, sys; f = open(sys.argv[1], 'w'); fcntl.flock(f, fcntl.LOCK_EX);"
        "print('held', flush=True); sys.stdin.read()"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    with holder:
        holder.stdout.readline()
        with pytest.raises(LockBusy):
            lock(path, ctx).acquire()
        holder.kill()
        holder.wait()
    with lock(path, ctx):
        pass

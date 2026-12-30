from __future__ import annotations

import json
import os

import pytest

from mirror.core.progressfile import ProgressFile, pid_alive, read_progress


@pytest.fixture
def path(tmp_path):
    return tmp_path / "progress.json"


@pytest.fixture
def progress(path, ctx):
    return ProgressFile(path, kind="sync", ctx=ctx)


def test_prog_1_and_2_start_in_the_scope_phase(path, progress, ctx):
    progress.start(phase="scope")
    assert json.loads(path.read_text()) == {
        "schema_version": 1,
        "kind": "sync",
        "pid": ctx.pid,
        "started": "2026-10-25T13:15:00Z",
        "updated": "2026-10-25T13:15:00Z",
        "phase": "scope",
        "done": 0,
        "total": 0,
        "failed": 0,
        "current": None,
        "github_requests": 0,
    }


def test_prog_3_phase_change_starts_again_and_is_written_at_once(path, progress):
    progress.start(phase="scope")
    progress.update(done=3, failed=1, current="a/b", github_requests=9)
    progress.set_phase("git", total=5)
    data = json.loads(path.read_text())
    assert (data["phase"], data["done"], data["total"], data["failed"]) == ("git", 0, 5, 0)
    assert (data["current"], data["github_requests"]) == (None, 9)


def test_prog_4_at_most_one_write_a_second_and_only_on_change(path, progress, clock):
    progress.start(phase="git")
    progress.update(done=1)
    assert json.loads(path.read_text())["done"] == 0
    clock.advance(1)
    progress.update()  # writes what the throttle held back
    data = json.loads(path.read_text())
    assert (data["done"], data["updated"]) == (1, "2026-10-25T13:15:01Z")
    clock.advance(5)
    progress.update(done=1)
    assert json.loads(path.read_text())["updated"] == "2026-10-25T13:15:01Z"


def test_prog_5_close_removes_the_file_for_good(path, progress, clock):
    progress.close()
    progress.start(phase="git")
    progress.close()
    progress.close()
    clock.advance(5)
    progress.update(done=1)
    progress.set_phase("metadata", total=1)
    assert not path.exists()


def test_prog_6_reader(path, progress, ctx):
    assert read_progress(path) is None
    progress.start(phase="git")
    assert read_progress(path)["pid"] == ctx.pid
    assert read_progress(path, alive=lambda pid: False) is None
    for bad in ("{", "[]", "{}", '{"pid": "1"}', '{"pid": true}'):
        path.write_text(bad)
        assert read_progress(path, alive=lambda pid: True) is None


def test_pid_alive(monkeypatch):
    assert pid_alive(os.getpid())
    assert not pid_alive(0)
    assert not pid_alive(-1)
    assert not pid_alive(10**30)

    def raising(error):
        def kill(pid, signum):
            raise error

        return kill

    monkeypatch.setattr(os, "kill", raising(PermissionError()))
    assert pid_alive(5)
    monkeypatch.setattr(os, "kill", raising(ProcessLookupError()))
    assert not pid_alive(5)

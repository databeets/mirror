from __future__ import annotations

import pytest

from mirror.core.progress import (
    ProgressState,
    Reporter,
    metadata_progress_line,
    sync_progress_line,
)
from mirror.core.testing import make_context


def test_out_2_sync_line():
    state = ProgressState(done=212, total=535, failed=1, current="clone acme/api")
    state.elapsed_seconds = 401
    assert sync_progress_line(state) == (
        "sync 212/535 (39%), failed 1, elapsed 6:41, clone acme/api"
    )
    assert sync_progress_line(ProgressState()) == "sync 0/0 (0%), failed 0, elapsed 0:00"


def test_out_3_metadata_line():
    state = ProgressState(
        done=120, total=536, current="acme/api", elapsed_seconds=40, requests=480, request_limit=1500
    )
    assert metadata_progress_line(state) == (
        "metadata 120/536, requests 480/1500, elapsed 0:40, current: acme/api"
    )


@pytest.fixture
def plain(ctx):
    return Reporter(ctx, formatter=sync_progress_line)


def test_out_5_plain_line_after_25_items(ctx, plain):
    plain.start(60)
    for _ in range(49):
        plain.end()
    assert ctx.stdout.getvalue() == "sync 25/60 (41%), failed 0, elapsed 0:00\n"
    plain.end(failed=True)
    assert ctx.stdout.getvalue().splitlines()[1] == "sync 50/60 (83%), failed 1, elapsed 0:00"


def test_out_5_plain_line_after_15_seconds_counted_from_the_last_one(ctx, clock, plain):
    plain.tick()
    plain.start(60)
    clock.advance(14)
    plain.tick()
    assert ctx.stdout.getvalue() == ""
    clock.advance(1)
    plain.begin("fetch a/b")
    plain.tick()
    plain.tick()
    assert ctx.stdout.getvalue() == "sync 0/60 (0%), failed 0, elapsed 0:15, fetch a/b\n"


def test_out_5_no_control_characters(ctx, plain):
    plain.start(1)
    plain.begin("x")
    plain.line("clone a/b")
    plain.end()
    plain.finish("done")
    assert ctx.stdout.getvalue() == "clone a/b\ndone\n"


def test_out_4_terminal_redraws_in_place(tmp_path):
    ctx = make_context(tmp_path, tty=True)
    reporter = Reporter(ctx, formatter=lambda state: f"P{state.done}")
    reporter.line("before")
    reporter.start(2)
    reporter.end()
    reporter.line("item")
    reporter.finish("summary")
    assert ctx.stdout.getvalue() == (
        "before\n\rP0\x1b[K\rP1\x1b[K\r\x1b[Kitem\n\rP1\x1b[K\r\x1b[Ksummary\n"
    )


@pytest.mark.parametrize("tty", [True, False])
def test_out_6_quiet_prints_only_summary_and_forced_lines(tmp_path, tty):
    ctx = make_context(tmp_path, tty=tty)
    reporter = Reporter(ctx, formatter=sync_progress_line, quiet=True)
    reporter.start(100)
    for _ in range(30):
        reporter.end()
    ctx.clock.advance(60)
    reporter.tick()
    reporter.line("clone a/b")
    reporter.always("changed a/b: x")
    reporter.warn("held back")
    reporter.finish("done")
    assert ctx.stdout.getvalue() == "changed a/b: x\ndone\n"
    assert ctx.stderr.getvalue() == "warning: held back\n"


def test_start_keeps_requests_and_resets_the_rest(plain):
    plain.set_requests(1, 1500)
    plain.start(3)
    plain.end(failed=True)
    plain.start(4)
    state = plain.state
    assert (state.done, state.total, state.failed) == (0, 4, 0)
    assert (state.requests, state.request_limit) == (1, 1500)

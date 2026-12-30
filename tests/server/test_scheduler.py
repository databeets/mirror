from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

from mirror.core.testing import fail, ok
from mirror.server.scheduler import Scheduler

MIRROR = "/opt/mirror/bin/mirror"
UTC = timezone.utc


def at(text: str) -> datetime:
    return datetime.fromisoformat(f"2026-10-{text}+00:00")


def record(started: str, kind: str = "sync") -> dict:
    return {"id": "x", "kind": kind, "started": started}


@pytest.fixture
def lines() -> list[str]:
    return []


@pytest.fixture
def children(runner):
    runner.on([MIRROR], ok("sync done\n", "warning: w"))
    return lambda: runner.calls_matching([MIRROR])


@pytest.fixture
def start(ctx, registered, lines):
    def make(configs=None, *, inline=True, **options):
        if inline:
            options.setdefault("start_thread", lambda target: target())
        return Scheduler(ctx, registered, configs or {}, log=lines.append, **options)

    return make


@pytest.fixture
def quiet_start(source):
    """The source has synced just now, so there is nothing to catch up on."""
    source.runs = [record("2026-10-25T13:15:00Z")]
    return source


def test_dmn_4_a_slot_fires_once(clock, quiet_start, start, children):
    clock.set(at("26T06:14:45"))
    scheduler = start()
    assert scheduler.tick() == []
    clock.set(at("26T06:15:00"))
    assert scheduler.tick() == ["fake"]
    for _ in range(5):
        clock.advance(30)
        assert scheduler.tick() == []
    assert len(children()) == 1


def test_dmn_5_1_several_times_give_several_runs_a_day(clock, quiet_start, start, children):
    quiet_start.slots = ("06:15", "18:15")
    clock.set(at("26T00:00:00"))
    quiet_start.runs = [record("2026-10-25T18:15:00Z")]
    scheduler = start()
    for _ in range(24 * 120):
        scheduler.tick()
        clock.advance(30)
    assert len(children()) == 2


def test_dmn_5_2_missed_slots_run_once_after_waking(clock, quiet_start, start, children, lines):
    quiet_start.slots = ("06:15", "18:15")
    scheduler = start()
    scheduler.tick()
    clock.set(at("28T12:00:00"))  # five slots passed while asleep
    assert scheduler.tick() == ["fake"]
    clock.advance(30)
    assert scheduler.tick() == []
    assert len(children()) == 1
    assert "fake: starting scheduled sync (slot 06:15)" in lines


def test_dmn_5_3_slots_before_the_start_are_not_run(clock, quiet_start, start, children):
    clock.set(at("26T07:00:00"))
    quiet_start.runs = [record("2026-10-26T06:15:02Z")]
    scheduler = start()
    scheduler.tick()
    clock.advance(30)
    scheduler.tick()
    assert children() == []


def test_dmn_5_4_a_schedule_change_is_picked_up(clock, quiet_start, start, children):
    scheduler = start()
    scheduler.tick()
    quiet_start.slots = ("13:16",)
    clock.advance(60)
    assert scheduler.tick() == ["fake"]


def test_dmn_4_slots_are_local_times(ctx, quiet_start, start, children):
    from mirror.core.testing import FakeClock

    ctx.clock = FakeClock(at("25T13:15:00"), zone=timezone(timedelta(hours=-7)))
    quiet_start.slots = ("06:16",)
    scheduler = start()
    scheduler.tick()
    ctx.clock.advance(60)
    assert scheduler.tick() == ["fake"]
    assert scheduler.next_run("fake") == at("26T13:16:00")


def test_a_clock_set_back_does_not_fire_a_slot_again(clock, quiet_start, start, children):
    clock.set(at("26T06:14:00"))
    scheduler = start()
    scheduler.tick()
    clock.set(at("26T06:15:10"))
    scheduler.tick()
    clock.set(at("26T06:14:00"))
    scheduler.tick()
    clock.set(at("26T06:15:10"))
    scheduler.tick()
    assert len(children()) == 1


def test_dmn_6_the_child_command_and_environment(ctx, clock, quiet_start, start, children):
    ctx.environ = {"MIRROR_ROOT": "/data"}
    scheduler = start()
    scheduler.tick()
    clock.set(at("26T06:15:00"))
    scheduler.tick()
    (call,) = children()
    assert call.args == (MIRROR, "fake", "sync", "--config", str(ctx.cwd / "mirror-fake.toml"))
    assert call.env == {"MIRROR_ROOT": "/data"}
    assert call.timeout is None


def test_dmn_2_explicit_config_is_made_absolute(ctx, clock, source, start, children):
    scheduler = start({"fake": ctx.cwd.__class__("other.toml")})
    scheduler.tick()
    assert children()[0].args[-1] == str(ctx.cwd / "other.toml")


def test_dmn_7_no_overlap_while_the_child_runs(clock, quiet_start, start, children, lines):
    waiting = []
    quiet_start.slots = ("13:16", "13:17", "13:18")
    scheduler = start(inline=False, start_thread=waiting.append)
    scheduler.tick()
    clock.advance(60)
    assert scheduler.tick() == ["fake"]
    assert scheduler.is_running("fake")
    clock.advance(60)
    assert scheduler.tick() == []
    assert "fake: slot 13:17 skipped, a sync is still running" in lines
    waiting.pop()()
    assert not scheduler.is_running("fake")
    clock.advance(60)
    assert scheduler.tick() == ["fake"]


def test_dmn_7_a_child_that_exits_2_is_not_retried(clock, quiet_start, start, runner, lines):
    runner.on([MIRROR], fail(2, "mirror: error: another mirror github sync is running\n"))
    scheduler = start()
    scheduler.tick()
    clock.set(at("26T06:15:00"))
    scheduler.tick()
    clock.advance(30)
    scheduler.tick()
    assert len(runner.calls) == 1
    assert "fake: sync finished with exit 2 in 0.0 s" in lines


def test_dmn_9_log_lines_and_child_output(ctx, clock, source, start, runner, lines):
    def child(call):
        clock.advance(131)
        return ok("sync done\n", "warning: w")

    finished = []
    runner.on([MIRROR], child)
    start(on_finished=finished.append).tick()
    assert lines == [
        "fake: starting scheduled sync (slot 06:15)",
        "fake: sync finished with exit 0 in 131.0 s",
    ]
    assert ctx.stdout.getvalue() == "sync done\n"
    assert ctx.stderr.getvalue() == "warning: w\n"
    assert finished == ["fake"]


def test_dmn_3_a_config_error_is_logged_once_per_distinct_error(
    clock, add_source, start, children, lines
):
    broken, healthy = add_source("broken"), add_source("healthy")
    broken.config_error = "bad file"
    healthy.runs = [record("2026-10-25T13:15:00Z")]
    scheduler = start()
    scheduler.tick()
    clock.set(at("26T06:15:00"))
    assert scheduler.tick() == ["healthy"]
    broken.config_error = "other problem"
    clock.advance(30)
    scheduler.tick()
    assert [line for line in lines if "not scheduled" in line] == [
        "broken: not scheduled: bad file",
        "broken: not scheduled: other problem",
    ]
    assert scheduler.next_run("broken") is None


def test_an_unexpected_error_of_one_source_does_not_stop_the_others(
    add_source, start, children, lines
):
    broken = add_source("broken")
    add_source("healthy")

    def explode(ctx, config_path):
        raise OSError("disk gone")

    broken.schedule = explode
    assert start().tick() == ["healthy"]
    assert "broken: not scheduled: disk gone" in lines


def test_dmn_2_a_source_without_config_is_never_scheduled(clock, source, start, children, lines):
    source.config = None
    scheduler = start()
    scheduler.tick()
    clock.set(at("27T07:00:00"))
    scheduler.tick()
    assert children() == [] and lines == [] and source.calls == []
    assert scheduler.next_run("fake") is None


@pytest.mark.parametrize(
    "runs, expected",
    [
        ([], 1),
        ([record("2026-10-23T00:00:00Z")], 1),
        ([record("2026-10-25T06:14:59Z")], 1),
        ([record("2026-10-25T06:15:00Z")], 0),
        ([record("2026-10-25T09:00:00Z")], 0),
        ([record("2026-10-25T09:00:00Z", "metadata")], 1),
    ],
)
def test_dmn_13_catch_up_at_start(source, start, children, runs, expected):
    source.runs = runs
    scheduler = start()
    scheduler.tick()
    scheduler.tick()
    assert len(children()) == expected
    assert ("list_runs", source.config, 1, "sync") in source.calls


def test_dmn_13_one_run_however_many_slots_were_missed(source, start, children, lines):
    source.slots = ("01:00", "06:15", "12:00")
    start().tick()
    assert len(children()) == 1
    assert lines[0] == "fake: starting scheduled sync (slot 12:00)"


def test_dmn_13_a_bad_config_at_start_is_not_caught_up_later(clock, source, start, children):
    source.config_error = "bad"
    scheduler = start()
    scheduler.tick()
    source.config_error = None
    clock.advance(30)
    scheduler.tick()
    assert children() == []


def test_dmn_4_run_forever_ticks_every_30_seconds(clock, quiet_start, start, children):
    quiet_start.slots = ("13:17",)
    waits = []

    class Stop(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            clock.advance(timeout)
            if len(waits) == 6:
                self.set()
            return self.is_set()

    start().run_forever(Stop())
    assert waits == [30.0] * 6
    assert len(children()) == 1

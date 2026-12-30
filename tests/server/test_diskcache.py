from __future__ import annotations

from pathlib import Path

import pytest

from mirror.core.disk import DiskReading
from mirror.server.diskcache import CachedDiskMeter

A, B = Path("/r/a"), Path("/r/b")


class Meter:
    def __init__(self, clock):
        self.clock = clock
        self.calls = []

    def measure(self, key, paths):
        self.calls.append((key, tuple(paths)))
        return DiskReading({str(paths[0]): len(self.calls)}, self.clock.now())


@pytest.fixture
def inner(clock):
    return Meter(clock)


@pytest.fixture
def pending():
    return []


@pytest.fixture
def disk(inner, ctx, pending):
    return CachedDiskMeter(inner, ctx, start_thread=pending.append)


def value(reading):
    return None if reading is None else list(reading.bytes_by_path.values())[0]


def test_api_20_null_until_the_first_measurement_has_ended(disk, inner, pending):
    assert disk.measure("s", [A]) is None
    assert disk.measure("s", [A]) is None
    assert len(pending) == 1 and inner.calls == []  # one at a time, nothing waited for
    pending.pop()()
    assert value(disk.measure("s", [A])) == 1
    assert pending == []


def test_api_20_reused_for_300_seconds_then_old_value_while_measuring(disk, clock, pending):
    disk.measure("s", [A])
    pending.pop()()
    clock.advance(300)
    assert value(disk.measure("s", [A])) == 1 and pending == []
    clock.advance(1)
    assert value(disk.measure("s", [A])) == 1
    assert value(disk.measure("s", [A])) == 1 and len(pending) == 1
    pending.pop()()
    assert value(disk.measure("s", [A])) == 2


def test_api_20_sources_are_measured_separately(disk, pending):
    disk.measure("s", [A])
    disk.measure("t", [B])
    assert len(pending) == 2


def test_invalidate_starts_a_new_measurement(disk, pending):
    disk.measure("s", [A])
    pending.pop()()
    disk.invalidate("s")
    assert value(disk.measure("s", [A])) == 1
    assert len(pending) == 1


def test_invalidate_during_a_measurement_measures_again(disk, inner, pending):
    disk.measure("s", [A])
    original = inner.measure

    def measure(key, paths):
        if not inner.calls:
            disk.invalidate("s")
        return original(key, paths)

    inner.measure = measure
    pending.pop(0)()
    assert len(pending) == 1
    pending.pop()()
    assert value(disk.measure("s", [A])) == 2 and pending == []


def test_changed_paths_are_measured_again_and_another_root_is_not_reported(disk, pending):
    disk.measure("s", [A])
    pending.pop()()
    assert value(disk.measure("s", [A, B])) == 1 and len(pending) == 1
    pending.pop()()
    assert disk.measure("s", [Path("/elsewhere")]) is None


def test_a_failed_measurement_does_not_block_later_ones(disk, inner, pending):
    def broken(key, paths):
        raise RuntimeError("no du")

    inner.measure = broken
    disk.measure("s", [A])
    with pytest.raises(RuntimeError):
        pending.pop()()
    disk.measure("s", [A])
    assert len(pending) == 1

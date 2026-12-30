from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from mirror.core.schedule import (
    missed_slot,
    next_slot,
    parse_schedule,
    slot_instant,
    slots_between,
)

WEST = timezone(timedelta(hours=-5))


def utc(day: int, hour: int, minute: int = 0, month: int = 10) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def chicago() -> ZoneInfo:
    try:
        return ZoneInfo("America/Chicago")
    except LookupError:
        pytest.skip("no time zone database on this machine")


def test_cfg_10_parse_sorts_and_removes_duplicates():
    assert parse_schedule(["18:15", "06:15", "18:15"]) == ("06:15", "18:15")
    assert parse_schedule([]) == ()
    assert parse_schedule(["00:00", "23:59"]) == ("00:00", "23:59")


@pytest.mark.parametrize("bad", ["6:15", "24:00", "12:60", "0615", "06:15 ", "06:15\n", "", "٠٦:15"])
def test_cfg_10_bad_times_are_named(bad):
    with pytest.raises(ValueError) as caught:
        parse_schedule(["06:15", bad])
    assert f'"{bad}"' in str(caught.value)


def test_slot_instant():
    assert slot_instant(date(2026, 10, 25), "06:15", WEST) == utc(25, 11, 15)
    assert slot_instant(date(2026, 10, 25), "22:00", WEST) == utc(26, 3)


def test_dmn_4_slots_between_excludes_the_start_and_includes_the_end():
    schedule = ("06:15", "18:15")
    first, second = utc(25, 11, 15), utc(25, 23, 15)
    assert slots_between(schedule, first, second, WEST) == [(second, "18:15")]
    assert slots_between(schedule, first - timedelta(seconds=1), second, WEST) == [
        (first, "06:15"),
        (second, "18:15"),
    ]
    assert slots_between(schedule, first, first, WEST) == []
    assert slots_between(schedule, second, first, WEST) == []
    assert slots_between((), first, second, WEST) == []


def test_slots_between_over_several_days():
    slots = slots_between(("06:15",), utc(20, 0), utc(25, 0), WEST)
    assert [instant.day for instant, _ in slots] == [20, 21, 22, 23, 24]


def test_stat_4_next_slot():
    assert next_slot(("06:15", "18:15"), utc(25, 11, 15), WEST) == utc(25, 23, 15)
    assert next_slot(("06:15",), utc(25, 11, 15), WEST) == utc(26, 11, 15)
    assert next_slot((), utc(25, 11), WEST) is None


def test_slots_around_clock_changes(chicago):
    # 8 March: 02:30 does not exist and falls at 03:30 CDT. 1 November: the first 01:30 counts.
    assert slot_instant(date(2026, 3, 8), "02:30", chicago) == utc(8, 8, 30, month=3)
    assert slots_between(("01:30",), utc(1, 0, month=11), utc(2, 0, month=11), chicago) == [
        (utc(1, 6, 30, month=11), "01:30")
    ]


def test_dmn_13_missed_slot():
    schedule = ("06:15", "18:15")
    now = utc(25, 13)  # 08:00 local; the latest slot was 06:15 = 11:15 UTC
    latest = (utc(25, 11, 15), "06:15")
    assert missed_slot(schedule, utc(24, 23, 15), now, WEST) == latest
    assert missed_slot(schedule, None, now, WEST) == latest
    assert missed_slot(schedule, utc(25, 11, 15), now, WEST) is None
    assert missed_slot(schedule, utc(25, 12), now, WEST) is None
    assert missed_slot((), None, now, WEST) is None


def test_dmn_13_window_always_holds_one_daily_slot():
    slot = utc(25, 11, 15)
    just_before_the_next = slot + timedelta(hours=24, seconds=-1)
    assert missed_slot(("06:15",), None, just_before_the_next, WEST) == (slot, "06:15")
    assert missed_slot(("06:15",), None, slot, WEST) == (slot, "06:15")

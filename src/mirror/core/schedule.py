"""`HH:MM` schedules and the instants of their slots.

A slot whose local time does not exist (clocks going forward) falls the length of the gap later;
one that exists twice (clocks going back) is its first occurrence.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, timezone, tzinfo

_HHMM = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_CATCH_UP_WINDOW = timedelta(hours=24)


def parse_schedule(values: Sequence[str]) -> tuple[str, ...]:
    for value in values:
        if not _HHMM.fullmatch(value):
            raise ValueError(f'expected "HH:MM" from 00:00 to 23:59, got "{value}"')
    return tuple(sorted(set(values)))


def slot_instant(day: date, hhmm: str, zone: tzinfo) -> datetime:
    local = datetime.combine(day, time(int(hhmm[:2]), int(hhmm[3:])), tzinfo=zone)
    return local.astimezone(timezone.utc)


def slots_between(
    schedule: Sequence[str], after: datetime, until: datetime, zone: tzinfo
) -> list[tuple[datetime, str]]:
    """Slots s with after < s <= until, ascending."""
    slots = []
    # One day of margin on both sides covers slots moved over midnight by a clock change.
    day = after.astimezone(zone).date() - timedelta(days=1)
    last = until.astimezone(zone).date() + timedelta(days=1)
    while day <= last:
        for hhmm in schedule:
            instant = slot_instant(day, hhmm, zone)
            if after < instant <= until:
                slots.append((instant, hhmm))
        day += timedelta(days=1)
    return sorted(slots)


def next_slot(schedule: Sequence[str], after: datetime, zone: tzinfo) -> datetime | None:
    slots = slots_between(schedule, after, after + timedelta(days=3), zone)
    return slots[0][0] if slots else None


def missed_slot(
    schedule: Sequence[str], last_started: datetime | None, now: datetime, zone: tzinfo
) -> tuple[datetime, str] | None:
    """The slot to catch up on when the daemon starts at `now` (DMN-13), or None.

    That is the most recent slot of the last 24 hours, when it is later than the start of the
    last recorded sync. `last_started` is None when no sync was ever recorded.
    """
    slots = slots_between(schedule, now - _CATCH_UP_WINDOW, now, zone)
    if not slots:
        return None
    if last_started is not None and slots[-1][0] <= last_started:
        return None
    return slots[-1]

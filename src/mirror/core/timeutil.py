"""UTC time and the formats of times, durations and sizes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError(f"a time without a time zone: {dt!r}")
    return dt.astimezone(timezone.utc)


def utc_iso(dt: datetime) -> str:
    return _to_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_stamp(dt: datetime) -> str:
    return _to_utc(dt).strftime("%Y%m%dT%H%M%SZ")


def parse_utc(text: str | None) -> datetime | None:
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError(f"not a UTC time: {text}")
    return parsed.astimezone(timezone.utc)


def format_elapsed(seconds: float) -> str:
    minutes, secs = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_size_kib(kib: int) -> str:
    for unit, name in ((1024 * 1024, "GiB"), (1024, "MiB")):
        if kib >= unit:
            tenths = (20 * kib + unit) // (2 * unit)  # integer arithmetic: exact half up
            return f"{tenths // 10}.{tenths % 10} {name}"
    return f"{kib} KiB"

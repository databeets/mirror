from __future__ import annotations

import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from mirror.core.jsonio import read_json, read_json_or, write_json_atomic, write_text_atomic
from mirror.core.timeutil import (
    format_elapsed,
    format_size_kib,
    parse_utc,
    utc_iso,
    utc_stamp,
)

WHEN = datetime(2026, 10, 25, 13, 15, 0, tzinfo=timezone.utc)


def test_gen_8_formats():
    local = WHEN.replace(microsecond=999999).astimezone(timezone(timedelta(hours=-5)))
    assert utc_iso(local) == "2026-10-25T13:15:00Z"
    assert utc_stamp(local) == "20261025T131500Z"
    with pytest.raises(ValueError):
        utc_iso(datetime(2026, 1, 1))


def test_parse_utc():
    assert parse_utc("2026-10-25T13:15:00Z") == WHEN
    assert parse_utc("2026-10-25T13:15:00+00:00") == WHEN
    assert parse_utc(None) is None
    assert parse_utc("") is None
    for bad in ("yesterday", "2026-10-25T13:15:00", "2026-10-25T13:15:00+02:00"):
        with pytest.raises(ValueError):
            parse_utc(bad)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "0:00"), (40.9, "0:40"), (401, "6:41"), (3599, "59:59"), (3723, "1:02:03")],
)
def test_gen_12_elapsed(seconds, text):
    assert format_elapsed(seconds) == text


@pytest.mark.parametrize(
    ("kib", "text"),
    [
        (0, "0 KiB"),
        (1023, "1023 KiB"),
        (1024, "1.0 MiB"),
        (512 * 1024, "512.0 MiB"),
        (1280, "1.3 MiB"),  # 1.25 rounds half up
        (1024 * 1024, "1.0 GiB"),
        (2411725, "2.3 GiB"),
    ],
)
def test_gen_11_sizes(kib, text):
    assert format_size_kib(kib) == text


def test_gen_9_json_format_and_no_leftovers(tmp_path):
    path = tmp_path / "new" / "x.json"
    write_json_atomic(path, {"b": "é", "a": [1]})
    assert path.read_bytes().decode() == '{\n  "a": [\n    1\n  ],\n  "b": "é"\n}\n'
    write_json_atomic(path, {})
    assert read_json(path) == {}
    assert [p.name for p in path.parent.iterdir()] == ["x.json"]


def test_gen_9_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "x"
    write_text_atomic(path, "old")

    def refuse(*_):
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", refuse)
    with pytest.raises(OSError):
        write_text_atomic(path, "new")
    assert path.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["x"]


def test_read_json_errors(tmp_path):
    path = tmp_path / "x.json"
    with pytest.raises(FileNotFoundError):
        read_json(path)
    assert read_json_or(path, 5) == 5
    for content in (b"{", b"\xff"):
        path.write_bytes(content)
        with pytest.raises(ValueError, match="x.json"):
            read_json(path)
        assert read_json_or(path, None) is None


def test_gen_9_content_is_flushed_before_the_rename_and_the_folder_after(tmp_path, monkeypatch):
    events = []
    fsync, replace = os.fsync, os.replace

    def record_fsync(descriptor):
        folder = stat.S_ISDIR(os.fstat(descriptor).st_mode)
        events.append("folder" if folder else f"file of {os.fstat(descriptor).st_size}")
        fsync(descriptor)

    monkeypatch.setattr("os.fsync", record_fsync)
    monkeypatch.setattr("os.replace", lambda *args: (events.append("rename"), replace(*args)))
    write_text_atomic(tmp_path / "x", "text")
    assert events == ["file of 4", "rename", "folder"]


def test_gen_9_a_folder_that_cannot_be_flushed_is_no_error(tmp_path, monkeypatch):
    fsync = os.fsync

    def files_only(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("not supported")
        fsync(descriptor)

    monkeypatch.setattr("os.fsync", files_only)
    write_text_atomic(tmp_path / "x", "text")
    assert (tmp_path / "x").read_text() == "text"

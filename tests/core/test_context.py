from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mirror.core.context import SystemClock, real_context
from mirror.core.schedule import next_slot


def test_gen_10_output_streams(ctx):
    ctx.out("line")
    ctx.warn("careful")
    ctx.error("broken")
    assert ctx.stdout.getvalue() == "line\n"
    assert ctx.stderr.getvalue() == "warning: careful\nmirror: error: broken\n"


def test_config_dir(ctx):
    assert ctx.config_dir() == ctx.home / ".config" / "databeets"


def executable_for(monkeypatch, argv0: Path, path: Path) -> Path | None:
    monkeypatch.setattr(sys, "argv", [str(argv0)])
    monkeypatch.setenv("PATH", str(path))
    return real_context().executable


def test_la_4_executable_is_the_running_command_or_the_one_on_path(monkeypatch, tmp_path):
    script = tmp_path / "bin" / "mirror"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    empty = tmp_path / "empty"
    empty.mkdir()
    module = tmp_path / "__main__.py"
    module.write_text("")
    assert executable_for(monkeypatch, script, empty) == script.resolve()
    assert executable_for(monkeypatch, module, script.parent) == script.resolve()
    assert executable_for(monkeypatch, module, empty) is None


@pytest.fixture
def chicago(monkeypatch):
    monkeypatch.setenv("TZ", "CST6CDT,M3.2.0,M11.1.0")  # a rule, so no zone files are needed
    yield SystemClock().local_zone()
    monkeypatch.undo()
    time.tzset()


def test_system_zone_uses_the_offset_of_each_date(chicago):
    summer = datetime(2026, 7, 1, 12, tzinfo=chicago)
    winter = datetime(2026, 12, 1, 12, tzinfo=chicago)
    assert summer.utcoffset() == timedelta(hours=-5)
    assert winter.utcoffset() == timedelta(hours=-6)
    # On the evening before clocks go back, the next 06:15 is already in winter time.
    before = datetime(2026, 11, 1, 1, tzinfo=timezone.utc)
    assert next_slot(["06:15"], before, chicago) == datetime(
        2026, 11, 1, 12, 15, tzinfo=timezone.utc
    )


def test_system_zone_round_trips_through_a_repeated_hour(chicago):
    for hour in (6, 7):  # 01:30 CDT and 01:30 CST
        instant = datetime(2026, 11, 1, hour, 30, tzinfo=timezone.utc)
        local = instant.astimezone(chicago)
        assert (local.hour, local.minute) == (1, 30)
        assert local.astimezone(timezone.utc) == instant


def test_system_clock_is_utc():
    assert SystemClock().now().utcoffset() == timedelta(0)


def test_executable_named_by_a_wrapper_is_used_as_given(tmp_path):
    from mirror.core.context import _find_executable

    real = tmp_path / "cellar" / "mirror"
    real.parent.mkdir()
    real.write_text("#!/bin/sh\n")
    link = tmp_path / "bin" / "mirror"
    link.parent.mkdir()
    link.symlink_to(real)
    # The stable link is kept, not resolved to the versioned file behind it.
    assert _find_executable("/somewhere/entry.py", str(link)) == link
    # A relative or missing path is ignored.
    assert _find_executable(str(real), "mirror") == real.resolve()
    assert _find_executable(str(real), str(tmp_path / "gone")) == real.resolve()

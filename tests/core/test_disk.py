from __future__ import annotations

from mirror.core.disk import DuMeter
from mirror.core.testing import fail, ok


def test_stat_7_one_du_for_the_existing_paths(tmp_path, ctx, runner):
    a, b, missing = tmp_path / "a", tmp_path / "b c", tmp_path / "missing"
    a.mkdir()
    b.mkdir()
    runner.on(["du"], ok(f"12\t{a}\n3\t{b}\n"))
    reading = DuMeter(ctx).measure("github", [a, missing, b])
    assert reading.bytes_by_path == {str(a): 12288, str(b): 3072}
    assert reading.measured_at == ctx.clock.now()
    assert [(call.args, call.timeout) for call in runner.calls] == [
        (("du", "-sk", str(a), str(b)), 600.0)
    ]


def test_stat_7_usable_lines_count_even_when_du_fails(tmp_path, ctx, runner):
    runner.on(["du"], fail(1, "du: denied", f"garbage\nx\t{tmp_path}\n7\t{tmp_path}\n1\t/other\n"))
    assert DuMeter(ctx).measure("github", [tmp_path]).bytes_by_path == {str(tmp_path): 7168}


def test_nothing_to_measure_starts_no_process(tmp_path, ctx, runner):
    assert DuMeter(ctx).measure("github", [tmp_path / "x"]).bytes_by_path == {}
    assert runner.calls == []

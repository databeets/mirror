from __future__ import annotations

import json
from datetime import timedelta, timezone

import pytest

from mirror.core.disk import DiskReading, DuMeter
from mirror.core.jsonio import write_json_atomic
from mirror.core.testing import DEFAULT_START, FakeClock, fail
from mirror.sources.github.layout import Layout
from mirror.sources.github.source import GitHubSource
from mirror.sources.github.status import (
    get_run,
    list_repositories,
    list_runs,
    render_status,
    source_status,
)

ORGS = (
    '[orgs.acme]\ngithub = "acme"\nmode = "all-non-archived"\n'
    '[orgs.beets]\ngithub = "databeets"\nmode = "explicit"\n'
)
SCHEDULE = 'schedule = ["18:15", "06:15"]'
COUNTS = {
    "in_scope": 0,
    "cloned": 0,
    "pending": 0,
    "fresh": 0,
    "stale": 0,
    "dirty": 0,
    "diverged": 0,
    "failed": 0,
    "skipped_large": 0,
    "retired": 0,
}
FIELDS = [
    "source",
    "title",
    "configured",
    "config_path",
    "config_error",
    "root",
    "root_exists",
    "schedule",
    "next_run",
    "disk",
    "repositories",
    "orgs",
    "oldest_fetch",
    "last_run",
    "last_metadata_run",
    "metadata",
    "run",
]


class Meter:
    """Every path has 1 MiB, or nothing was measured."""

    def __init__(self, measured: bool = True) -> None:
        self.measured = measured
        self.calls = []

    def measure(self, key, paths):
        self.calls.append((key, [path.name for path in paths]))
        if not self.measured:
            return None
        return DiskReading({str(path): 1024 * 1024 for path in paths}, DEFAULT_START)


def sync_record(started: str, **fields):
    return {
        "id": "x",
        "kind": "sync",
        "started": started,
        "finished": started,
        "duration_seconds": 131.0,
        "exit_status": 1,
        "interrupted": False,
        "counts": {"fetched": 12, "failed": 1, "retired": 0},
        "github_requests": 335,
        "failures": [{"name": "acme/web", "message": "fetch: no"}],
        "retirement_skipped": {"acme": 30},
        "metadata": None,
        "options": {},
        **fields,
    }


def metadata_record(started: str, **fields):
    return {
        "id": "metadata-x",
        "kind": "metadata",
        "trigger": "sync",
        "started": started,
        "finished": started,
        "duration_seconds": 30.2,
        "exit_status": 1,
        "counts": {"refreshed": 77, "skipped_fresh": 459, "failed": 1},
        "github_requests": 309,
        "request_limit": 1500,
        "rate_limit_remaining": 4712,
        "failures": [{"name": "acme/api", "message": "not found (404)"}],
        "changes": [],
        "stopped": None,
        **fields,
    }


@pytest.fixture
def filled(world):
    """A root with something of everything."""
    world.config(ORGS, SCHEDULE)
    pushed = {"github_pushed_at": "2026-10-20T00:00:00Z"}
    world.have("acme/api", last_fetch="2026-10-01T00:00:00Z", last_status="failed", **pushed)
    world.have("acme/web", last_status="up_to_date", **pushed)
    world.have("acme/nopush", last_status="dirty")
    world.have("acme/big", folder=False, cloned_at=None, last_status="skipped_large")
    world.have("acme/new", folder=False, cloned_at=None, last_status="", last_fetch=None)
    world.have("acme/old", folder=False, last_status="retired", last_fetch="2026-01-01T00:00:00Z")
    world.have("gone/x", last_status="diverged")
    state = world.root / ".github"
    write_json_atomic(state / "runs" / "20261024T131500Z.json", sync_record("older"))
    write_json_atomic(
        state / "runs" / "20261025T060000Z.json", sync_record("2026-10-25T06:00:00Z")
    )
    write_json_atomic(
        state / "runs" / "metadata-20261025T060100Z.json", metadata_record("2026-10-25T06:01:00Z")
    )
    index = {
        "acme/web": {"taken": "2026-10-18T00:00:00Z", "protected": False, "has_codeowners": True},
        "acme/api": {"taken": "2026-10-19T00:00:00Z", "protected": None, "has_codeowners": False},
        "gone/x": {"taken": "2026-10-17T00:00:00Z", "protected": False, "has_codeowners": None},
    }
    write_json_atomic(state / "metadata" / "index.json", {"repositories": index})
    return world


def test_stat_3_object(filled):
    ctx = filled.ctx
    ctx.clock = FakeClock(ctx.clock.now(), timezone(timedelta(hours=-7)))
    meter = Meter()
    status = source_status(ctx, None, disk=meter)
    assert list(status) == FIELDS
    assert status["source"] == "github"
    assert (status["configured"], status["config_error"]) == (True, None)
    assert status["config_path"] == str(ctx.cwd / "mirror-github.toml")
    assert (status["root"], status["root_exists"]) == (str(filled.root), True)
    assert status["schedule"] == ["06:15", "18:15"]
    assert status["next_run"] == "2026-10-26T01:15:00Z"  # 18:15 local; 06:15 is right now

    mib = 1024 * 1024
    assert meter.calls == [("github", ["acme", "beets", "gone", "_retired", ".github"])]
    assert status["disk"] == {
        "bytes": 5 * mib,
        "measured_at": "2026-10-25T13:15:00Z",
        "orgs": {"acme": mib, "beets": mib, "gone": mib},
        "retired_bytes": mib,
        "state_bytes": mib,
    }
    acme = {
        **COUNTS,
        "in_scope": 5,
        "cloned": 3,
        "pending": 1,
        "fresh": 2,
        "stale": 1,
        "dirty": 1,
        "failed": 1,
        "skipped_large": 1,
        "retired": 1,
    }
    gone = {**COUNTS, "in_scope": 1, "cloned": 1, "fresh": 1, "diverged": 1}
    assert status["orgs"] == {
        "acme": {"github": "acme", **acme, "disk_bytes": mib},
        "beets": {"github": "databeets", **COUNTS, "disk_bytes": mib},
        "gone": {"github": None, **gone, "disk_bytes": mib},
    }
    assert status["repositories"] == {name: acme[name] + gone[name] for name in COUNTS}
    assert status["oldest_fetch"] == {"name": "acme/api", "last_fetch": "2026-10-01T00:00:00Z"}
    assert status["metadata"] == {
        "snapshots": 3,
        "missing": 3,
        "oldest": {"name": "gone/x", "taken": "2026-10-17T00:00:00Z"},
        "unprotected": 2,
        "without_codeowners": 1,
    }
    assert status["run"] == {"in_progress": False}


def test_stat_4_last_runs_hold_only_the_listed_fields(filled):
    status = source_status(filled.ctx, None, disk=Meter())
    run = sync_record("2026-10-25T06:00:00Z")
    for name in ("kind", "metadata", "options"):
        del run[name]
    assert status["last_run"] == run
    metadata = metadata_record("2026-10-25T06:01:00Z")
    for name in ("kind", "rate_limit_remaining", "changes"):
        del metadata[name]
    assert status["last_metadata_run"] == metadata


def null_status(configured: bool, path, error) -> dict:
    return {
        **dict.fromkeys(FIELDS),
        "source": "github",
        "title": "GitHub repositories",
        "configured": configured,
        "config_path": path,
        "config_error": error,
        "run": {"in_progress": False},
    }


def test_stat_4_not_configured(world):
    assert source_status(world.ctx, None, disk=Meter()) == null_status(False, None, None)
    missing = world.ctx.cwd / "missing.toml"
    assert source_status(world.ctx, missing, disk=Meter()) == null_status(False, None, None)


def test_stat_4_config_error(world):
    path = world.ctx.cwd / "mirror-github.toml"
    path.write_text("[mirror]\n")
    status = source_status(world.ctx, None, disk=Meter())
    assert status["config_error"].startswith("mirror-github.toml: ")
    assert status == null_status(True, str(path), status["config_error"])


def test_man_3_unreadable_manifest_is_a_config_error(world):
    path = world.config().path
    world.manifest_path.parent.mkdir(parents=True)
    world.manifest_path.write_text("[]")
    status = source_status(world.ctx, None, disk=Meter())
    assert status["config_error"] == (
        f"unreadable manifest: {world.manifest_path}: not a JSON object"
    )
    assert status["config_path"] == str(path)


def test_stat_4_root_that_does_not_exist(world):
    world.config(ORGS, "schedule = []")
    meter = Meter()
    status = source_status(world.ctx, None, disk=meter)
    assert (status["root_exists"], status["disk"], status["next_run"]) == (False, None, None)
    assert status["repositories"] == COUNTS
    assert status["orgs"]["acme"] == {"github": "acme", **COUNTS, "disk_bytes": None}
    assert status["last_run"] is status["last_metadata_run"] is status["oldest_fetch"] is None
    assert meter.calls == []
    assert not world.root.exists()  # CFG-18


def test_stat_4_disk_not_measured_yet(filled):
    status = source_status(filled.ctx, None, disk=Meter(measured=False))
    assert status["disk"] is None
    assert status["orgs"]["acme"]["disk_bytes"] is None


def test_stat_4_run_in_progress(filled):
    progress = {
        "schema_version": 1,
        "kind": "sync",
        "pid": filled.ctx.pid,
        "started": "2026-10-25T13:08:19Z",
        "updated": "2026-10-25T13:14:59Z",
        "phase": "git",
        "done": 212,
        "total": 535,
        "failed": 1,
        "current": "acme/api",
        "github_requests": 26,
    }
    write_json_atomic(filled.root / ".github" / "progress.json", progress)
    status = source_status(filled.ctx, None, disk=Meter())
    expected = {k: v for k, v in progress.items() if k not in ("schema_version", "updated")}
    assert status["run"] == {"in_progress": True, **expected, "elapsed_seconds": 401.0}
    assert render_status(status)[-1] == (
        "run in progress: sync, phase git, 212/535, failed 1, current acme/api, elapsed 6:41"
    )


def test_stat_7_du_output_is_used(filled):
    root = filled.root
    filled.runner.on(["du", "-sk"], fail(1, "du: denied", f"8\t{root}/acme\n2\t{root}/.github\n"))
    status = source_status(filled.ctx, None, disk=DuMeter(filled.ctx))
    (call,) = filled.runner.calls_matching(["du"])
    assert call.args == ("du", "-sk", f"{root}/acme", f"{root}/gone", f"{root}/.github")
    assert status["disk"]["bytes"] == 10 * 1024
    assert status["disk"]["orgs"] == {"acme": 8192, "beets": 0, "gone": 0}


def test_stat_8_one_org(filled):
    meter = Meter()
    status = source_status(filled.ctx, None, disk=meter, org="acme")
    assert list(status["orgs"]) == ["acme"]
    assert status["repositories"]["in_scope"] == 5
    assert meter.calls == [("github", ["acme"])]
    assert status["disk"]["bytes"] == status["disk"]["orgs"]["acme"] == 1024 * 1024
    assert (status["disk"]["retired_bytes"], status["disk"]["state_bytes"]) == (0, 0)
    assert status["metadata"]["snapshots"] == 2
    assert status["metadata"]["oldest"]["name"] == "acme/web"
    assert status["last_run"]["started"] == "2026-10-25T06:00:00Z"


def test_stat_9_text(filled):
    lines = render_status(source_status(filled.ctx, None, disk=Meter()))
    assert lines[0] == f"github mirror at {filled.root} (5.0 MiB)"
    assert lines[1].split() == ["org", *COUNTS, "disk"]
    assert lines[2].split() == "acme 5 3 1 2 1 1 0 1 1 1 1.0 MiB".split()
    assert lines[5].split() == "total 6 4 1 3 1 1 1 1 1 1 5.0 MiB".split()
    assert len({len(line) for line in lines[1:6]}) == 1
    assert lines[6:] == [
        "last run: 2026-10-25T06:00:00Z, 131.0 s, exit 1: fetched 12, failed 1",
        "  failed acme/web: fetch: no",
        "  retirement skipped: acme 30",
        "oldest fetch: acme/api 2026-10-01T00:00:00Z",
        "metadata: 3 snapshots, 3 missing, oldest gone/x 2026-10-17T00:00:00Z, "
        "2 unprotected default branches, 1 without CODEOWNERS",
        "last metadata run: 2026-10-25T06:01:00Z (sync), 30.2 s, 309 of 1500 requests: "
        "refreshed 77, skipped_fresh 459, failed 1",
        "  failed metadata acme/api: not found (404)",
        "schedule: 06:15, 18:15 (next 2026-10-25T18:15:00Z)",
    ]


def test_trb_8_stopped_metadata_run(filled):
    record = metadata_record("later", stopped="rate limit: slow down", request_limit=None)
    write_json_atomic(
        filled.root / ".github" / "runs" / "metadata-20261025T070000Z.json", record
    )
    lines = render_status(source_status(filled.ctx, None, disk=Meter()))
    (line,) = [line for line in lines if line.startswith("last metadata run")]
    assert "309 requests: " in line and line.endswith("; stopped: rate limit: slow down")


def test_stat_9_lines_without_data_are_left_out(world):
    world.config(ORGS)
    lines = render_status(source_status(world.ctx, None, disk=Meter()))
    starts = [line.split(":")[0].split()[0] for line in lines]
    assert starts == ["github", "org", "acme", "beets", "total", "metadata", "schedule"]


# run records and repositories


@pytest.fixture
def runs(tmp_path):
    layout = Layout(tmp_path / "root")
    for run_id in (
        "20261025T060000Z",
        "20261025T060000Z-2",
        "20261025T060000Z-10",
        "metadata-20261025T060100Z",
        "20261026T060000Z",
    ):
        write_json_atomic(layout.runs_dir / f"{run_id}.json", {"id": run_id})
    (layout.runs_dir / "20261027T060000Z.json").write_text("{")
    (layout.runs_dir / "notes.json").write_text("{}")
    return layout


def ids(records) -> list[str]:
    return [record["id"] for record in records]


def test_api_14_list_runs(runs, tmp_path):
    assert ids(list_runs(runs, limit=20)) == [
        "20261026T060000Z",
        "metadata-20261025T060100Z",
        "20261025T060000Z-10",
        "20261025T060000Z-2",
        "20261025T060000Z",
    ]
    assert ids(list_runs(runs, limit=1)) == ["20261026T060000Z"]
    assert ids(list_runs(runs, limit=5, kind="metadata")) == ["metadata-20261025T060100Z"]
    assert len(list_runs(runs, limit=20, kind="sync")) == 4
    assert list_runs(Layout(tmp_path / "none"), limit=5) == []
    with pytest.raises(ValueError):
        list_runs(runs, limit=5, kind="other")


def test_api_15_get_run(runs):
    assert get_run(runs, "20261025T060000Z-2") == {"id": "20261025T060000Z-2"}
    for run_id in ("20261025T060001Z", "../manifest", "notes", "20261025T060000Z\n", ""):
        assert get_run(runs, run_id) is None


def test_api_16_repositories(filled):
    manifest = filled.manifest()

    def keys(**filters):
        return [item["key"] for item in list_repositories(manifest, **filters)]

    assert len(keys()) == 7
    assert keys(org="gone") == ["gone/x"]
    assert keys(org="beets") == []
    assert keys(status="pending") == ["acme/new"]
    assert keys(status="retired,dirty") == ["acme/nopush", "acme/old"]
    first = list_repositories(manifest)[0]
    assert first == {"key": "acme/api", **filled.entry("acme/api").to_dict()}
    for bad in ("", "other", "dirty,"):
        with pytest.raises(ValueError):
            keys(status=bad)


# the source object


def test_source_interface(filled):
    source, ctx = GitHubSource(), filled.ctx
    path = ctx.cwd / "mirror-github.toml"
    assert source.find_config(ctx) == path
    assert source.schedule(ctx, path) == ("06:15", "18:15")
    assert source.sync_args(path) == ["github", "sync", "--config", str(path)]
    assert source.launch_env(ctx, path) == {}
    assert list(source.status(ctx, path, disk=Meter(), only="acme")["orgs"]) == ["acme"]
    assert len(source.list_runs(ctx, path, limit=9, kind="sync")) == 2
    assert source.get_run(ctx, path, "20261025T060000Z")["exit_status"] == 1
    items = source.list_items(ctx, path, "repositories", {"org": "acme", "status": "dirty"})
    assert [item["key"] for item in items] == ["acme/nopush"]
    with pytest.raises(ValueError):
        source.list_items(ctx, path, "pages", {})
    json.dumps(source.status(ctx, path, disk=Meter()))


def test_la_5_launch_env_pins_a_root_from_the_environment(world):
    path = world.config().path
    path.write_text(path.read_text().replace(str(world.root), "$MIRROR_ROOT"))
    world.ctx.environ = {"MIRROR_ROOT": "/data/mirror", "OTHER": "x"}
    assert GitHubSource().launch_env(world.ctx, path) == {"MIRROR_ROOT": "/data/mirror"}

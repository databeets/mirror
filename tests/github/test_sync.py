from __future__ import annotations

import fcntl
import json
import os
import signal
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from mirror.core.errors import LockBusy, ManifestError, MirrorError, ToolError, UsageError
from mirror.core.testing import fail, ok
from mirror.sources.github import sync as sync_module
from mirror.sources.github.sync import (
    SyncOptions,
    detect_clone_mode,
    parse_remote,
    retire_repo,
    run_sync,
    sync_summary_line,
)
from mirror.sources.github.types import MetadataOptions, MetadataResult

ACME = '[orgs.acme]\ngithub = "acme"\nmode = "all-non-archived"\n'
GIB = 1024 * 1024
REFSPEC = "+refs/heads/*:refs/remotes/origin/*"
STATUS = "status --porcelain=v1 -z --ignored=matching --untracked-files=all"
NOW = "2026-10-25T13:15:00Z"
PUSHED_LATER = "2026-10-25T00:00:00Z"


class FakeMetadata:
    """A MetadataStep that records its arguments."""

    def __init__(self, **result) -> None:
        self.calls: list[MetadataOptions] = []
        self.result = result
        self.during = lambda ctx, cancel: None

    def __call__(self, ctx, config, manifest, github, options, *, progress, cancel):
        self.calls.append(options)
        before = github.requests
        github.get("orgs/acme/repos?type=all&per_page=100&page=1")
        self.during(ctx, cancel)
        counts = {"refreshed": 2, "skipped_fresh": 1, "skipped_budget": 0, "failed": 0}
        values = {
            "counts": {**counts, "not_cloned": 1},
            "github_requests": github.requests - before,
            "request_limit": 1500,
            "failures": [],
            "stopped": None,
            "record_path": None,
            "exit_status": 0,
            **self.result,
        }
        return MetadataResult(**values)


@pytest.fixture
def sync(world):
    def _sync(*, orgs: str = ACME, mirror: str = "", step=None, **options) -> int:
        return run_sync(
            world.ctx, world.config(orgs, mirror), SyncOptions(**options), metadata_step=step
        )

    return _sync


def settled(world, count: int = 20) -> None:
    """Enough up-to-date clones for one retirement to pass the guard."""
    for number in range(count):
        world.repo(f"acme/z{number}")
        world.have(f"acme/z{number}")


def counts(record) -> dict[str, int]:
    return {name: value for name, value in record["counts"].items() if value}


# clone


@pytest.mark.parametrize(
    ("mirror", "command"),
    [
        ("", ["--filter=blob:none", "git@github.com:acme/api.git"]),
        ('clone = "shallow"', ["--depth", "1", "--no-single-branch", "git@github.com:acme/api.git"]),
        ('clone = "full"\ntransport = "https"', ["https://github.com/acme/api.git"]),
    ],
)
def test_sync_12_clone_commands(world, sync, mirror, command):
    world.repo("acme/api")
    assert sync(mirror=mirror) == 0
    (call,) = world.runner.calls_matching(["git", "clone"])
    tmp = world.root / ".github" / "tmp" / "acme" / "api"
    assert list(call.args[2:]) == [*command, str(tmp)]
    assert call.timeout == 3600
    assert call.env["GIT_TERMINAL_PROMPT"] == "0"
    assert call.env["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"


@pytest.mark.parametrize(
    "found", [fail(1), ok("+refs/heads/main:refs/remotes/origin/main\n")]
)
def test_sync_19_refspec_is_repaired_after_a_clone_and_before_a_fetch(world, sync, found):
    world.repo("acme/new")
    fetchable(world)
    repair = f"config --replace-all remote.origin.fetch {REFSPEC}"
    for key in ("acme/api", ".github/tmp/acme/new"):
        world.git[key, "config --get-all remote.origin.fetch"] = found
    assert sync() == 0
    assert world.git_commands(".github/tmp/acme/new")[-1] == repair
    commands = world.git_commands("acme/api")
    assert commands[commands.index(repair) + 1] == "fetch --prune origin"


def test_sync_19_clone_whose_refspec_cannot_be_set_fails(world, sync):
    world.repo("acme/api")
    world.git[".github/tmp/acme/api", "config"] = fail(4, "error: no config\n")
    assert sync() == 1
    assert world.entry("acme/api").last_error == "error: no config"
    assert not (world.root / ".github" / "tmp" / "acme" / "api").exists()
    assert not (world.root / "acme" / "api").exists()


def test_gh_8_invalid_names_are_reported_and_touch_nothing(world, sync):
    world.repo("acme/api")
    world.repo("acme/evil", name="../../../acme")
    mine = world.root / "acme" / "mine"
    mine.mkdir(parents=True)
    note = 'repository skipped: invalid name in GitHub\'s answer: "../../../acme"'
    assert sync(dry_run=True) == 1
    assert sync() == 1
    assert mine.is_dir()
    assert (world.root / "acme" / "api" / ".git").is_dir()
    assert f"failed org acme: {note}" in world.out
    (record,) = world.records()
    assert record["failures"] == [{"name": "acme", "message": note}]
    assert counts(record) == {"cloned": 1}


def test_sync_13_nothing_outside_the_temporary_folder_is_removed(world):
    layout = world.config().layout
    outside = world.root / "acme" / "api"
    outside.mkdir(parents=True)
    (layout.tmp_dir / "link").parent.mkdir(parents=True)
    (layout.tmp_dir / "link").symlink_to(world.root / "acme")
    for path in (
        outside,
        layout.tmp_dir,
        layout.tmp_dir / "..",
        layout.tmp_dir / "x" / ".." / ".." / ".." / "acme",
        layout.tmp_dir / "link" / "api",
    ):
        with pytest.raises(OSError, match="refusing to remove"):
            sync_module._remove_tmp(layout, path)
    assert outside.is_dir()
    sync_module._remove_tmp(layout, layout.tmp_dir / "link")  # the link, not its target
    assert outside.is_dir() and not (layout.tmp_dir / "link").exists()


def test_sync_13_linked_temporary_folder_fails_the_clone(world, sync):
    world.repo("acme/api")
    victim = world.root.parent / "elsewhere" / "api"
    victim.mkdir(parents=True)
    (world.root / ".github" / "tmp").mkdir(parents=True)
    (world.root / ".github" / "tmp" / "acme").symlink_to(victim.parent)
    assert sync() == 1
    assert victim.is_dir()
    assert world.entry("acme/api").last_error.startswith("refusing to remove ")


def test_man_8_sync_warns_and_drops_the_bad_entry(world, sync):
    world.repo("acme/api")
    world.have("acme/api")
    text = world.manifest_path.read_text().replace('"acme/api": {', '"acme/..": {')
    world.manifest_path.write_text(text)
    assert sync(quiet=True) == 0
    assert "warning: manifest entry skipped" in world.err
    assert [entry.key for entry in world.manifest().entries()] == ["acme/api"]


def test_sec_6_clone_error_shows_no_credentials(world, sync):
    world.repo("acme/api")
    url = "https://user:" + "t" * 300 + "@github.com/acme/api.git"
    world.clone_result["api"] = fail(128, f"fatal: unable to access '{url}'\n")
    assert sync() == 1
    shown = "fatal: unable to access 'https://<redacted>@github.com/acme/api.git'"
    assert world.entry("acme/api").last_error == shown


def test_sync_13_and_14_successful_clone(world, sync):
    world.repo("acme/api", default_branch="trunk", fork=True)
    leftover = world.root / ".github" / "tmp" / "acme" / "api" / "half"
    leftover.mkdir(parents=True)
    world.clone_result["api"] = lambda call: (world.ctx.clock.advance(60), ok())[1]
    assert sync() == 0
    assert (world.root / "acme" / "api" / ".git").is_dir()
    assert not leftover.parent.exists()
    entry = world.entry("acme/api")
    assert entry.to_dict() == {
        "alias": "acme",
        "org": "acme",
        "name": "api",
        "ssh_url": "git@github.com:acme/api.git",
        "clone_url": "https://github.com/acme/api.git",
        "default_branch": "trunk",
        "github_pushed_at": "2026-10-20T00:00:00Z",
        "github_size_kb": 100,
        "archived": False,
        "fork": True,
        "clone_mode": "blobless",
        "path": "acme/api",
        "cloned_at": NOW,
        "last_fetch": NOW,
        "last_status": "cloned",
        "last_error": "",
        "retired_at": None,
    }
    assert "clone acme/api" in world.out
    assert (world.root / "README.md").exists()


def test_man_7_failed_clone_is_tried_again(world, sync):
    world.repo("acme/api")
    world.clone_result["api"] = fail(128, "Cloning into 'x'...\nfatal: no access\n\n")
    assert sync() == 1
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_error) == ("failed", "fatal: no access")
    assert (entry.cloned_at, entry.path) == (None, "acme/api")
    assert not (world.root / ".github" / "tmp" / "acme" / "api").exists()
    assert not (world.root / "acme" / "api").exists()
    assert "failed clone acme/api: fatal: no access" in world.out
    assert world.records()[0]["failures"] == [
        {"name": "acme/api", "message": "clone: fatal: no access"}
    ]
    world.clone_result.clear()
    assert sync() == 0
    assert world.entry("acme/api").last_status == "cloned"


def test_man_7_entry_exists_before_the_clone_starts(world, sync):
    world.repo("acme/api")
    seen = []
    world.clone_result["api"] = lambda call: (seen.append(world.entry("acme/api")), ok())[1]
    sync()
    assert (seen[0].last_status, seen[0].cloned_at) == ("", None)


@pytest.mark.parametrize(
    ("stderr", "message"),
    [
        ("", "git exited 9"),
        ("e" * 400, "e" * 300),
        (
            "fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\n"
            "and the repository exists.\n",
            "fatal: Could not read from remote repository.",
        ),
        ("warning: x\nerror: first\nfatal: second\nhint: y\n", "fatal: second"),
    ],
)
def test_sync_23_error_text(world, sync, stderr, message):
    world.repo("acme/api")
    world.clone_result["api"] = fail(9, stderr)
    sync()
    assert world.entry("acme/api").last_error == message


# adopt


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:Acme/Api",
        "git@github.com:acme/api.git",
        "ssh://git@github.com/acme/api.git/",
        "https://github.com/acme/API/",
        "https://github.com/acme/api.git\n",
    ],
)
def test_sync_15_remote_forms(url):
    assert parse_remote(url) == ("acme", "api")


@pytest.mark.parametrize(
    "url", ["", "https://gitlab.com/acme/api", "https://github.com/acme", "/srv/acme/api"]
)
def test_sync_15_other_remotes(url):
    assert parse_remote(url) is None


@pytest.mark.parametrize(
    ("shallow", "partial", "mode"),
    [("true", "blob:none", "shallow"), ("false", "blob:none", "blobless"), ("false", "", "full")],
)
def test_sync_16_clone_mode(world, shallow, partial, mode):
    world.have("acme/api")
    world.git["acme/api", "rev-parse --is-shallow"] = ok(f"{shallow}\n")
    world.git["acme/api", "config"] = ok(f"{partial}\n") if partial else fail(1)
    assert detect_clone_mode(world.ctx, world.root / "acme" / "api") == mode


def test_sync_16_adoption(world, sync):
    world.repo("acme/api")
    (world.root / "acme" / "api" / ".git").mkdir(parents=True)
    assert sync() == 0
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.clone_mode) == ("cloned", "full")
    assert entry.cloned_at == entry.last_fetch == NOW
    assert "adopt acme/api" in world.out
    assert counts(world.records()[0]) == {"cloned": 1}
    assert not world.runner.calls_matching(["git", "clone"])


def test_sync_16_dirty_adoption_counts_as_dirty(world, sync):
    world.repo("acme/api")
    (world.root / "acme" / "api" / ".git").mkdir(parents=True)
    world.git["acme/api", "status"] = ok("?? x\n")
    assert sync() == 0
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.cloned_at, entry.last_fetch) == ("dirty", NOW, None)
    assert counts(world.records()[0]) == {"dirty": 1}


@pytest.mark.parametrize("what", ["file", "folder", "other clone", "no origin"])
def test_sync_17_something_else_in_the_way(world, sync, what):
    world.repo("acme/api")
    path = world.root / "acme" / "api"
    path.parent.mkdir(parents=True)
    if what == "file":
        path.write_text("mine")
    else:
        path.mkdir()
        (path / "mine").write_text("mine")
    if what in ("other clone", "no origin"):
        (path / ".git").mkdir()
        answer = ok("git@github.com:acme/web.git\n") if what == "other clone" else fail(2)
        world.git["acme/api", "remote"] = answer
    assert sync() == 1
    message = "path exists and is not a clone of acme/api"
    assert world.entry("acme/api").last_error == message
    assert f"failed clone acme/api: {message}" in world.out
    assert (path if what == "file" else path / "mine").read_text() == "mine"


# fetch


def fetchable(world, **repo) -> None:
    world.repo("acme/api", pushed_at=PUSHED_LATER, **repo)
    world.have("acme/api")


def test_sync_20_and_21_fetch(world, sync):
    fetchable(world)
    assert sync() == 0
    upstream = "refs/remotes/origin/main"
    assert world.git_commands("acme/api") == [
        STATUS,
        "config --get-all remote.origin.fetch",
        "fetch --prune origin",
        f"rev-parse --verify --quiet {upstream}",
        "symbolic-ref --short -q HEAD",
        "rev-parse --verify --quiet HEAD",
        f"merge-base --is-ancestor HEAD {upstream}",
        f"merge --ff-only {upstream}",
    ]
    timeouts = {c.args[3]: c.timeout for c in world.runner.calls_matching(["git", "-C"])}
    assert (timeouts["fetch"], timeouts["merge"], timeouts["status"]) == (3600, 3600, 120)
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_fetch) == ("fetched", NOW)
    assert "fetch acme/api" in world.out


def test_sync_20_new_default_branch_is_checked_out(world, sync):
    fetchable(world, default_branch="trunk")
    assert sync() == 0
    assert "checkout trunk --" in world.git_commands("acme/api")
    (call,) = [c for c in world.runner.calls if "checkout" in c.args]
    assert call.timeout == 3600
    assert world.entry("acme/api").default_branch == "trunk"


def test_sync_20_new_default_branch_without_a_local_one_is_created(world, sync):
    fetchable(world, default_branch="docs")
    world.git["acme/api", "rev-parse --verify --quiet refs/heads/docs"] = fail(1)
    assert sync() == 0
    commands = world.git_commands("acme/api")
    assert "checkout -b docs --track origin/docs --" in commands


def test_man_6_failed_fetch_keeps_the_old_default_branch(world, sync):
    fetchable(world, default_branch="trunk", size=77)
    world.git["acme/api", "checkout"] = fail(1, "error: no trunk\n")
    assert sync() == 1
    entry = world.entry("acme/api")
    assert (entry.default_branch, entry.github_size_kb) == ("main", 77)
    assert (entry.last_status, entry.last_error) == ("failed", "error: no trunk")
    assert world.records()[0]["failures"] == [
        {"name": "acme/api", "message": "fetch: error: no trunk"}
    ]


def test_man_6_unselected_fetch_keeps_the_old_default_branch(world, sync):
    """Otherwise the change of branch would never be fetched."""
    world.repo("acme/a")
    world.repo("acme/b", default_branch="trunk")
    world.have("acme/b")
    assert sync(limit=1) == 0
    assert world.entry("acme/b").default_branch == "main"
    assert sync() == 0
    assert world.entry("acme/b").default_branch == "trunk"


def test_sync_20_empty_repository_is_fetched(world, sync):
    fetchable(world)
    world.git["acme/api", "rev-parse --verify --quiet refs/"] = fail(1)
    world.git["acme/api", "for-each-ref"] = ok()
    assert sync() == 0
    assert world.git_commands("acme/api")[-1].startswith("for-each-ref")
    assert world.entry("acme/api").last_status == "fetched"


def test_sync_20_missing_default_branch_of_a_repository_with_branches_fails(world, sync):
    fetchable(world, default_branch="trunk")
    world.git["acme/api", "rev-parse --verify --quiet refs/"] = fail(1)
    assert sync() == 1
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.default_branch) == ("failed", "main")
    assert entry.last_error == (
        "origin has no branch trunk, which GitHub names as the default branch"
    )


def test_sync_20_unborn_head_goes_straight_to_the_merge(world, sync):
    fetchable(world)
    world.git["acme/api", "rev-parse --verify --quiet HEAD"] = fail(1)
    assert sync() == 0
    commands = [command.split()[0] for command in world.git_commands("acme/api")]
    assert "merge-base" not in commands and commands[-1] == "merge"


# .DS_Store files are noise, not changes (SYNC-20 step 1)


@pytest.mark.parametrize(
    "status",
    [
        "?? .DS_Store\0",  # at the clone root, untracked
        "!! .DS_Store\0",  # at the clone root, ignored
        "?? docs/img/.DS_Store\0",  # nested, untracked
        "!! docs/img/.DS_Store\0",  # nested, ignored
        "?? .DS_Store\0!! src/.DS_Store\0?? a b/.DS_Store\0",  # several at once
    ],
)
def test_sync_20_ds_store_alone_does_not_block_the_fetch(world, sync, status):
    fetchable(world)
    world.git["acme/api", "status"] = ok(status)
    assert sync() == 0
    commands = world.git_commands("acme/api")
    assert "fetch --prune origin" in commands and commands[-1].startswith("merge --ff-only")
    # Nothing removes or cleans the files: only reads, the fetch and the fast-forward ran.
    assert not [c for c in commands if c.split()[0] in ("clean", "rm", "reset", "stash", "restore")]
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_error) == ("fetched", "")
    assert entry.last_fetch >= entry.github_pushed_at  # what `status` counts as fresh
    assert "dirty" not in world.out


@pytest.mark.parametrize(
    ("status", "count"),
    [
        ("!! .env\0", 1),  # another ignored file
        ("?? notes.txt\0", 1),  # an untracked file
        (" M README.md\0", 1),  # a tracked modification
        (" D README.md\0", 1),  # a tracked deletion
        (" M .DS_Store\0", 1),  # a tracked .DS_Store that changed is a change like any other
        ("?? .DS_Store\0!! .env\0", 1),  # noise does not hide a real one, and is not counted
        ("?? docs/.DS_Store\0?? notes.txt\0 M a\0", 2),
        ("?? x.DS_Store\0", 1),  # the name only ends with it
        ("?? .DS_Store.bak\0", 1),  # the name only starts with it
        ("?? .DS_Store/inner\0", 1),  # a folder of that name
        ("!! .DS_Store/\0", 1),  # an ignored folder of that name
        ("?? .ds_store\0", 1),  # another spelling is another file
        ("R  new/.DS_Store\0old/.DS_Store\0", 1),  # staged: tracked, so a change
    ],
)
def test_sync_20_everything_else_still_makes_the_clone_dirty(world, sync, status, count):
    fetchable(world)
    world.git["acme/api", "status"] = ok(status)
    assert sync() == 0
    assert world.git_commands("acme/api") == [STATUS]
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_error) == (
        "dirty",
        f"{count} changed, untracked or ignored paths",
    )


def test_sync_20_ds_store_is_not_written_over_by_a_file_upstream_added(world, sync):
    fetchable(world)
    world.git["acme/api", "status"] = ok("!! docs/.DS_Store\0?? .DS_Store\0")
    world.git["acme/api", "ls-tree"] = ok("docs/.DS_Store\0")
    assert sync() == 0
    commands = world.git_commands("acme/api")
    assert "ls-tree -r -z --name-only refs/remotes/origin/main -- docs/.DS_Store .DS_Store" in commands
    assert not [c for c in commands if c.split()[0] in ("merge", "checkout")]
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_error) == (
        "dirty",
        "origin/main has a file where a local docs/.DS_Store lies",
    )


def test_sync_20_status_entries_are_split_on_nul_and_renames_take_two_fields():
    from mirror.sources.github.sync import is_noise, parse_status

    text = "?? a b/.DS_Store\0R  new name\0old/.DS_Store\0 M line\nbreak\0!! .DS_Store\0"
    assert parse_status(text) == [
        ("??", "a b/.DS_Store"),
        ("R ", "new name"),
        (" M", "line\nbreak"),
        ("!!", ".DS_Store"),
    ]
    assert parse_status("") == []
    assert [is_noise(code, path) for code, path in parse_status(text)] == [True, False, False, True]


def test_sync_22_dirty_clone_is_left_untouched(world, sync):
    fetchable(world)
    world.git["acme/api", "status"] = ok(" M a\0?? b\0!! .env\0")
    assert sync() == 0
    assert world.git_commands("acme/api") == [STATUS]
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_error) == (
        "dirty",
        "3 changed, untracked or ignored paths",
    )
    assert entry.last_fetch == "2026-10-24T00:00:00Z"
    assert "dirty acme/api: 3 changed, untracked or ignored paths; left untouched" in world.out
    world.git.clear()
    assert sync() == 0
    assert (world.entry("acme/api").last_status, world.entry("acme/api").last_error) == (
        "fetched",
        "",
    )


def test_sync_22_diverged_clone_is_not_merged(world, sync):
    fetchable(world)
    world.git["acme/api", "merge-base"] = fail(1)
    assert sync() == 0
    assert "merge" not in [command.split()[0] for command in world.git_commands("acme/api")]
    line = "diverged acme/api: main cannot fast-forward to origin/main; left untouched"
    assert line in world.out
    assert counts(world.records()[0]) == {"diverged": 1}


@pytest.mark.parametrize(
    "command", ["status", "fetch", "merge-base", "merge --ff-only", "rev-parse --verify --quiet r"]
)
def test_sync_20_failing_step_fails_the_fetch(world, sync, command):
    fetchable(world)
    world.git["acme/api", command] = fail(124, "timed out after 120 s")
    assert sync() == 1
    assert world.entry("acme/api").last_error == "timed out after 120 s"


def test_gen_7_folder_without_git_is_never_handed_to_git(world, sync):
    """git would find a repository in the parent folders of the root instead."""
    fetchable(world)
    (world.root / "acme" / "api" / ".git").rmdir()
    assert sync() == 1
    assert world.git_commands() == []
    assert world.entry("acme/api").last_error == "the folder is not a git clone"


def test_sync_24_up_to_date_runs_no_git(world, sync):
    world.repo("acme/api", size=5)
    world.have("acme/api", last_error="old")
    assert sync() == 0
    assert world.git_commands() == []
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.last_error, entry.github_size_kb) == ("up_to_date", "", 5)
    assert world.out[0].startswith("sync done in 0.0 s: up_to_date 1; GitHub requests 1; run rec")


# large and retired


def test_sync_26_large_repository_is_skipped(world, sync):
    world.repo("acme/big", size=2 * GIB)
    assert sync() == 0
    entry = world.entry("acme/big")
    assert (entry.last_status, entry.cloned_at) == ("skipped_large", None)
    assert "skip-large acme/big 2.0 GiB" in world.out
    assert counts(world.records()[0]) == {"skipped_large": 1}


def test_sync_26_retired_entry_of_a_large_repository_is_kept(world, sync):
    world.repo("acme/big", size=2 * GIB)
    before = world.have("acme/big", folder=False, last_status="retired")
    assert sync() == 0
    assert world.entry("acme/big") == before
    assert counts(world.records()[0]) == {"skipped_large": 1}


def test_sync_27_grown_repository_is_retired(world, sync):
    settled(world)
    world.repo("acme/big", size=2 * GIB)
    world.have("acme/big")
    assert sync() == 0
    assert "retire acme/big (over size cap)" in world.out
    entry = world.entry("acme/big")
    assert (entry.last_status, entry.github_size_kb) == ("retired", 2 * GIB)


def test_ret_1_and_2_retire(world, sync):
    settled(world)
    world.repo("acme/old", archived=True)
    world.have("acme/old", last_error="x")
    assert sync() == 0
    assert not (world.root / "acme" / "old").exists()
    assert (world.root / "_retired" / "acme" / "old" / ".git").is_dir()
    entry = world.entry("acme/old")
    assert (entry.last_status, entry.last_error) == ("retired", "")
    assert (entry.path, entry.retired_at) == ("_retired/acme/old", NOW)
    assert "retire acme/old (archived)" in world.out
    assert counts(world.records()[0]) == {"up_to_date": 20, "retired": 1}


def test_ret_1_occupied_target_gets_a_stamp(world):
    config = world.config()
    entry = world.have("acme/old")
    taken = world.root / "_retired" / "acme" / "old"
    taken.mkdir(parents=True)
    assert retire_repo(world.ctx, config.layout, entry, "archived") == "retired"
    assert entry.path == "_retired/acme/old.20261025T131500Z"
    assert (world.root / entry.path / ".git").is_dir()
    assert taken.is_dir()


def test_ret_3_failed_rename(world, sync):
    settled(world)
    world.have("acme/old")
    (world.root / "_retired").write_text("in the way")
    assert sync() == 1
    entry = world.entry("acme/old")
    assert entry.last_status == "failed"
    assert f"failed retire acme/old: {entry.last_error}" in world.out
    assert (world.root / "acme" / "old").is_dir()


def test_ret_4_drop_removes_only_the_entry(world, sync):
    world.have("acme/never", folder=False, cloned_at=None)
    assert sync(verbose=True) == 0
    assert world.manifest().get("acme/never") is None
    assert "drop acme/never (no clone; left the scope)" in world.out


def test_plan_2_retired_repository_comes_back(world, sync):
    world.repo("acme/api")
    world.have(
        "acme/api", folder=False, last_status="retired", path="_retired/acme/api", retired_at=NOW
    )
    assert sync() == 0
    entry = world.entry("acme/api")
    assert (entry.last_status, entry.path, entry.retired_at) == ("cloned", "acme/api", None)


def guarded(world) -> None:
    world.repo("acme/new")
    for number in range(2):
        world.have(f"acme/gone{number}")


def test_ret_6_guard_holds_retirements_back(world, sync):
    guarded(world)
    assert sync(quiet=True) == 0
    assert (world.root / "acme" / "gone0").is_dir()
    assert world.err == (
        "warning: acme: 2 retirements held back by the mass-retirement guard (limit: 20, or 10% "
        "of 2 entries). A short GitHub listing is the usual cause: check \"gh auth status\" and "
        "the token's SSO authorisation. Run \"mirror github plan --org acme\" to see them and "
        "\"mirror github sync --force-retire\" if they are intended.\n"
    )
    (record,) = world.records()
    assert record["retirement_skipped"] == {"acme": 2}
    assert counts(record) == {"cloned": 1}


def test_ret_6_advice_for_an_org_removed_from_the_config(world, sync):
    world.have("gone/api")
    assert sync() == 0
    assert 'Run "mirror github plan" to see them' in world.err


def test_ret_7_force_retire(world, sync):
    guarded(world)
    assert sync(force_retire=True) == 0
    assert world.err == ""
    (record,) = world.records()
    assert record["retirement_skipped"] == {}
    assert counts(record) == {"cloned": 1, "retired": 2}


# selection


def test_sync_3_limit_counts_the_rest_as_pending(world, sync):
    for name in ("a", "b", "c"):
        world.repo(f"acme/{name}")
    assert sync(limit=1) == 0
    assert counts(world.records()[0]) == {"cloned": 1, "pending": 2}
    assert world.entry("acme/b").last_status == ""


def test_sync_3_only(world, sync):
    for name in ("a", "b"):
        world.repo(f"acme/{name}")
    assert sync(only="B") == 0
    assert counts(world.records()[0]) == {"cloned": 1, "pending": 1}
    assert world.entry("acme/b").last_status == "cloned"


def test_cli_7_only_without_a_match(world, sync):
    world.repo("acme/a")
    with pytest.raises(UsageError, match="^no repository matches --only ghost$"):
        sync(only="ghost")
    assert not world.manifest_path.exists()
    assert not (world.root / ".github" / "progress.json").exists()


def test_sync_4_dry_run_writes_nothing(world, sync):
    world.repo("acme/api")
    world.repo("acme/web")
    step = FakeMetadata()
    assert sync(dry_run=True, limit=1, step=step) == 0
    assert world.out == ["would clone acme/api", "dry run: 1 operations; GitHub requests 1"]
    assert not world.root.exists()
    assert step.calls == []


def test_sync_4_dry_run_shows_retirements_and_the_guard(world, sync):
    guarded(world)
    before = world.manifest_path.read_text()
    assert sync(dry_run=True) == 0
    assert "2 retirements held back" in world.err
    assert world.out[0] == "would clone acme/new"
    assert sync(dry_run=True, force_retire=True) == 0
    assert "would retire acme/gone0 (not on GitHub)" in world.out
    assert world.manifest_path.read_text() == before
    assert not (world.root / ".github" / "sync.lock").exists()


def test_scope_8_unreadable_org_changes_nothing_and_exits_1(world, sync):
    world.org_errors["acme"] = (502, "Server Error")
    world.repo("beets/api")
    before = world.have("acme/api")
    beets = '[orgs.beets]\ngithub = "beets"\nmode = "all-non-archived"\n'
    assert sync(orgs=ACME + beets) == 1
    assert world.entry("acme/api") == before
    assert world.entry("beets/api").last_status == "cloned"
    assert "failed org acme: Server Error (HTTP 502)" in world.out
    (record,) = world.records()
    assert record["failures"] == [{"name": "acme", "message": "Server Error (HTTP 502)"}]
    assert counts(record) == {"cloned": 1}
    assert sync(orgs=ACME + beets, dry_run=True) == 1


# the run as a whole


def test_run_1_record(world, sync):
    fetchable(world)
    world.git["acme/api", "fetch"] = lambda call: (world.ctx.clock.advance(12.34), ok())[1]
    assert sync(org="acme", no_metadata=True, step=FakeMetadata()) == 0
    path = world.root / ".github" / "runs" / "20261025T131500Z.json"
    record = json.loads(path.read_text())
    assert record == {
        "schema_version": 1,
        "id": "20261025T131500Z",
        "kind": "sync",
        "started": NOW,
        "finished": "2026-10-25T13:15:12Z",
        "duration_seconds": 12.3,
        "exit_status": 0,
        "interrupted": False,
        "counts": {
            "cloned": 0,
            "fetched": 1,
            "up_to_date": 0,
            "dirty": 0,
            "diverged": 0,
            "failed": 0,
            "skipped_large": 0,
            "retired": 0,
            "pending": 0,
        },
        "github_requests": 1,
        "failures": [],
        "retirement_skipped": {},
        "metadata": None,
        "options": {
            "org": "acme",
            "only": None,
            "limit": None,
            "force_retire": False,
            "no_metadata": True,
            "quiet": False,
            "verbose": False,
            "config_path": str(world.ctx.cwd / "mirror-github.toml"),
            "clone": "blobless",
            "transport": "ssh",
            "workers": 8,
        },
    }
    assert world.out[-1] == (
        f"sync done in 12.3 s: fetched 1; GitHub requests 1; run record {path}"
    )


def test_lay_5_second_run_in_the_same_second(world, sync):
    sync()
    sync()
    assert sorted(r["id"] for r in world.records()) == ["20261025T131500Z", "20261025T131500Z-2"]


def test_sync_30_metadata_step(world, sync):
    world.repo("acme/api")
    step = FakeMetadata()
    assert sync(step=step, only="api", org="acme", limit=1, quiet=True) == 0
    assert step.calls == [
        MetadataOptions(org="acme", only="api", limit=None, quiet=True, trigger="sync")
    ]
    (record,) = world.records()
    assert record["metadata"] == {
        "refreshed": 2,
        "skipped_fresh": 1,
        "skipped_budget": 0,
        "failed": 0,
        "github_requests": 1,
    }
    assert record["github_requests"] == 2
    (summary,) = world.out  # OUT-6
    assert "; GitHub requests 2 (metadata 1); metadata: refreshed 2, skipped_fresh 1; " in summary


def test_run_4_failures_of_every_kind_in_order(world, sync):
    world.repo("acme/api")
    world.clone_result["api"] = fail(1, "no")
    world.org_errors["beets"] = (500, "Oops")
    step = FakeMetadata(
        exit_status=1,
        failures=[
            {"name": "acme/api", "message": "not found (404)"},
            {"name": "rate limit", "message": "API rate limit exceeded"},
        ],
    )
    beets = '[orgs.beets]\ngithub = "beets"\nmode = "all-non-archived"\n'
    assert sync(orgs=ACME + beets, step=step) == 1
    assert world.records()[0]["failures"] == [
        {"name": "acme/api", "message": "clone: no"},
        {"name": "beets", "message": "Oops (HTTP 500)"},
        {"name": "acme/api", "message": "metadata: not found (404)"},
        {"name": "metadata", "message": "rate limit: API rate limit exceeded"},
    ]


def test_exit_2_metadata_exit_status_alone_fails_the_sync(world, sync):
    assert sync(step=FakeMetadata(exit_status=1)) == 1
    assert world.records()[0]["exit_status"] == 1


@pytest.mark.parametrize("how", ["option", "config"])
def test_sync_31_metadata_step_is_skipped(world, sync, how):
    step = FakeMetadata()
    if how == "option":
        assert sync(step=step, no_metadata=True) == 0
    else:
        config = world.config()
        config = replace(config, metadata=replace(config.metadata, enabled=False))
        assert run_sync(world.ctx, config, SyncOptions(), metadata_step=step) == 0
    assert step.calls == []
    assert world.records()[0]["metadata"] is None


def test_lock_3_held_lock(world, sync):
    path = world.root / ".github" / "sync.lock"
    path.parent.mkdir(parents=True)
    with path.open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        holder.write('{"kind": "metadata", "pid": 77}')
        holder.flush()
        with pytest.raises(LockBusy) as caught:
            sync()
    assert str(caught.value) == "another mirror github metadata run is running (pid 77)"
    assert caught.value.exit_code == 2
    assert world.records() == []


def test_man_3_unreadable_manifest(world, sync):
    world.manifest_path.parent.mkdir(parents=True)
    world.manifest_path.write_text("{")
    with pytest.raises(ManifestError, match="^unreadable manifest: "):
        sync()
    assert not (world.root / ".github" / "progress.json").exists()
    assert (world.root / ".github" / "sync.lock").read_text() == ""


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["gh", "auth", "status"], "gh not found on PATH"),
        (["git", "--version"], "git not found on PATH"),
    ],
)
def test_gh_1_missing_programs(world, sync, command, message):
    world.runner.on(command, fail(127, "program not found"))
    with pytest.raises(ToolError, match=message):
        sync()
    assert not world.root.exists()


def test_cfg_18_root_that_cannot_be_created(world, sync):
    world.root.write_text("a file")
    with pytest.raises(MirrorError, match="^cannot create "):
        sync()


def test_cfg_9_roster_warning_even_when_quiet(world, sync):
    sync(orgs=ACME + '[roster]\npath = "x"\n', quiet=True)
    assert "[roster] path is set" in world.err


# progress, pacing, interruption, output


def test_prog_2_phases(world, sync, monkeypatch):
    settled(world)
    world.repo("acme/new")
    world.have("acme/gone")
    seen = []
    write = sync_module.ProgressFile._write

    def record(self):
        write(self)
        data = json.loads(self.path.read_text())
        seen.append((data["phase"], data["done"], data["total"], data["github_requests"]))

    monkeypatch.setattr(sync_module.ProgressFile, "_write", record)
    assert sync(step=FakeMetadata()) == 0
    assert seen == [("scope", 0, 0, 0), ("retire", 0, 1, 1), ("git", 0, 1, 1)]
    assert not (world.root / ".github" / "progress.json").exists()


def test_sync_10_gap_between_starts(world, sync):
    starts = []
    for name in ("a", "b", "c"):
        world.repo(f"acme/{name}")
        world.clone_result[name] = lambda call: (starts.append(None), ok())[1]
    assert sync(mirror="rate_sleep_seconds = 5") == 0
    assert len(starts) == 3
    assert world.records()[0]["duration_seconds"] == 10.0


def test_sync_40_signal_lets_the_operation_in_flight_finish(world, sync):
    for name in ("a", "b", "c"):
        world.repo(f"acme/{name}")
    handler = signal.getsignal(signal.SIGTERM)

    def interrupted(call):
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = threading.Event()
        deadline.wait(0.3)  # the main thread runs the handler meanwhile
        return ok()

    world.clone_result["a"] = interrupted
    step = FakeMetadata()
    assert sync(mirror="workers = 1", step=step) == 1
    (record,) = world.records()
    assert record["interrupted"] is True
    assert counts(record) == {"cloned": 1, "pending": 2}
    assert record["metadata"] is None and step.calls == []
    assert world.out[-1].startswith("sync interrupted after 0.0 s: cloned 1, pending 2; ")
    assert signal.getsignal(signal.SIGTERM) is handler
    assert not (world.root / ".github" / "progress.json").exists()


def test_sync_40_signal_while_reading_the_scope(world, sync):
    world.have("acme/api")
    before = world.manifest_path.read_text()
    api = world._api

    def interrupted(call):
        signal.raise_signal(signal.SIGINT)
        return api(call)

    world.runner.on(["gh", "api"], interrupted)
    explicit = '[orgs.acme]\ngithub = "acme"\nmode = "explicit"\ninclude = ["a", "b"]\n'
    assert sync(orgs=explicit, only="a") == 1
    assert len(world.runner.calls_matching(["gh", "api"])) == 1
    (record,) = world.records()
    assert record["interrupted"] is True and counts(record) == {}
    assert world.manifest_path.read_text() == before


def test_sync_40_signal_during_the_metadata_step(world, sync):
    step = FakeMetadata()
    step.during = lambda ctx, cancel: (signal.raise_signal(signal.SIGINT), cancel.is_set())
    assert sync(step=step) == 1
    (record,) = world.records()
    assert record["interrupted"] is True and record["metadata"] is not None


def test_sync_41_unexpected_error_starts_nothing_more_and_cleans_up(world, sync):
    for name in ("a", "b", "c"):
        world.repo(f"acme/{name}")

    def broken(call):
        raise RuntimeError("bug")

    world.clone_result = {"a": broken, "b": broken, "c": broken}
    with pytest.raises(RuntimeError):
        sync(mirror="workers = 1")
    assert not (world.root / ".github" / "progress.json").exists()
    assert (world.root / ".github" / "sync.lock").read_text() == ""


def test_out_7_verbose_shows_git_output_but_never_that_of_gh(world, sync):
    fetchable(world)
    world.git["acme/api", "fetch"] = ok("one\ntwo\n", "note\n")
    step = FakeMetadata()
    step.during = lambda ctx, cancel: ctx.runner.run(
        ["git", "-C", str(world.root / "acme" / "api"), "fetch"]
    )
    assert sync(verbose=True, step=step) == 0
    path = world.root / "acme" / "api"
    text = "\n".join(world.out)
    assert f"$ git -C {path} fetch --prune origin\n    one\n    two\n    note\nexit 0" in text
    assert f"$ git -C {path} fetch\nexit 0" in text  # SEC-4: the metadata step
    assert "ssh_url" not in text
    assert world.runner.trace is None


def test_sec_6_verbose_shows_no_credentials(world, sync):
    world.repo("acme/api", clone_url="https://me:hunter2@github.com/acme/api.git")
    world.repo("acme/web")
    (world.root / "acme" / "web" / ".git").mkdir(parents=True)
    world.git["acme/web", "remote"] = ok("https://me:hunter2@github.com/acme/web\n")
    sync(mirror='transport = "https"', verbose=True)
    text = "\n".join(world.out)
    assert "https://<redacted>@github.com/acme/api.git" in text
    assert "    https://<redacted>@github.com/acme/web" in text
    assert "hunter2" not in text


def test_out_8_summary_line():
    record = {
        "interrupted": False,
        "duration_seconds": 131.0,
        "counts": {"up_to_date": 523, "fetched": 12, "failed": 0},
        "github_requests": 335,
        "metadata": {
            "refreshed": 77,
            "skipped_fresh": 459,
            "skipped_budget": 0,
            "failed": 0,
            "github_requests": 309,
        },
    }
    assert sync_summary_line(record, Path("/r/x.json")) == (
        "sync done in 131.0 s: fetched 12, up_to_date 523; GitHub requests 335 (metadata 309); "
        "metadata: refreshed 77, skipped_fresh 459; run record /r/x.json"
    )
    record.update(counts={}, metadata=None, interrupted=True)
    assert sync_summary_line(record, None) == (
        "sync interrupted after 131.0 s: nothing to do; GitHub requests 335"
    )

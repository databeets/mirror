from __future__ import annotations

import json
import os
import signal
import threading
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from mirror.core.errors import LockBusy, ManifestError, MirrorError, ToolError, UsageError
from mirror.core.jsonio import read_json, write_json_atomic
from mirror.core.lock import RunLock
from mirror.core.progressfile import ProgressFile
from mirror.core.runner import RC_NOT_FOUND
from mirror.core.testing import DEFAULT_START, fail, make_context, ok
from mirror.core.timeutil import utc_iso
from mirror.sources.github import metadata
from mirror.sources.github.api import GitHub
from mirror.sources.github.config import GitHubConfig, MetadataConfig, OrgConfig
from mirror.sources.github.manifest import Entry, Manifest
from mirror.sources.github.types import MetadataOptions, MetadataResult

VARIABLES_JQ = "[.variables[].name]"
PAGE = "per_page=100&page=1"
VARIABLES_PAGE = "per_page=30&page=1"


class World:
    """A config, a manifest and a fake GitHub on which every read of a repository succeeds."""

    def __init__(self, tmp_path: Path, ctx, runner, clock) -> None:
        self.ctx, self.runner, self.clock = ctx, runner, clock
        orgs = {
            alias: OrgConfig(alias, login, "all-non-archived", (), (), (), True)
            for alias, login in (("acme", "acme"), ("beets", "databeets"))
        }
        self.config = GitHubConfig(
            path=tmp_path / "mirror-github.toml", files_read=(), root=tmp_path / "root",
            root_from="config", workers=8, clone="blobless", size_cap_mb=1024, schedule=(),
            rate_sleep_seconds=0, transport="ssh", orgs=orgs, roster_path="",
            metadata=MetadataConfig(True, "core", 7, 1500, 4),
        )
        self.layout = self.config.layout
        self.layout.ensure()
        self.manifest = Manifest(self.layout.manifest_path)
        self.cancel = threading.Event()
        runner.on(["gh", "auth", "status"], ok())
        self.rate_limit(5000)

    def rate_limit(self, remaining: int) -> None:
        self.runner.on_gh_api("rate_limit", {"resources": {"core": {"remaining": remaining}}})

    def add(self, key: str, *, cloned: bool = False, **fields) -> Entry:
        alias, name = key.split("/")
        login = self.config.orgs[alias].github if alias in self.config.orgs else alias
        entry = Entry(alias, login, name, default_branch="main", **fields)
        if cloned:
            entry.cloned_at = "2026-10-01T00:00:00Z"
            self.layout.clone_path(alias, name).mkdir(parents=True)
            self.git(entry, ["README.md"])
        self.manifest.put(entry)
        base = f"repos/{login}/{name}"
        on = self.runner.on_gh_api
        on(base, {"full_name": f"{login}/{name}", "default_branch": "main", "archived": False,
                  "topics": ["t"]})
        on(f"{base}/branches/main/protection", {"url": "u", "enforce_admins": {"enabled": True}})
        on(f"{base}/rules/branches/main?{PAGE}", [])
        on(f"{base}/teams?{PAGE}", [{"slug": "web", "name": "Web", "permission": "push",
                                     "permissions": {"push": True}}])
        on(f"{base}/actions/permissions", {"enabled": True, "selected_actions_url": "u"})
        on(f"{base}/actions/variables?{VARIABLES_PAGE}", ["B", "A"])
        on(f"{base}/environments?{PAGE}", {"environments": [{"name": "prod"}, {"name": "dev"}]})
        on(f"{base}/collaborators?affiliation=direct&{PAGE}", [{"login": "a", "role_name": "r"}])
        on(f"{base}/hooks?{PAGE}", [])
        on(f"{base}/properties/values", [{"property_name": "team", "value": "web"}])
        on(f"{base}/codeowners/errors", {"errors": []})
        on(f"orgs/{login}/properties/schema", [{"property_name": "team"}])
        return entry

    def git(self, entry: Entry, files: list[str], show: str = "") -> None:
        path = str(self.layout.clone_path(entry.alias, entry.name))
        listing = "".join(f"{name}\n" for name in files)
        self.runner.on(["git", "-C", path, "ls-tree", "-r", "--name-only", "HEAD"], ok(listing))
        self.runner.on(["git", "-C", path, "show"], ok(show))

    def seed(self, key: str, age_days: float, tier: str = "core", **sections) -> dict:
        alias, name = key.split("/")
        taken = utc_iso(self.clock.now() - timedelta(days=age_days))
        data = {"schema_version": 1, "summary": {}, "repository": {},
                "snapshot": {"taken": taken, "tier": tier, "requests": 4, "errors": {}},
                **sections}
        write_json_atomic(self.layout.snapshot_path(alias, name), data)
        return data

    def snapshot(self, key: str) -> dict:
        return read_json(self.layout.snapshot_path(*key.split("/")))

    def index(self) -> dict:
        return read_json(self.layout.index_path)

    def run(self, **options) -> MetadataResult:
        self.github = GitHub(self.ctx)
        progress = ProgressFile(self.layout.progress_path, kind="metadata", ctx=self.ctx)
        progress.start(phase="metadata")
        return metadata.run_metadata(
            self.ctx, self.config, self.manifest, self.github,
            MetadataOptions(**{"workers": 1, **options}), progress=progress, cancel=self.cancel,
        )

    def command(self, **options) -> int:
        self.manifest.save(self.clock.now())
        return metadata.metadata_command(self.ctx, self.config, MetadataOptions(**options))

    def take(self, entry: Entry, *, tier="core", previous=None, properties=False):
        return metadata.take_snapshot(
            self.ctx, GitHub(self.ctx), self.layout, entry, tier=tier, previous=previous,
            org_has_properties=properties, taken=self.clock.now(), stop=threading.Event(),
        )

    @property
    def paths(self) -> list[str]:
        return [call.args[2] for call in self.runner.calls_matching(["gh", "api"])]

    @property
    def refreshed(self) -> list[str]:
        """Repositories whose object was read, in order."""
        return [path.split("/")[2] for path in self.paths if path.count("/") == 2
                and path.startswith("repos/")]

    @property
    def stdout(self) -> str:
        return self.ctx.stdout.getvalue()


@pytest.fixture
def world(tmp_path, ctx, runner, clock) -> World:
    return World(tmp_path, ctx, runner, clock)


def record(result: MetadataResult) -> dict:
    return read_json(result.record_path)


# Selection


def test_meta_1_candidates(world):
    world.add("acme/api")
    world.add("acme/old", last_status="retired")
    world.add("gone/x")
    world.add("beets/api")
    world.add("beets/large", last_status="skipped_large")
    assert world.run().counts["refreshed"] == 3
    assert world.run(force=True, org="beets").counts["refreshed"] == 2
    assert world.run(force=True, only="API").counts["refreshed"] == 2
    assert world.run(force=True, only="beets/api").counts["refreshed"] == 1


def test_meta_3_and_4_due_order(world):
    for name in "abcdefg":
        world.add(f"acme/{name}")
    world.seed("acme/a", 8)
    world.seed("acme/b", 1)
    world.seed("acme/c", 30)
    world.seed("acme/e", 8)
    world.layout.snapshot_path("acme", "f").write_text("{broken")
    result = world.run()
    assert world.refreshed == ["d", "f", "g", "c", "a", "e"]
    assert result.counts == {"refreshed": 6, "skipped_fresh": 1, "skipped_budget": 0,
                             "failed": 0, "not_cloned": 6}
    world.runner.calls.clear()
    assert world.run(force=True).counts["skipped_fresh"] == 0
    assert world.refreshed[0] == "b"


def test_meta_2_core_snapshot_is_stale_for_a_full_run(world):
    world.add("acme/a")
    world.add("acme/b")
    world.seed("acme/a", 1, "core")
    world.seed("acme/b", 1, "full")
    world.run(tier="full")
    assert world.refreshed == ["a"]


def test_meta_5_limit(world):
    for name in "abc":
        world.add(f"acme/{name}")
    result = world.run(limit=2)
    assert (result.counts["refreshed"], result.counts["skipped_budget"]) == (2, 1)
    assert (result.stopped, result.exit_status) == ("limit", 0)
    assert world.run(limit=1).stopped is None


# Budget


def test_bud_1_nothing_due_makes_no_request(world):
    world.add("acme/a")
    world.seed("acme/a", 1)
    result = world.run()
    assert world.paths == []
    assert (result.exit_status, result.stopped, result.request_limit) == (0, None, None)
    data = record(result)
    assert (data["request_limit"], data["rate_limit_remaining"]) == (None, None)
    assert data["counts"]["skipped_fresh"] == 1


@pytest.mark.parametrize(
    ("budget", "remaining", "limit", "refreshed"),
    [
        (9, 5000, 9, 2),       # 1 + 2 x 4
        (8, 5000, 8, 1),
        (12, 5000, 12, 2),
        (13, 5000, 13, 3),
        (1500, 609, 9, 2),     # the floor of 600
        (1500, 604, 4, 0),     # BUD-8
        (1500, 100, -500, 0),
        (1, 5000, 1, 0),
    ],
)
def test_bud_2_4_5_6_budget_arithmetic(world, budget, remaining, limit, refreshed):
    for name in "abc":
        world.add(f"acme/{name}")
    world.rate_limit(remaining)
    result = world.run(budget=budget)
    assert result.request_limit == limit
    assert result.counts["refreshed"] == refreshed
    assert result.counts["skipped_budget"] == 3 - refreshed
    assert result.stopped == (None if refreshed == 3 else "budget")
    assert result.exit_status == 0
    assert result.github_requests == len(world.paths) == 1 + 4 * refreshed
    assert record(result)["rate_limit_remaining"] == remaining


def test_bud_5_repositories_in_flight_count_with_their_estimate(world):
    for name in "abcd":
        world.add(f"acme/{name}")
    both = threading.Barrier(2, timeout=10)

    def answer(call):
        both.wait()  # a and b are in flight together, having spent almost nothing
        return ok(json.dumps({"default_branch": "main"}))

    for name in "ab":
        world.runner.on(["gh", "api", f"repos/acme/{name}"], answer)
    result = world.run(budget=12, workers=4)  # 1 + 4 + 4, and a third would make 13
    assert sorted(world.refreshed) == ["a", "b"]
    assert (result.counts["skipped_budget"], result.stopped) == (2, "budget")


def test_bud_5_extra_pages_are_spent(world):
    world.add("acme/a")
    world.add("acme/b")
    teams = [{"slug": f"t{n:03}", "permission": "pull"} for n in range(101)]
    world.runner.on_gh_api(f"repos/acme/a/teams?{PAGE}", teams[:100])
    world.runner.on_gh_api("repos/acme/a/teams?per_page=100&page=2", teams[100:])
    result = world.run(budget=9)  # a costs 5, so b (1 + 5 + 4) does not fit
    assert (result.counts["refreshed"], result.github_requests) == (1, 6)
    assert world.snapshot("acme/a")["snapshot"]["requests"] == 5
    assert len(world.snapshot("acme/a")["teams"]) == 101


def test_bud_3_unreadable_rate_limit(world):
    world.add("acme/a")
    world.runner.on_gh_api("rate_limit", status=502, message="Server Error")
    result = world.run()
    assert world.paths == ["rate_limit"]
    assert result.stopped == "rate limit could not be read: Server Error (HTTP 502)"
    assert (result.exit_status, result.counts["skipped_budget"]) == (1, 1)
    assert (result.failures, result.github_requests) == ([], 1)


def test_bud_3_malformed_rate_limit(world):
    world.add("acme/a")
    world.runner.on_gh_api("rate_limit", {"resources": {}})
    assert world.run().stopped == "rate limit could not be read: unexpected answer"


@pytest.mark.parametrize("status", [403, 429])
@pytest.mark.parametrize(
    "path", ["rate_limit", "repos/acme/b", f"repos/acme/b/teams?{PAGE}"]
)
def test_bud_7_rate_limit_answer_stops_the_run(world, status, path):
    for name in "abc":
        world.add(f"acme/{name}")
    old = world.seed("acme/c", 9)
    world.runner.on_gh_api(path, status=status, message="API rate limit exceeded")
    result = world.run()
    done = 0 if path == "rate_limit" else 1
    assert world.paths[-1] == path
    assert (result.counts["refreshed"], result.counts["skipped_budget"]) == (done, 3 - done)
    assert result.counts["failed"] == 0
    assert result.stopped == "rate limit: API rate limit exceeded"
    assert result.failures == [{"name": "rate limit", "message": "API rate limit exceeded"}]
    assert result.exit_status == record(result)["exit_status"] == 1
    assert not world.layout.snapshot_path("acme", "b").exists()
    assert world.snapshot("acme/c") == old


def test_bud_7_other_repositories_in_flight_make_no_further_request(world):
    world.add("acme/a")
    world.add("acme/b")
    b_started, limited = threading.Event(), threading.Event()

    def limit(call):
        b_started.wait(10)
        limited.set()
        return fail(1, "gh: secondary rate limit (HTTP 403)")

    stop_seen = threading.Event()

    def slow(call):
        b_started.set()
        limited.wait(10)
        stop_seen.wait(0.3)  # lets the other thread process its answer
        return ok(json.dumps({"default_branch": "main"}))

    world.runner.on(["gh", "api", "repos/acme/a"], limit)
    world.runner.on(["gh", "api", "repos/acme/b"], slow)
    result = world.run(workers=2)
    assert sorted(world.paths) == ["rate_limit", "repos/acme/a", "repos/acme/b"]
    assert (result.counts["skipped_budget"], result.counts["refreshed"]) == (2, 0)


def test_gh_4_plain_403_is_not_a_rate_limit(world):
    world.add("acme/a")
    world.runner.on_gh_api("repos/acme/a", status=403, message="Must have admin rights")
    result = world.run()
    assert (result.counts["failed"], result.stopped) == (1, None)
    assert result.failures == [{"name": "acme/a", "message": "not permitted (403)"}]


def test_err_5_failed_repository(world):
    world.add("acme/a")
    world.add("acme/b")
    old = world.seed("acme/a", 9)
    world.runner.on_gh_api("repos/acme/a", status=404, message="Not Found")
    result = world.run()
    assert world.snapshot("acme/a") == old
    assert not any(path.startswith("repos/acme/a/") for path in world.paths)
    assert (result.counts["failed"], result.counts["refreshed"]) == (1, 1)
    assert (result.exit_status, result.stopped) == (1, None)
    assert "failed metadata acme/a: not found (404)\n" in world.stdout
    assert result.github_requests == 6


# Snapshot content


def test_snap_2_core_snapshot(world):
    entry = world.add("acme/web", cloned=True)
    world.git(entry, [".github/CODEOWNERS", ".github/workflows/ci.yml"], "* @acme/web\n")
    world.run()
    snapshot = world.snapshot("acme/web")
    assert set(snapshot) == {"schema_version", "snapshot", "repository", "protection", "rules",
                             "teams", "summary", "clone"}
    assert snapshot["snapshot"] == {"taken": "2026-10-25T13:15:00Z", "tier": "core",
                                    "requests": 4, "errors": {}}
    assert snapshot["protection"] == {"enforce_admins": {"enabled": True}}
    assert snapshot["clone"]["codeowners"] == {
        "path": ".github/CODEOWNERS", "lines": 1, "owners": ["@acme/web"]}
    assert snapshot["summary"]["protected"] is True
    assert snapshot["summary"]["push_teams"] == ["web"]
    assert snapshot["summary"]["workflow_count"] == 1
    git = world.runner.calls_matching(["git"])
    assert git[1].args[3:] == ("show", "HEAD:.github/CODEOWNERS")
    assert all(call.env["GIT_TERMINAL_PROMPT"] == "0" for call in git)


def test_snap_2_full_snapshot_costs_eleven(world):
    world.add("acme/web")
    world.add("acme/api")
    result = world.run(tier="full")
    snapshot = world.snapshot("acme/web")
    assert snapshot["snapshot"]["requests"] == 11
    assert result.github_requests == 1 + 1 + 2 * 11
    assert world.paths.count("orgs/acme/properties/schema") == 1  # SNAP-14
    assert snapshot["actions"] == {"permissions": {"enabled": True}, "variables": ["A", "B"]}
    assert snapshot["environments"] == ["dev", "prod"]
    assert snapshot["custom_properties"] == [{"property_name": "team", "value": "web"}]
    assert snapshot["codeowners_errors"] == {"count": 0, "errors": []}
    assert snapshot["collaborators"] == [{"login": "a", "role_name": "r"}]


def test_bud_4_schema_read_counts_against_the_limit(world):
    for name in "abc":
        world.add(f"acme/{name}")
    # 1 + 1 (schema) + 11 = 13 are spent when b is considered.
    assert world.run(tier="full", budget=23).counts["refreshed"] == 1
    assert world.run(tier="full", budget=24, force=True).counts["refreshed"] == 2


@pytest.mark.parametrize("answer", [{"data": []}, {"status": 404, "message": "Not Found"}])
def test_snap_14_org_without_custom_properties(world, answer):
    world.add("acme/web")
    world.runner.on_gh_api("orgs/acme/properties/schema", **answer)
    world.run(tier="full")
    assert "custom_properties" not in world.snapshot("acme/web")
    assert "repos/acme/web/properties/values" not in world.paths


def test_bud_7_rate_limit_on_the_schema_read(world):
    world.add("acme/web")
    world.runner.on_gh_api("orgs/acme/properties/schema", status=403, message="API rate limit")
    result = world.run(tier="full")
    assert result.stopped == "rate limit: API rate limit"
    assert world.refreshed == []


def test_sec_2_variables_are_read_by_name_only(world):
    entry = world.add("acme/web")
    world.take(entry, tier="full")
    calls = [c.args for c in world.runner.calls if "variables" in " ".join(c.args)]
    assert calls == [
        ("gh", "api", f"repos/acme/web/actions/variables?{VARIABLES_PAGE}", "--jq", VARIABLES_JQ)
    ]
    assert not any("secrets" in path for path in world.paths)


def test_snap_9_more_variables_than_one_page_holds(world):
    entry = world.add("acme/web")
    names = [f"V{number:02}" for number in range(31)]
    base = "repos/acme/web/actions/variables?per_page=30&page="
    world.runner.on_gh_api(base + "1", names[:30])
    world.runner.on_gh_api(base + "2", names[30:])
    assert world.take(entry, tier="full")["actions"]["variables"] == names


def test_sec_6_clone_error_shows_no_credentials(world):
    entry = world.add("acme/web", cloned=True)
    path = str(world.layout.clone_path("acme", "web"))
    world.runner.on(
        ["git", "-C", path, "ls-tree", "-r", "--name-only", "HEAD"],
        fail(128, "fatal: cannot read https://user:token@host/x\n"),
    )
    note = world.take(entry)["snapshot"]["errors"]["clone"]
    assert note == "unreadable: fatal: cannot read https://<redacted>@host/x"


def test_man_8_metadata_warns_about_a_skipped_entry(world):
    world.add("acme/web")
    world.manifest.save(world.clock.now())
    path = world.layout.manifest_path
    data = read_json(path)
    data["repositories"]["../x"] = data["repositories"]["acme/web"]
    write_json_atomic(path, data)
    assert metadata.metadata_command(world.ctx, world.config, MetadataOptions()) == 0
    assert "warning: manifest entry skipped" in world.ctx.stderr.getvalue()


def test_meta_12_core_run_drops_full_sections(world):
    world.add("acme/web")
    world.seed("acme/web", 9, "full", webhooks=[], actions={})
    world.run()
    snapshot = world.snapshot("acme/web")
    assert snapshot["snapshot"]["tier"] == "core"
    assert "webhooks" not in snapshot and "actions" not in snapshot


def test_snap_4_default_branch_is_percent_encoded_and_falls_back(world):
    entry = world.add("acme/web")
    world.runner.on_gh_api("repos/acme/web", {"default_branch": "release/1.0"})
    world.runner.on_gh_api("repos/acme/web/branches/release%2F1.0/protection", {})
    world.runner.on_gh_api(f"repos/acme/web/rules/branches/release%2F1.0?{PAGE}", [])
    assert world.take(entry)["snapshot"]["errors"] == {"clone": "not cloned"}
    world.runner.on_gh_api("repos/acme/web", {"default_branch": None})
    world.take(entry)
    assert "repos/acme/web/branches/main/protection" in world.paths


def test_snap_4_no_default_branch(world):
    entry = replace(world.add("acme/web"), default_branch="")
    world.runner.on_gh_api("repos/acme/web", {})
    snapshot = world.take(entry)
    errors = snapshot["snapshot"]["errors"]
    assert errors["protection"] == errors["rules"] == "no default branch"
    assert snapshot["snapshot"]["requests"] == 2
    assert snapshot["summary"]["protected"] is None


# Errors and facts


PREVIOUS = {
    "protection": {"old": True}, "rules": [{"type": "old"}], "teams": [{"slug": "old"}],
    "clone": {"codeowners": None, "workflows": ["old.yml"]},
    "actions": {"permissions": {"old": 1}, "variables": ["OLD"]}, "environments": ["old"],
    "collaborators": ["old"], "webhooks": ["old"], "custom_properties": ["old"],
    "codeowners_errors": {"count": 9},
}


@pytest.mark.parametrize(
    ("status", "message", "note", "kept", "protected"),
    [
        (404, "Branch not protected", "not protected (404)", False, False),
        (404, "Branch not found", "branch not found (404)", False, False),
        (404, "Not Found", "not found (404)", True, None),
        (404, "", "not found (404)", True, None),
        (403, "Upgrade to GitHub Pro", "not permitted (403)", True, None),
        (500, "Branch not protected", "Branch not protected (HTTP 500)", True, None),
    ],
)
def test_err_3_and_4_protection_answers(world, status, message, note, kept, protected):
    entry = world.add("acme/web")
    world.runner.on_gh_api("repos/acme/web/branches/main/protection", status=status,
                           message=message)
    snapshot = world.take(entry, previous=PREVIOUS)
    assert snapshot["snapshot"]["errors"]["protection"] == note
    assert snapshot["protection"] == ({"old": True} if kept else None)
    assert snapshot["summary"]["protected"] is protected
    assert snapshot["summary"]["required_reviews"] == (None if kept else 0)
    assert world.take(entry)["protection"] is None  # nothing to keep


@pytest.mark.parametrize(
    ("path", "section"),
    [
        (f"rules/branches/main?{PAGE}", "rules"),
        (f"teams?{PAGE}", "teams"),
        (f"environments?{PAGE}", "environments"),
        (f"collaborators?affiliation=direct&{PAGE}", "collaborators"),
        (f"hooks?{PAGE}", "webhooks"),
        ("properties/values", "custom_properties"),
        ("codeowners/errors", "codeowners_errors"),
        ("actions/permissions", "actions.permissions"),
        (f"actions/variables?{VARIABLES_PAGE}", "actions.variables"),
    ],
)
def test_err_1_failed_section_keeps_its_previous_value(world, path, section):
    entry = world.add("acme/web")

    def values(snapshot):
        for part in section.split("."):
            snapshot = snapshot[part]
        return snapshot

    for status, note in ((403, "not permitted (403)"), (502, "Bad (HTTP 502)")):
        world.runner.on_gh_api(f"repos/acme/web/{path}", status=status, message="Bad")
        snapshot = world.take(entry, tier="full", previous=PREVIOUS, properties=True)
        assert snapshot["snapshot"]["errors"] == {section: note, "clone": "not cloned"}
        assert values(snapshot) == values(PREVIOUS)
        assert values(world.take(entry, tier="full", properties=True)) is None


def test_err_1_malformed_answer_is_a_failed_section(world):
    entry = world.add("acme/web")
    world.runner.on_gh_api(f"repos/acme/web/teams?{PAGE}", [{"no": "slug"}])
    snapshot = world.take(entry, previous=PREVIOUS)
    assert snapshot["snapshot"]["errors"]["teams"] == "unexpected answer"
    assert snapshot["teams"] == PREVIOUS["teams"]
    assert snapshot["summary"]["push_teams"] is None  # SUM-1


def test_err_2_failed_section_does_not_change_the_exit_code(world):
    world.add("acme/web")
    world.runner.on_gh_api(f"repos/acme/web/teams?{PAGE}", status=502, message="Bad")
    result = world.run()
    assert (result.exit_status, result.failures, result.counts["refreshed"]) == (0, [], 1)


def test_err_3_no_codeowners_file(world):
    entry = world.add("acme/web")
    world.runner.on_gh_api("repos/acme/web/codeowners/errors", status=404, message="Not Found")
    snapshot = world.take(entry, tier="full", previous=PREVIOUS)
    assert snapshot["codeowners_errors"] is None
    assert snapshot["snapshot"]["errors"]["codeowners_errors"] == "no CODEOWNERS file (404)"


def test_snap_13_not_cloned(world):
    world.add("acme/web")
    result = world.run()
    snapshot = world.snapshot("acme/web")
    assert "clone" not in snapshot
    assert snapshot["snapshot"]["errors"] == {"clone": "not cloned"}
    assert snapshot["summary"]["has_codeowners"] is None
    assert result.counts["not_cloned"] == 1
    assert world.runner.calls_matching(["git"]) == []


@pytest.mark.parametrize("step", ["ls-tree", "show"])
def test_snap_13_unreadable_clone_keeps_the_previous_value(world, step):
    entry = world.add("acme/web", cloned=True)
    world.git(entry, ["CODEOWNERS"])
    path = str(world.layout.clone_path("acme", "web"))
    args = {"ls-tree": ["ls-tree", "-r", "--name-only", "HEAD"], "show": ["show"]}[step]
    world.runner.on(["git", "-C", path, *args], fail(128, "x\nfatal: bad HEAD\n\n"))
    snapshot = world.take(entry, previous=PREVIOUS)
    assert snapshot["snapshot"]["errors"] == {"clone": "unreadable: fatal: bad HEAD"}
    assert snapshot["clone"] == PREVIOUS["clone"]
    first = world.take(entry)
    assert first["clone"] is None and first["summary"]["has_codeowners"] is None


# Output, changes, records


def test_meta_8_and_9_item_lines_and_diff(world):
    world.add("acme/web")
    world.run()
    assert world.stdout == "metadata acme/web: 4 requests; clone not cloned\n"
    world.runner.on_gh_api("repos/acme/web", {"default_branch": "main", "topics": ["t", "u"]})
    assert world.run(force=True).exit_status == 0
    assert "changed" not in world.stdout
    world.runner.on_gh_api("repos/acme/web", {"default_branch": "main", "topics": []})
    world.ctx.stdout.truncate(0)
    world.ctx.stdout.seek(0)
    result = world.run(force=True, diff=True, quiet=True)
    assert world.stdout == "changed acme/web: topic removed: t; topic removed: u\n"
    assert record(result)["changes"] == [
        {"name": "acme/web", "items": ["topic removed: t", "topic removed: u"]}]


def test_chg_4_changes_are_recorded_without_diff_and_capped(world, monkeypatch):
    monkeypatch.setattr(metadata, "MAX_CHANGES", 2)
    for name in "abc":
        world.add(f"acme/{name}")
        world.seed(f"acme/{name}", 9, repository={"topics": []})
    data = record(world.run())
    assert [change["name"] for change in data["changes"]] == ["acme/a", "acme/b"]
    assert data["changes_omitted"] == 1


def test_run_6_record(world):
    world.add("acme/api")
    world.add("acme/web")
    world.runner.on_gh_api("repos/acme/api", status=404, message="Not Found")

    def slow(call):
        world.clock.advance(30.24)
        return ok("[]")

    world.runner.on(["gh", "api", f"repos/acme/web/teams?{PAGE}"], slow)
    result = world.run(trigger="sync")
    assert result.record_path == world.layout.runs_dir / "metadata-20261025T131500Z.json"
    assert record(result) == {
        "schema_version": 1, "id": "metadata-20261025T131500Z", "kind": "metadata",
        "trigger": "sync", "started": "2026-10-25T13:15:00Z",
        "finished": "2026-10-25T13:15:30Z", "duration_seconds": 30.2, "exit_status": 1,
        "counts": {"refreshed": 1, "skipped_fresh": 0, "skipped_budget": 0, "failed": 1,
                   "not_cloned": 1},
        "github_requests": 6, "request_limit": 1500, "rate_limit_remaining": 5000,
        "failures": [{"name": "acme/api", "message": "not found (404)"}],
        "changes": [], "changes_omitted": 0, "stopped": None,
        "options": {"org": None, "only": None, "limit": None, "tier": "core", "max_age_days": 7,
                    "budget": 1500, "workers": 1, "force": False, "diff": False},
    }


def test_run_6_requests_made_before_the_step_are_not_counted(world):
    world.add("acme/api")
    github = GitHub(world.ctx)
    github.get("rate_limit")
    progress = ProgressFile(world.layout.progress_path, kind="sync", ctx=world.ctx)
    progress.start(phase="git")
    world.clock.advance(2)
    result = metadata.run_metadata(
        world.ctx, world.config, world.manifest, github, MetadataOptions(workers=1),
        progress=progress, cancel=world.cancel)
    assert (result.github_requests, github.requests) == (5, 6)
    world.clock.advance(2)
    progress.update()
    live = read_json(world.layout.progress_path)
    assert (live["phase"], live["done"], live["total"]) == ("metadata", 1, 1)
    assert (live["current"], live["github_requests"]) == ("acme/api", 6)


def test_out_3_progress_line_on_a_terminal(tmp_path, runner, clock):
    world = World(tmp_path, make_context(tmp_path, runner=runner, clock=clock, tty=True),
                  runner, clock)
    world.add("acme/api")
    world.run()
    assert "metadata 1/1, requests 5/1500, elapsed 0:00, current: acme/api" in world.stdout
    assert world.stdout.endswith("\r\x1b[K")  # the caller's summary starts on a clean line


def test_sync_40_interruption_finishes_what_is_in_flight(world):
    for name in "abc":
        world.add(f"acme/{name}")

    def interrupt(call):
        world.cancel.set()
        return ok(json.dumps({"default_branch": "main"}))

    world.runner.on(["gh", "api", "repos/acme/a"], interrupt)
    result = world.run()
    assert (result.counts["refreshed"], result.counts["skipped_budget"]) == (1, 2)
    assert (result.stopped, result.exit_status) == ("interrupted", 1)
    world.runner.calls.clear()
    assert world.run().stopped == "interrupted"
    assert world.paths == []


def test_an_unexpected_error_is_raised_and_the_trace_restored(world):
    world.add("acme/a")

    def explode(call):
        raise RuntimeError("bug")

    world.runner.on(["gh", "api", "repos/acme/a"], explode)
    hook = world.ctx.runner.trace = lambda result, cwd: None
    with pytest.raises(RuntimeError, match="bug"):
        world.run()
    assert world.ctx.runner.trace is hook


# Secrets


@pytest.mark.parametrize("trigger", ["command", "sync"])
def test_sec_4_and_meta_10_verbose_shows_commands_and_exit_codes_only(world, trigger):
    entry = world.add("acme/web", cloned=True)
    world.git(entry, ["CODEOWNERS", "SECRET-file"], "* @SECRET\n")
    world.runner.on_gh_api("repos/acme/web", {"description": "SECRET", "default_branch": "main"})
    world.runner.on_gh_api(f"repos/acme/web/teams?{PAGE}", status=403, message="SECRET")

    def leaky(result, cwd):  # like the hook of a verbose sync, which prints git output
        world.ctx.out(result.stdout)

    world.ctx.runner.trace = leaky
    world.run(verbose=True, tier="full", trigger=trigger)
    path = world.layout.clone_path("acme", "web")
    assert "$ gh api rate_limit\nexit 0\n" in world.stdout
    assert f"$ gh api 'repos/acme/web/teams?{PAGE}'\nexit 1\n" in world.stdout
    assert f"$ git -C {path} show HEAD:CODEOWNERS\nexit 0\n" in world.stdout
    assert "SECRET" not in world.stdout + world.ctx.stderr.getvalue()
    assert world.ctx.runner.trace is leaky


def test_sec_1_nothing_secret_reaches_the_disk(world):
    world.add("acme/web")
    world.runner.on_gh_api("repos/acme/web", {"default_branch": "main",
                                              "temp_clone_token": "SECRET"})
    world.runner.on_gh_api(f"repos/acme/web/hooks?{PAGE}", [
        {"id": 1, "config": {"url": "https://u:SECRET@x.io/SECRET12?k=SECRET",
                             "secret": "SECRET"}}])
    world.run(tier="full")
    assert world.snapshot("acme/web")["webhooks"][0]["url"] == "https://x.io/<redacted>"
    for path in world.layout.root.rglob("*.json"):
        assert "SECRET" not in path.read_text()


# Index


def test_idx_1_index(world):
    world.add("acme/web")
    world.run()
    assert world.index() == {
        "schema_version": 1, "updated_at": "2026-10-25T13:15:00Z",
        "repositories": {"acme/web": {
            "taken": "2026-10-25T13:15:00Z", "tier": "core", "requests": 4, "error_count": 1,
            "protected": True, "has_codeowners": None, "admin_teams": []}},
    }


def test_idx_3_index_holds_exactly_the_snapshots_of_live_entries(world):
    for key in ("acme/a", "acme/b", "beets/c", "acme/none"):
        world.add(key)
    for key in ("acme/a", "acme/b", "beets/c", "acme/unknown"):
        world.seed(key, 1)
    metadata.rebuild_index(world.layout, world.manifest, {}, DEFAULT_START)
    assert list(world.index()["repositories"]) == ["acme/a", "acme/b", "beets/c"]
    world.layout.snapshot_path("acme", "b").unlink()
    metadata.rebuild_index(world.layout, world.manifest, {"acme/a": {"tier": "x"}}, DEFAULT_START)
    assert world.index()["repositories"]["acme/a"] == {"tier": "x"}
    assert list(world.index()["repositories"]) == ["acme/a", "beets/c"]


def test_ret_8_retired_repository_leaves_the_index_even_when_nothing_is_due(world):
    world.add("acme/a")
    entry = world.add("acme/b")
    world.run()
    world.manifest.put(replace(entry, last_status="retired"))
    assert world.run().github_requests == 0
    assert list(world.index()["repositories"]) == ["acme/a"]
    assert world.layout.snapshot_path("acme", "b").exists()


# The command


def test_meta_6_and_11_command(world):
    world.add("acme/web")
    seen = {}

    def look(call):
        seen["progress"] = read_json(world.layout.progress_path)
        seen["lock"] = read_json(world.layout.lock_path)
        return ok(json.dumps({"default_branch": "main"}))

    world.runner.on(["gh", "api", "repos/acme/web"], look)
    assert world.command() == 0
    assert (seen["progress"]["kind"], seen["progress"]["phase"]) == ("metadata", "metadata")
    assert (seen["progress"]["total"], seen["lock"]["kind"]) == (1, "metadata")
    assert world.stdout.splitlines()[-1] == (
        "metadata done in 0.0 s: refreshed 1, not_cloned 1; GitHub requests 5 of 1500; "
        f"run record {world.layout.runs_dir / 'metadata-20261025T131500Z.json'}")
    assert not world.layout.progress_path.exists()
    assert world.layout.lock_path.read_text() == ""
    assert world.runner.calls[0].args == ("gh", "auth", "status")


def test_meta_11_summary_variants():
    counts = dict.fromkeys(metadata.COUNT_NAMES, 0)
    result = MetadataResult(counts, 0, None, [], None, Path("/r.json"), 0)
    assert metadata.metadata_summary_line(result, 1.25) == (
        "metadata done in 1.2 s: nothing to do; GitHub requests 0; run record /r.json")
    counts.update(refreshed=2, skipped_fresh=1, skipped_budget=3, failed=4, not_cloned=5)
    result = MetadataResult(counts, 9, 10, [], "budget", Path("/r.json"), 0)
    assert metadata.metadata_summary_line(result, 60) == (
        "metadata done in 60.0 s: refreshed 2, skipped_fresh 1, skipped_budget 3, failed 4, "
        "not_cloned 5; GitHub requests 9 of 10; stopped: budget; run record /r.json")


def test_out_6_quiet_command_prints_only_the_summary(world):
    world.add("acme/web")
    world.command(quiet=True)
    assert world.stdout.count("\n") == 1 and world.stdout.startswith("metadata done in")


def test_meta_10_verbose_command_shows_the_auth_check(world):
    world.runner.on(["gh", "auth", "status"], ok("Token: SECRET"))
    world.command(verbose=True)
    assert world.stdout.startswith("$ gh auth status\nexit 0\nmetadata done")
    assert "SECRET" not in world.stdout


def test_cli_6_and_7_unknown_names(world):
    world.add("acme/web")
    with pytest.raises(UsageError, match="^unknown org alias: nope$"):
        world.command(org="nope")
    for options in ({"only": "nope"}, {"only": "web", "org": "beets"}):
        with pytest.raises(UsageError, match="^no repository matches --only"):
            world.command(**options)
    assert not world.layout.progress_path.exists()
    with RunLock(world.layout.lock_path, kind="sync", label="mirror github", ctx=world.ctx):
        pass  # the lock was released


def test_exit_3_cases(world):
    with RunLock(world.layout.lock_path, kind="sync", label="mirror github", ctx=world.ctx):
        with pytest.raises(LockBusy, match="another mirror github sync is running"):
            world.command()
    world.layout.manifest_path.write_text("{")
    with pytest.raises(ManifestError):
        metadata.metadata_command(world.ctx, world.config, MetadataOptions())
    assert not world.layout.progress_path.exists()
    world.runner.on(["gh", "auth", "status"], fail(RC_NOT_FOUND))
    with pytest.raises(ToolError, match="gh not found on PATH"):
        world.command()


def test_root_that_cannot_be_created(world, tmp_path):
    (tmp_path / "file").write_text("")
    config = replace(world.config, root=tmp_path / "file" / "root")
    with pytest.raises(MirrorError, match="cannot create"):
        metadata.metadata_command(world.ctx, config, MetadataOptions())


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_sync_40_signals_end_the_command(world, number):
    world.add("acme/a")
    world.add("acme/b")
    before = signal.getsignal(number)

    def interrupt(call):
        os.kill(os.getpid(), number)
        return ok(json.dumps({"default_branch": "main"}))

    world.runner.on(["gh", "api", "repos/acme/a"], interrupt)
    assert world.command(workers=1) == 1
    assert "; stopped: interrupted; run record" in world.stdout
    assert signal.getsignal(number) is before
    assert not world.layout.progress_path.exists()


# The plan line


def test_plan_7_disabled(world):
    config = replace(world.config, metadata=replace(world.config.metadata, enabled=False))
    assert metadata.plan_line(world.ctx, config, ["acme/a"]) == (
        "Metadata: not part of sync ([metadata] enabled = false)")


def test_bud_9_plan_line(world):
    keys = [f"acme/r{n}" for n in range(538)]
    assert metadata.plan_line(world.ctx, world.config, keys) == (
        "Metadata (core tier, max age 7 days, budget 1500 requests): 538 of 538 snapshots due "
        "(538 missing, 0 stale, 0 fresh); a run would refresh 374 with about 1497 GitHub "
        "requests, and 164 in later runs")
    world.seed("acme/r0", 1)
    world.seed("acme/r1", 8)
    assert metadata.plan_line(world.ctx, world.config, keys[:3]) == (
        "Metadata (core tier, max age 7 days, budget 1500 requests): 2 of 3 snapshots due "
        "(1 missing, 1 stale, 1 fresh); a run would refresh 2 with about 9 GitHub requests")
    assert world.runner.calls == []


def test_bud_9_plan_line_with_a_small_budget_and_full_tier(world):
    settings = replace(world.config.metadata, tier="full", budget=1, max_age_days=0.5)
    config = replace(world.config, metadata=settings)
    assert metadata.plan_line(world.ctx, config, ["acme/a"]) == (
        "Metadata (full tier, max age 0.5 days, budget 1 requests): 1 of 1 snapshots due "
        "(1 missing, 0 stale, 0 fresh); a run would refresh 0 with about 0 GitHub requests, "
        "and 1 in later runs")

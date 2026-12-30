from __future__ import annotations

import pytest

from mirror.sources.github.api import GitHub, RepoInfo
from mirror.sources.github.manifest import Entry
from mirror.sources.github.scope import (
    build_plan,
    guard_trips,
    needs_fetch,
    resolve_scope,
)
from mirror.sources.github.sync import run_plan

ACME = '[orgs.acme]\ngithub = "acme"\nmode = "all-non-archived"\n'
BEETS = '[orgs.beets]\ngithub = "databeets"\nmode = "explicit"\ninclude = ["one"]\n'
GIB = 1024 * 1024


@pytest.fixture
def plan(world):
    def _plan(orgs: str = ACME, org: str | None = None):
        config = world.config(orgs)
        scopes = resolve_scope(GitHub(world.ctx), config, org=org)
        return build_plan(config, world.manifest(), scopes, org=org)

    return _plan


def actions(plan) -> dict[str, str]:
    return {item.key: item.action for item in plan.items()}


def test_plan_1_actions(world, plan):
    for name in ("new", "same", "vanished"):
        world.repo(f"acme/{name}")
    world.repo("acme/pushed", pushed_at="2026-10-25T00:00:00Z")
    world.repo("acme/big", size=2 * GIB)
    world.repo("acme/grown", size=2 * GIB)
    for name in ("same", "pushed", "gone", "grown"):
        world.have(f"acme/{name}")
    world.have("acme/vanished", folder=False)
    world.have("acme/never", folder=False, cloned_at=None, last_status="failed")
    result = plan()
    assert actions(result) == {
        "acme/big": "skip_large",
        "acme/gone": "retire",
        "acme/grown": "retire",
        "acme/never": "drop",
        "acme/new": "clone",
        "acme/pushed": "fetch",
        "acme/same": "up_to_date",
        "acme/vanished": "clone",
    }
    reasons = {item.key: item.reason for item in result.items("retire")}
    assert reasons == {"acme/gone": "not on GitHub", "acme/grown": "over size cap"}
    assert result.keys_in_scope() == [
        "acme/big",
        "acme/new",
        "acme/pushed",
        "acme/same",
        "acme/vanished",
    ]


def test_plan_2_retired_entries(world, plan):
    world.repo("acme/back")
    world.repo("acme/big", size=2 * GIB)
    for name in ("back", "big", "gone"):
        world.have(f"acme/{name}", last_status="retired")  # a folder there is someone else's
    assert actions(plan()) == {"acme/back": "clone", "acme/big": "skip_large"}


def test_plan_3_entry_keeps_its_key_when_the_spelling_changes(world, plan):
    world.repo("acme/API")
    world.have("acme/api")
    (item,) = plan().items()
    assert (item.key, item.name, item.action) == ("acme/api", "api", "up_to_date")


def test_plan_4_operations_are_ordered_and_selected(world, plan):
    for name in ("b", "C", "d"):
        world.repo(f"acme/{name}")
    for number in range(20):
        world.repo(f"acme/z{number}")
        world.have(f"acme/z{number}")
    world.have("acme/a")
    result = plan()
    assert [op.key for op in result.operations()] == ["acme/a", "acme/b", "acme/C", "acme/d"]
    assert [op.key for op in result.operations(limit=2)] == ["acme/a", "acme/b"]
    assert [op.key for op in result.operations(only="c")] == ["acme/C"]
    assert [op.key for op in result.operations(only="ACME/D", limit=1)] == ["acme/d"]
    assert result.operations(only="z1") == []


def info(**fields) -> RepoInfo:
    values = {"default_branch": "main", "pushed_at": "2026-10-01T00:00:00Z", **fields}
    return RepoInfo("a", "o/a", "o", "", "", size_kb=1, archived=False, fork=False, **values)


@pytest.mark.parametrize(
    ("entry", "repo", "expected"),
    [
        ({}, {}, False),
        ({"last_fetch": None}, {}, True),
        ({}, {"pushed_at": "2026-10-02T00:00:01Z"}, True),
        ({}, {"pushed_at": "2026-10-02T00:00:00Z"}, False),
        ({}, {"pushed_at": None}, False),
        ({}, {"default_branch": "trunk"}, True),
        ({"last_status": "failed"}, {}, True),
        ({"last_status": "dirty"}, {}, True),
        ({"last_status": "diverged"}, {}, True),
        ({"last_status": "up_to_date"}, {}, False),
    ],
)
def test_fetch_1(entry, repo, expected):
    values = {"default_branch": "main", "last_fetch": "2026-10-02T00:00:00Z", **entry}
    assert needs_fetch(Entry("x", "o", "a", **values), info(**repo)) is expected


@pytest.mark.parametrize(
    ("retired", "entries", "trips"),
    [
        (2, 14, True),
        (1, 14, False),
        (1, 10, False),
        (1, 5, True),
        (20, 1000, False),
        (21, 1000, True),
        (0, 0, False),
    ],
)
def test_ret_5_guard_thresholds(retired, entries, trips):
    assert guard_trips(retired, entries) is trips


def test_ret_5_retired_entries_do_not_count(world, plan):
    world.repo("acme/a")
    world.have("acme/a")
    world.have("acme/gone")
    for number in range(30):
        world.have(f"acme/r{number}", folder=False, last_status="retired")
    org = plan().orgs["acme"]
    assert (org.retire_count, org.entry_count, org.guard_tripped) == (1, 2, True)


def test_ret_6_and_7_guarded_retirements_are_selected_only_by_force(world, plan):
    world.repo("acme/new")
    world.have("acme/gone")
    result = plan()
    assert [op.action for op in result.operations()] == ["clone"]
    assert [op.action for op in result.operations(force_retire=True)] == ["retire", "clone"]


def test_scope_8_unreadable_org_gets_no_action(world, plan):
    world.have("acme/api")
    world.org_errors["acme"] = (502, "Server Error")
    assert plan().items() == []


def test_scope_10_removed_alias_is_considered_only_without_org(world, plan):
    world.have("gone/api")
    world.have("gone/never", folder=False, cloned_at=None)
    result = plan()
    assert actions(result) == {"gone/api": "retire", "gone/never": "drop"}
    assert result.items("retire")[0].reason == "org removed from config"
    assert result.orgs["gone"].scope is None
    assert actions(plan(org="acme")) == {}


def show(world, orgs: str, *, org=None, verbose=False) -> tuple[int, list[str]]:
    seen = []

    def metadata_line(ctx, config, keys):
        seen.append(list(keys))
        return "Metadata: line"

    code = run_plan(
        world.ctx, world.config(orgs), org=org, verbose=verbose, metadata_line=metadata_line
    )
    assert len(seen) == 1
    return code, world.out


def test_plan_6_output(world):
    world.repo("acme/a", size=GIB)
    world.repo("acme/b", size=GIB // 2)
    world.repo("acme/c", pushed_at="2026-10-25T00:00:00Z")
    world.repo("acme/d")
    world.repo("acme/old", archived=True)
    world.repo("acme/big", size=GIB * 23 // 10)
    for name in ("c", "d", "old"):
        world.have(f"acme/{name}")
    world.have("acme/never", folder=False, cloned_at=None, last_status="")
    world.repo("databeets/two", asked="databeets/one")
    world.repo("other/x", asked="databeets/x")
    world.have("gone/api")
    beets = BEETS.replace('["one"]', '["one", "ghost", "x"]')
    code, lines = show(world, ACME + beets)
    assert code == 0
    assert lines == [
        "acme (github acme, all-non-archived): 5 in scope",
        "  to clone: 2 (1.5 GiB)",
        "  to fetch: 1",
        "  up to date: 1",
        "  skipped_large: 1",
        "    big 2.3 GiB",
        "  to retire: 1",
        "    old (archived)",
        "    mass-retirement guard: 1 retirements would be held back "
        "(limit: 20, or 10% of 4 entries); sync --force-retire performs them",
        "  to drop: 1",
        "    never",
        "beets (github databeets, explicit): 1 in scope",
        "  to clone: 1 (100 KiB)",
        "  to fetch: 0",
        "  up to date: 0",
        "  not on GitHub: 2",
        "    ghost",
        "    x (moved to other/x)",
        "  renamed: 1",
        "    one -> two",
        "gone (removed from config)",
        "  to retire: 1",
        "    api (org removed from config)",
        "    mass-retirement guard: 1 retirements would be held back "
        "(limit: 20, or 10% of 1 entries); sync --force-retire performs them",
        "Totals: to clone 3 (1.5 GiB), to fetch 1, up to date 1, skipped_large 1, to retire 2",
        "GitHub requests: 4",
        "Metadata: line",
    ]


def test_plan_6_verbose_lists_names(world):
    world.repo("acme/a", size=2048)
    world.repo("acme/b", pushed_at="2026-10-25T00:00:00Z")
    world.repo("acme/c")
    world.have("acme/b")
    world.have("acme/c")
    _, lines = show(world, ACME, verbose=True)
    assert lines[1:7] == [
        "  to clone: 1 (2.0 MiB)",
        "    a 2.0 MiB",
        "  to fetch: 1",
        "    b",
        "  up to date: 1",
        "    c",
    ]


def test_plan_5_unreadable_org_exits_1_and_nothing_is_written(world):
    world.org_errors["acme"] = (502, "Server Error")
    code, lines = show(world, ACME)
    assert code == 1
    assert lines[0] == (
        "acme (github acme, all-non-archived): unreadable: Server Error (HTTP 502)"
    )
    assert lines[1].startswith("Totals: to clone 0, to fetch 0")
    assert not world.root.exists()


def test_cfg_9_plan_warns_about_a_roster(world):
    show(world, ACME + '[roster]\npath = "x"\n')
    assert world.err == (
        "warning: [roster] path is set but rosters are not supported yet; ignored\n"
    )


def test_scope_1_plan_notes_that_only_public_repositories_are_visible(world):
    world.users.add("acme")
    world.repo("acme/api")
    note = "  note: acme is another user's account; only its public repositories are visible"
    _, lines = show(world, ACME)
    assert lines[:2] == ["acme (github acme, all-non-archived): 1 in scope", note]
    world.viewer = "ACME"
    _, lines = show(world, ACME)
    assert lines.count(note) == 1  # from the first plan


def test_gh_8_plan_shows_invalid_names_and_exits_1(world):
    world.repo("acme/api")
    world.repo("acme/evil", name="../../x")
    code, lines = show(world, ACME)
    assert code == 1
    assert "    repository skipped: invalid name in GitHub's answer: \"../../x\"" in lines
    assert any(line.startswith("Totals: to clone 1 ") for line in lines)


def test_gh_8_a_clone_with_an_unusable_answer_is_not_retired(world, plan):
    world.repo("acme/api", owner={"login": "not/valid"})
    world.have("acme/api")
    assert actions(plan()) == {}


def test_man_8_plan_warns_about_a_skipped_entry(world):
    world.have("acme/api")
    text = world.manifest_path.read_text().replace('"acme/api": {', '"acme/..": {')
    world.manifest_path.write_text(text)
    assert show(world, ACME)[0] == 0
    assert world.err == (
        'warning: manifest entry skipped: not an <alias>/<name> key: "acme/.."\n'
    )

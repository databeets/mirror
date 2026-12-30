from __future__ import annotations

import pytest

from mirror.sources.github.api import GitHub
from mirror.sources.github.manifest import Entry
from mirror.sources.github.scope import out_of_scope_reason, resolve_org, resolve_scope


def org(name: str = "acme", mode: str = "all-non-archived", **keys) -> str:
    lines = [f"[orgs.{name}]", f'github = "{name}"', f'mode = "{mode}"']
    for key, value in keys.items():
        text = str(value).lower() if isinstance(value, bool) else str(value).replace("'", '"')
        lines.append(f"{key} = {text}")
    return "\n".join(lines) + "\n"


@pytest.fixture
def resolve(world):
    def _resolve(**keys):
        config = world.config(org(**keys))
        return resolve_org(GitHub(world.ctx), config.orgs["acme"], size_cap_mb=config.size_cap_mb)

    return _resolve


def names(scope) -> list[str]:
    return [repo.info.name for repo in scope.repos.values()]


def test_scope_6_all_non_archived_leaves_out_archived_and_keeps_forks(world, resolve):
    world.repo("acme/api")
    world.repo("acme/old", archived=True)
    world.repo("acme/copy", fork=True)
    scope = resolve()
    assert names(scope) == ["api", "copy"]
    assert set(scope.listing) == {"api", "old", "copy"}


def test_cfg_7_include_forks_false_leaves_forks_out_except_included(world, resolve):
    world.repo("acme/copy", fork=True)
    world.repo("acme/copy2", fork=True)
    assert names(resolve(include_forks=False, include=["COPY2"])) == ["copy2"]


def test_scope_6_include_adds_archived_from_the_listing_without_a_lookup(world, resolve):
    world.repo("acme/Old", archived=True)
    scope = resolve(include=["old"])
    assert names(scope) == ["Old"]
    assert scope.renamed == []
    assert len(world.runner.calls_matching(["gh", "api"])) == 1


def test_scope_6_include_missing_from_the_listing_is_looked_up(world, resolve):
    world.repo("acme/new", asked="acme/before")
    scope = resolve(include=["ghost", "before"])
    assert scope.not_on_github == [("ghost", "")]
    assert scope.renamed == [("before", "new")]
    assert names(scope) == ["new"]
    assert world.runner.calls_matching(["gh", "api", "repos/acme/ghost"])


def test_scope_6_explicit_reads_no_listing_and_each_name_once(world, resolve):
    world.repo("acme/api", archived=True)
    world.repo("acme/other")
    scope = resolve(mode="explicit", include=["api", "API"])
    assert names(scope) == ["api"]
    assert [c.args[2] for c in world.runner.calls_matching(["gh", "api"])] == ["repos/acme/api"]


def test_cfg_8_explicit_without_include_is_an_empty_scope(world, resolve):
    scope = resolve(mode="explicit")
    assert scope.readable and not scope.repos
    assert world.runner.calls == []


def test_scope_6_exclude_removes_in_any_letter_case(world, resolve):
    world.repo("acme/api")
    world.repo("acme/web")
    assert names(resolve(exclude=["API"])) == ["web"]


def test_scope_6_exclude_removes_the_answered_name_of_a_rename(world, resolve):
    world.repo("acme/new", asked="acme/old")
    assert names(resolve(mode="explicit", include=["old"], exclude=["new"])) == []


def test_scope_6_large_is_above_the_cap_and_not_allowed(world, resolve):
    cap = 1024 * 1024
    world.repo("acme/at", size=cap)
    world.repo("acme/over", size=cap + 1)
    world.repo("acme/allowed", size=cap + 1)
    scope = resolve(allow_large=["ALLOWED"])
    assert {name: repo.large for name, repo in scope.repos.items()} == {
        "at": False,
        "over": True,
        "allowed": False,
    }


def test_scope_3_repository_of_another_owner_is_not_on_github(world, resolve):
    world.repo("other/ghost", asked="acme/ghost")
    scope = resolve(mode="explicit", include=["ghost"])
    assert scope.not_on_github == [("ghost", "moved to other/ghost")]
    assert not scope.repos


def test_scope_3_owner_is_compared_without_letter_case(world, resolve):
    world.repo("ACME/api", asked="acme/api")
    assert names(resolve(mode="explicit", include=["api"])) == ["api"]


def test_scope_4_rename_and_spelling_are_reported(world, resolve):
    world.repo("acme/new-name", asked="acme/Old-Name")
    world.repo("acme/Web", asked="acme/web")
    scope = resolve(mode="explicit", include=["web", "Old-Name"])
    assert scope.renamed == [("Old-Name", "new-name"), ("web", "Web")]
    assert sorted(names(scope)) == ["Web", "new-name"]


def test_scope_1_user_account(world, resolve):
    world.users.add("acme")
    world.repo("acme/api")
    world.repo("acme/secret", private=True)
    scope = resolve()
    assert (names(scope), scope.public_only) == (["api"], True)
    world.viewer = "acme"
    scope = resolve()
    assert (names(scope), scope.public_only) == (["api", "secret"], False)


def test_gh_8_invalid_names_never_enter_the_scope(world, resolve):
    world.repo("acme/api")
    world.repo("acme/evil", name="../../x")
    scope = resolve()
    assert (names(scope), list(scope.invalid), scope.readable) == (["api"], ["../../x"], True)
    scope = resolve(mode="explicit", include=["api", "evil"])
    assert (names(scope), list(scope.invalid), scope.readable) == (["api"], ["evil"], True)


@pytest.mark.parametrize(
    ("answer", "note"),
    [
        ((502, "Server Error"), "Server Error (HTTP 502)"),
        ((403, "Forbidden"), "not permitted (403)"),
        ((404, "Not Found"), "not found (404)"),
    ],
)
def test_scope_8_failed_listing_makes_the_org_unreadable(world, resolve, answer, note):
    world.org_errors["acme"] = answer
    scope = resolve()
    assert (scope.readable, scope.error, scope.repos) == (False, note, {})


def test_scope_8_failed_lookup_makes_the_org_unreadable(world, resolve):
    world.repo("acme/api")
    world.lookup_errors["acme/web"] = (500, "Oops")
    scope = resolve(mode="explicit", include=["api", "web"])
    assert (scope.readable, scope.error, scope.repos) == (False, "Oops (HTTP 500)", {})


def test_scope_10_org_resolves_only_that_org(world):
    config = world.config(org("beets") + org("acme"))
    assert list(resolve_scope(GitHub(world.ctx), config)) == ["acme", "beets"]
    world.runner.calls.clear()
    assert list(resolve_scope(GitHub(world.ctx), config, org="beets")) == ["beets"]
    assert len(world.runner.calls) == 1


def test_scope_9_reasons(world):
    big = 2 * 1024 * 1024
    world.repo("acme/old", archived=True)
    world.repo("acme/copy", fork=True)
    world.repo("acme/big", size=big)
    world.repo("acme/kept", archived=True, size=big)
    world.repo("acme/out", archived=True)
    config = world.config(
        org(include_forks=False, include=["kept"], exclude=["OUT"])
        + org("beets", mode="explicit", include=["gone"])
    )
    scopes = resolve_scope(GitHub(world.ctx), config)

    def reason(alias: str, name: str) -> str:
        return out_of_scope_reason(Entry(alias, alias, name), config, scopes.get(alias))

    assert reason("gone", "api") == "org removed from config"
    assert reason("acme", "out") == "excluded"
    assert reason("beets", "other") == "not in include list"
    assert reason("beets", "gone") == "not on GitHub"
    assert reason("acme", "nowhere") == "not on GitHub"
    assert reason("acme", "OLD") == "archived"
    assert reason("acme", "copy") == "fork (include_forks = false)"
    assert reason("acme", "big") == "over size cap"
    # Archived, but in scope through include: only its size keeps it out.
    assert reason("acme", "kept") == "over size cap"

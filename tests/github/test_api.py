from __future__ import annotations

import pytest

from mirror.core.errors import ToolError
from mirror.core.runner import RC_NOT_FOUND, RC_TIMEOUT
from mirror.core.testing import fail, ok
from mirror.sources.github.api import (
    ApiResponse,
    GitHub,
    GitHubError,
    InvalidRepoError,
    check_git,
    error_note,
    list_org_repos,
    lookup_repo,
)


@pytest.fixture
def github(ctx):
    return GitHub(ctx)


def repo(name: str, owner: str = "acme", **extra) -> dict:
    return {
        "name": name,
        "full_name": f"{owner}/{name}",
        "owner": {"login": owner},
        "ssh_url": f"git@github.com:{owner}/{name}.git",
        "clone_url": f"https://github.com/{owner}/{name}.git",
        "default_branch": "main",
        "pushed_at": "2026-10-24T22:03:51Z",
        "size": 5,
        "archived": False,
        "fork": False,
        **extra,
    }


def paths(runner) -> list[str]:
    return [call.args[2] for call in runner.calls_matching(["gh", "api"])]


def test_gh_2_command_environment_and_counting(ctx, runner, github):
    ctx.environ = {"PATH": "/bin"}
    runner.on(["gh", "api"], ok("[1]"))
    assert github.get("a/b") == ApiResponse(True, 200, [1], "", False)
    github.get("a/b", jq=".x")
    assert [call.args for call in runner.calls] == [
        ("gh", "api", "a/b"),
        ("gh", "api", "a/b", "--jq", ".x"),
    ]
    assert (runner.calls[0].env, runner.calls[0].timeout) == ({"PATH": "/bin"}, 60.0)
    runner.on(["gh", "api"], fail())
    github.get("a/b")
    assert github.requests == 3


@pytest.mark.parametrize(
    ("result", "status", "message"),
    [
        (fail(1, "note\ngh: Not Found (HTTP 404)\n"), 404, "Not Found"),
        (fail(1, "gh: a (HTTP 500)\ngh: b (HTTP 502)\n"), 502, "b"),
        (fail(1, "\n  no network \nmore\n"), None, "no network"),
        (fail(4), None, "gh exited 4"),
        (ok("not json"), None, "the answer is not valid JSON"),
        (fail(RC_TIMEOUT, "timed out after 60 s"), None, "timed out after 60 s"),
    ],
)
def test_gh_3_and_6_failures(runner, github, result, status, message):
    runner.on(["gh", "api"], result)
    assert github.get("x") == ApiResponse(False, status, None, message, False)


@pytest.mark.parametrize(
    ("status", "message", "limited"),
    [
        (403, "API Rate Limit exceeded for user", True),
        (429, "secondary rate limit", True),
        (403, "Resource not accessible", False),
        (500, "rate limit", False),
    ],
)
def test_gh_4_rate_limit_answers(runner, github, status, message, limited):
    runner.on_gh_api("x", status=status, message=message)
    assert github.get("x").rate_limited is limited


def test_gh_5_pages_until_a_short_one(runner, github):
    runner.on_gh_api("r/teams?per_page=100&page=1", list(range(100)))
    runner.on_gh_api("r/teams?per_page=100&page=2", [100])
    assert github.get_pages("r/teams").data == list(range(101))
    assert github.requests == 2


def test_gh_5_a_full_last_page_needs_one_more_request(runner, github):
    runner.on_gh_api("r?a=b&per_page=100&page=1", list(range(100)))
    runner.on_gh_api("r?a=b&per_page=100&page=2", [])
    assert len(github.get_pages("r?a=b").data) == 100
    assert github.requests == 2


def test_get_pages_with_items_and_jq(runner, github):
    runner.on_gh_api("e?per_page=100&page=1", {"total_count": 1, "environments": [{"name": "p"}]})
    assert github.get_pages("e", items="environments").data == [{"name": "p"}]
    runner.on_gh_api("v?per_page=100&page=1", ["A"])
    assert github.get_pages("v", jq=".n").data == ["A"]
    assert runner.calls[-1].args[3:] == ("--jq", ".n")


def test_get_pages_returns_the_first_failure(runner, github):
    runner.on_gh_api("x?per_page=100&page=1", list(range(100)))
    runner.on_gh_api("x?per_page=100&page=2", status=502, message="Server Error")
    response = github.get_pages("x")
    assert (response.ok, response.status, response.data) == (False, 502, None)
    runner.on_gh_api("y?per_page=100&page=1", {"no": "list"})
    assert not github.get_pages("y").ok
    assert not github.get_pages("y", items="other").ok


def test_gh_1_auth_check_is_not_counted(runner, github):
    runner.on(["gh", "auth", "status"], ok())
    github.check_auth()
    assert github.requests == 0
    runner.on(["gh", "auth", "status"], fail(1, "not logged in"))
    with pytest.raises(ToolError) as caught:
        github.check_auth()
    assert str(caught.value) == (
        'gh is not authenticated: run "gh auth status" and "gh auth login"'
    )
    runner.on(["gh", "auth", "status"], fail(RC_NOT_FOUND))
    with pytest.raises(ToolError, match="^gh not found on PATH$"):
        github.check_auth()


def test_gh_1_git_check(ctx, runner):
    runner.on(["git", "--version"], ok("git version 2"))
    check_git(ctx)
    assert runner.calls[0].env["GIT_TERMINAL_PROMPT"] == "0"
    runner.on(["git", "--version"], fail(RC_NOT_FOUND))
    with pytest.raises(ToolError, match="^git not found on PATH$"):
        check_git(ctx)


@pytest.mark.parametrize(
    ("status", "message", "note"),
    [
        (403, "x", "not permitted (403)"),
        (404, "x", "not found (404)"),
        (502, "Server Error", "Server Error (HTTP 502)"),
        (None, "no network", "no network"),
    ],
)
def test_gh_7_error_note(status, message, note):
    assert error_note(ApiResponse(False, status, None, message, False)) == note


ORG = "orgs/acme/repos?type=all&per_page=100&page="
USER = "users/acme/repos?type=all&per_page=100&page="


def test_scope_1_and_2_org_listing(runner, github):
    runner.on_gh_api(ORG + "1", [repo("api", pushed_at=None, default_branch=None, size=7)])
    (info,) = list_org_repos(github, "acme").repos
    assert (info.name, info.full_name, info.owner) == ("api", "acme/api", "acme")
    assert (info.pushed_at, info.default_branch, info.size_kb) == (None, "", 7)
    assert info.ssh_url == "git@github.com:acme/api.git"
    assert (info.archived, info.fork) == (False, False)


def test_scope_1_user_fallback_keeps_only_owned(runner, github):
    runner.on_gh_api("user", {"login": "me"})
    runner.on_gh_api(ORG + "1", status=404, message="Not Found")
    runner.on_gh_api(USER + "1", [repo("a", "Acme"), repo("b", "other")])
    listing = list_org_repos(github, "acme")
    assert [info.name for info in listing.repos] == ["a"]
    assert listing.public_only
    assert paths(runner) == [ORG + "1", "user", USER + "1"]


OWN = "user/repos?affiliation=owner&visibility=all&per_page=100&page="


def test_scope_1_own_account_lists_private_repositories_too(runner, github):
    runner.on_gh_api("user", {"login": "Acme"})
    for login in ("acme", "other"):
        runner.on_gh_api(f"orgs/{login}/repos?type=all&per_page=100&page=1", status=404)
    runner.on_gh_api("users/other/repos?type=all&per_page=100&page=1", [])
    runner.on_gh_api(OWN + "1", [repo("secret", "Acme")])
    listing = list_org_repos(github, "acme")
    assert ([info.name for info in listing.repos], listing.public_only) == (["secret"], False)
    assert list_org_repos(github, "other").public_only
    assert paths(runner).count("user") == 1


@pytest.mark.parametrize("status", [403, 404])
def test_scope_1_token_without_a_user_reads_the_public_listing(runner, github, status):
    runner.on_gh_api("user", status=status, message="Resource not accessible by integration")
    runner.on_gh_api(ORG + "1", status=404, message="Not Found")
    runner.on_gh_api(USER + "1", [repo("a")])
    assert list_org_repos(github, "acme").public_only


@pytest.mark.parametrize(
    ("status", "message"), [(502, "Server Error"), (403, "API rate limit exceeded")]
)
def test_scope_1_failed_user_read_fails_the_listing(runner, github, status, message):
    """The public listing instead would make private clones look deleted."""
    runner.on_gh_api("user", status=status, message=message)
    runner.on_gh_api(ORG + "1", status=404, message="Not Found")
    with pytest.raises(GitHubError):
        list_org_repos(github, "acme")
    assert paths(runner) == [ORG + "1", "user"]


BAD_NAMES = ["../../../acme", "..", ".", "", "a/b", "a\n", "a b", "/etc"]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_gh_8_invalid_names_are_skipped_and_noted(runner, github, name):
    runner.on_gh_api(ORG + "1", [repo("api"), repo(name), repo(".github")])
    listing = list_org_repos(github, "acme")
    assert [info.name for info in listing.repos] == ["api", ".github"]
    (invalid,) = listing.invalid
    assert "invalid name in GitHub's answer" in invalid.note
    assert "\n" not in invalid.note
    runner.on_gh_api("repos/acme/api", repo(name))
    with pytest.raises(InvalidRepoError):
        lookup_repo(github, "acme", "api")


def test_gh_8_invalid_owner(runner, github):
    runner.on_gh_api(ORG + "1", [repo("api", "../acme")])
    listing = list_org_repos(github, "acme")
    assert listing.repos == []
    assert listing.invalid[0].note.endswith('invalid owner in GitHub\'s answer: "../acme"')


def test_gh_5_page_size_decides_which_page_is_the_last(runner, github):
    runner.on_gh_api("v?per_page=30&page=1", list(range(30)))
    runner.on_gh_api("v?per_page=30&page=2", [30])
    assert github.get_pages("v", page_size=30).data == list(range(31))


def test_scope_1_only_a_404_on_page_1_falls_back(runner, github):
    runner.on_gh_api(ORG + "1", [repo(f"r{n}") for n in range(100)])
    runner.on_gh_api(ORG + "2", status=404, message="Not Found")
    with pytest.raises(GitHubError):
        list_org_repos(github, "acme")
    assert paths(runner) == [ORG + "1", ORG + "2"]


@pytest.mark.parametrize(("status", "note"), [(404, "not found (404)"), (403, "not permitted (403)")])
def test_scope_8_listing_failures(runner, github, status, note):
    runner.on_gh_api("user", {"login": "me"})
    runner.on_gh_api(ORG + "1", status=status, message="x")
    runner.on_gh_api(USER + "1", status=404, message="x")
    with pytest.raises(GitHubError) as caught:
        list_org_repos(github, "acme")
    assert (caught.value.note, caught.value.response.status) == (note, status)


def test_scope_3_lookup(runner, github):
    runner.on_gh_api("repos/acme/api", repo("API", "moved"))
    info = lookup_repo(github, "acme", "api")
    assert (info.name, info.owner) == ("API", "moved")
    runner.on_gh_api("repos/acme/ghost", status=404, message="Not Found")
    assert lookup_repo(github, "acme", "ghost") is None
    runner.on_gh_api("repos/acme/bad", status=502, message="Server Error")
    with pytest.raises(GitHubError, match=r"Server Error \(HTTP 502\)"):
        lookup_repo(github, "acme", "bad")


def test_malformed_repositories_are_a_failed_read(runner, github):
    runner.on_gh_api("repos/acme/api", {"name": "api"})
    with pytest.raises(GitHubError, match="unexpected answer"):
        lookup_repo(github, "acme", "api")
    runner.on_gh_api(ORG + "1", ["text"])
    with pytest.raises(GitHubError, match="unexpected answer"):
        list_org_repos(github, "acme")

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mirror.core.timeutil import utc_iso
from mirror.sources.github import snapshot as snap

NOW = datetime(2026, 10, 25, 13, 15, tzinfo=timezone.utc)


def team(slug: str, permission: str = "push", role: str | None = None, **flags: bool) -> dict:
    found = {"slug": slug, "name": slug.upper(), "permission": permission, "permissions": flags}
    return found if role is None else {**found, "role_name": role}


# Sections


def test_snap_3_repository_keeps_only_the_listed_fields():
    section = snap.repository_section(
        {
            "full_name": "acme/web",
            "topics": ["b", "a"],
            "license": {"spdx_id": "MIT", "url": "x"},
            "parent": {"full_name": "up/web", "temp_clone_token": "SECRET"},
            "temp_clone_token": "SECRET",
            "hooks_url": "https://api.github.com/x",
            "security_and_analysis": {"secret_scanning": {"status": "enabled"}},
        }
    )
    assert len(section) == 38
    assert section["topics"] == ["a", "b"]
    assert (section["license"], section["parent"]) == ("MIT", "up/web")
    assert section["template_repository"] is None and section["has_wiki"] is None
    assert "SECRET" not in str(section) and "hooks_url" not in section


def test_snap_5_urls_are_removed_at_every_depth():
    assert snap.strip_urls(
        {"url": 1, "a": [{"users_url": 1, "b": {"url": 2, "curl": 3}}], "urls": 4}
    ) == {"a": [{"b": {"curl": 3}}], "urls": 4}


def test_snap_6_rules_lose_their_links():
    assert snap.rules_section([{"type": "deletion", "_links": {}}]) == [{"type": "deletion"}]


def test_snap_7_and_8_teams_and_levels_with_custom_roles():
    teams = [
        team("web", role="admin", admin=True, maintain=True, push=True),
        team("ops", role="release-manager", admin=False, maintain=True, push=True),
        team("dev", push=True),
        team("bots", role="custom-writer", push=True),
        team("qa", "triage", push=False),
    ]
    assert [(t["slug"], t["permission"]) for t in snap.teams_section(teams)] == [
        ("bots", "custom-writer"),
        ("dev", "push"),
        ("ops", "release-manager"),
        ("qa", "triage"),
        ("web", "admin"),
    ]
    assert snap.team_levels(teams) == {
        "admin_teams": ["web"],
        "maintain_teams": ["ops"],
        "push_teams": ["bots", "dev"],
    }


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://hooks.example.com/services/T024BE7LD/B08N3JU1X/Xy7aQpL0mN3bV5cX9zK2jH4g?x=1",
            "https://hooks.example.com/services/<redacted>/<redacted>/<redacted>",
        ),
        ("https://user:pass@ci.example.com:8443/hook#frag", "https://ci.example.com:8443/hook"),
        ("https://token@ci.example.com/", "https://ci.example.com/"),
        ("https://ci.example.com?secret=abc", "https://ci.example.com"),
        ("http://[::1]:80/a", "http://[::1]:80/a"),
        # 5 with a digit, 6 with a digit, 15 without, 16 without
        ("https://x.io/abcd1/abcde1", "https://x.io/abcd1/<redacted>"),
        (f"https://x.io/{'a' * 15}/{'a' * 16}", f"https://x.io/{'a' * 15}/<redacted>"),
        ("https://x.io:port/secret", ""),
        ("https://[broken/secret", ""),
        ("not a url", ""),
        ("mailto:me@example.com", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_sec_3_webhook_url_redaction(url, expected):
    assert snap.redact_webhook_url(url) == expected


def test_snap_10_webhooks_store_no_secret():
    hooks = [
        {"id": 2, "name": "web", "active": True, "events": ["push", "issues"],
         "config": {"url": "https://x.io/a?token=SECRET", "secret": "SECRET"}},
        {"id": 1, "name": "web", "active": False, "events": [], "config": {}},
    ]
    assert snap.webhooks_section(hooks) == [
        {"id": 1, "name": "web", "active": False, "events": [], "url": ""},
        {"id": 2, "name": "web", "active": True, "events": ["issues", "push"],
         "url": "https://x.io/a"},
    ]


def test_snap_2_collaborators_and_snap_11_codeowners_errors():
    assert snap.collaborators_section(
        [{"login": "b", "role_name": "write", "id": 1}, {"login": "a", "role_name": "admin"}]
    ) == [{"login": "a", "role_name": "admin"}, {"login": "b", "role_name": "write"}]
    error = {"path": "CODEOWNERS", "line": 3, "kind": "Unknown owner", "message": "m"}
    assert snap.codeowners_errors_section({"errors": [{**error, "source": "x"}]}) == {
        "count": 1,
        "errors": [error],
    }


def test_snap_12_codeowners_parsing():
    text = (
        "# comment @nobody\n\n  # indented @nobody\r\n"
        "*  @acme/web me@example.com # because @nobody\n"
        "@odd-pattern/ @acme/api @acme/web\n"
        "/no-owner\n"
        "/x a#b@c word\n"
    )
    assert snap.parse_codeowners(text) == (
        4, ["@acme/api", "@acme/web", "a#b@c", "me@example.com"]
    )


def test_snap_12_codeowners_location_order():
    assert snap.find_codeowners(["docs/CODEOWNERS", "CODEOWNERS"]) == "CODEOWNERS"
    assert snap.find_codeowners(["CODEOWNERS", ".github/CODEOWNERS"]) == ".github/CODEOWNERS"
    assert snap.find_codeowners(["src/CODEOWNERS"]) is None


def test_snap_12_clone_section():
    paths = [
        ".github/workflows/z.yml", ".github/workflows/a.yaml", ".github/workflows/sub/no.yml",
        ".github/workflows/notes.md", "readme.MD", "docs/SECURITY.md", ".github/dependabot.yml",
    ]
    section = snap.clone_section(paths, None, None)
    assert section["codeowners"] is None
    assert section["workflows"] == ["a.yaml", "z.yml"]
    assert {name for name, there in section["catalog_files"].items() if there} == {
        "README.md", ".github/dependabot.yml",
    }
    assert set(section["catalog_files"]) == set(snap.CATALOG_FILES)
    assert snap.clone_section(["CODEOWNERS"], "CODEOWNERS", "* @a\n")["codeowners"] == {
        "path": "CODEOWNERS", "lines": 1, "owners": ["@a"],
    }


# Summary


def summarize(protection_state="no", rules_state="no", levels=None, **sections) -> dict:
    return snap.summarize(
        sections, protection_state=protection_state, rules_state=rules_state, levels=levels
    )


@pytest.mark.parametrize(
    ("protection", "rules", "protected"),
    [
        ("yes", "no", True), ("no", "yes", True), ("yes", "unknown", True),
        ("unknown", "yes", True), ("no", "no", False), ("no", "unknown", None),
        ("unknown", "no", None), ("unknown", "unknown", None),
    ],
)
def test_sum_2_protected(protection, rules, protected):
    summary = summarize(protection, rules)
    assert summary["protected"] is protected
    assert (summary["required_reviews"] is None) == ("unknown" in (protection, rules))
    assert (summary["enforce_admins"] is None) == (protection == "unknown")


def test_sum_3_required_reviews_is_the_higher_one():
    protection = {
        "required_pull_request_reviews": {"required_approving_review_count": 1},
        "enforce_admins": {"enabled": True},
    }
    rules = [
        {"type": "pull_request", "parameters": {"required_approving_review_count": 2}},
        {"type": "other", "parameters": {"required_approving_review_count": 9}},
        {"type": "pull_request"},
    ]
    both = summarize("yes", "yes", protection=protection, rules=rules)
    assert (both["required_reviews"], both["enforce_admins"]) == (2, True)
    assert summarize("yes", "no", protection=protection, rules=[])["required_reviews"] == 1
    assert summarize("yes", "no", protection={}, rules=[])["required_reviews"] == 0
    # A value kept from an earlier snapshot says nothing about now.
    assert summarize("unknown", "yes", protection=protection, rules=rules)[
        "required_reviews"
    ] is None


def test_sum_1_other_fields():
    levels = {"admin_teams": ["a"], "maintain_teams": [], "push_teams": ["p"]}
    clone = {"codeowners": {"path": "CODEOWNERS"}, "workflows": ["a.yml", "b.yml"]}
    summary = summarize(
        levels=levels, clone=clone, repository={"topics": ["t"], "archived": True}
    )
    assert summary == {
        "protected": False, "required_reviews": 0, "enforce_admins": False, **levels,
        "has_codeowners": True, "workflow_count": 2, "topics": ["t"], "archived": True,
    }
    assert summarize(clone={**clone, "codeowners": None})["has_codeowners"] is False
    unknown = summarize()
    for name in ("admin_teams", "maintain_teams", "push_teams", "has_codeowners",
                 "workflow_count"):
        assert unknown[name] is None


# Changes


def state(*, topics=(), protected=True, reviews=0, teams=(), archived=False, branch="main",
          codeowners=True, errors=None) -> dict:
    return {
        "snapshot": {"errors": errors or {}},
        "repository": {"topics": topics and list(topics), "archived": archived,
                       "default_branch": branch},
        "teams": [{"slug": s, "name": s, "permission": p} for s, p in teams],
        "summary": {"protected": protected, "required_reviews": reviews,
                    "has_codeowners": codeowners},
    }


def test_chg_2_every_item_in_order():
    old = state(topics=["a", "z"], reviews=1, teams=[("web", "push"), ("gone", "pull")])
    new = state(
        topics=["a", "payments"], protected=False, reviews=0, archived=True, branch="trunk",
        teams=[("web", "admin"), ("qa", "triage")], codeowners=False,
    )
    assert snap.diff_snapshots(old, new) == [
        "topic added: payments", "topic removed: z", "protection removed",
        "required reviews: 1 -> 0", "team removed: gone", "team added: qa (triage)",
        "team permission: web push -> admin", "archived: false -> true",
        "default branch: main -> trunk", "CODEOWNERS removed",
    ]
    back = snap.diff_snapshots(new, old)
    assert "protection added" in back and "CODEOWNERS added" in back
    assert "archived: true -> false" in back
    assert snap.changed_line("acme/api", ["a: 1", "b"]) == "changed acme/api: a: 1; b"


def test_chg_1_first_snapshot_and_equal_snapshots_give_nothing():
    assert snap.diff_snapshots(None, state()) == []
    assert snap.diff_snapshots(state(), state()) == []


def test_chg_3_null_and_unread_values_are_not_compared():
    full = state(topics=["a"], reviews=2, teams=[("web", "push")])
    empty = {"snapshot": {}, "repository": {}, "teams": None, "summary": {}}
    assert snap.diff_snapshots(full, empty) == snap.diff_snapshots(empty, full) == []
    unread = state(topics=["a"], reviews=2, errors={"teams": "x"})
    assert snap.diff_snapshots(full, unread) == snap.diff_snapshots(unread, full) == []


# State, index, lines


def head(age_days: float, tier: str = "core") -> dict:
    return {"snapshot": {"taken": utc_iso(NOW - timedelta(days=age_days)), "tier": tier}}


@pytest.mark.parametrize(
    ("snapshot", "tier", "expected"),
    [
        (None, "core", "missing"),
        ({}, "core", "missing"),
        ({"snapshot": {"taken": "yesterday"}}, "core", "missing"),
        ([], "core", "missing"),
        (head(1), "core", "fresh"),
        (head(7), "core", "fresh"),
        (head(7.001), "core", "stale"),
        (head(1), "full", "stale"),
        (head(1, "full"), "full", "fresh"),
        (head(1, "full"), "core", "fresh"),
    ],
)
def test_meta_2_snapshot_state(snapshot, tier, expected):
    assert snap.snapshot_state(snapshot, now=NOW, tier=tier, max_age_days=7) == expected


def test_idx_2_index_entry_and_meta_8_line():
    snapshot = {
        "snapshot": {"taken": "T", "tier": "core", "requests": 4,
                     "errors": {"protection": "not protected (404)"}},
        "summary": {"protected": False, "has_codeowners": True, "admin_teams": ["web"]},
    }
    assert snap.index_entry(snapshot) == {
        "taken": "T", "tier": "core", "requests": 4, "error_count": 1, "protected": False,
        "has_codeowners": True, "admin_teams": ["web"],
    }
    assert snap.snapshot_line("acme/web", snapshot) == (
        "metadata acme/web: 4 requests; protection not protected (404)"
    )
    snapshot["snapshot"]["errors"] = {}
    assert snap.snapshot_line("acme/web", snapshot) == "metadata acme/web: 4 requests"


def test_bud_5_estimates():
    assert (snap.estimate("core"), snap.estimate("full")) == (4, 11)

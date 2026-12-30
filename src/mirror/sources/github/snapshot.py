"""The shape of a metadata snapshot: sections, summary, changes (SNAP, SUM, CHG, SEC).

Pure functions: no I/O, no clock, no runner.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from mirror.core.timeutil import parse_utc

CORE_ESTIMATE = 4
FULL_ESTIMATE = 11
CATALOG_FILES = (
    "catalog-info.yaml",
    "catalog-info.yml",
    ".github/dependabot.yml",
    "renovate.json",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "README.md",
)
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")

_REPOSITORY_FIELDS = (
    "full_name",
    "description",
    "visibility",
    "private",
    "archived",
    "disabled",
    "fork",
    "is_template",
    "default_branch",
    "language",
    "created_at",
    "updated_at",
    "pushed_at",
    "size",
    "forks_count",
    "stargazers_count",
    "open_issues_count",
    "has_issues",
    "has_wiki",
    "has_pages",
    "has_discussions",
    "has_projects",
    "allow_merge_commit",
    "allow_squash_merge",
    "allow_rebase_merge",
    "allow_auto_merge",
    "delete_branch_on_merge",
    "allow_update_branch",
    "squash_merge_commit_title",
    "squash_merge_commit_message",
    "merge_commit_title",
    "merge_commit_message",
    "web_commit_signoff_required",
    "security_and_analysis",
)
_WORKFLOWS_FOLDER = ".github/workflows/"
_REDACTED = "<redacted>"


def estimate(tier: str) -> int:
    """The requests one repository is expected to cost (BUD-5)."""
    return FULL_ESTIMATE if tier == "full" else CORE_ESTIMATE


# Sections


def repository_section(obj: Mapping[str, Any]) -> dict[str, Any]:
    """An allowlist: anything else GitHub returns, such as temp_clone_token, is left out."""
    section = {name: obj.get(name) for name in _REPOSITORY_FIELDS}
    topics = obj.get("topics")
    section["topics"] = None if topics is None else sorted(topics)
    section["license"] = (obj.get("license") or {}).get("spdx_id")
    section["parent"] = (obj.get("parent") or {}).get("full_name")
    section["template_repository"] = (obj.get("template_repository") or {}).get("full_name")
    return section


def strip_urls(value: Any) -> Any:
    """Drop the keys `url` and `*_url` at every depth (SNAP-5)."""
    if isinstance(value, Mapping):
        return {
            key: strip_urls(item)
            for key, item in value.items()
            if key != "url" and not key.endswith("_url")
        }
    if isinstance(value, list):
        return [strip_urls(item) for item in value]
    return value


def rules_section(rules: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in rule.items() if key != "_links"} for rule in rules]


def teams_section(teams: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    section = [
        {
            "slug": team["slug"],
            "name": team.get("name"),
            "permission": team.get("role_name") or team.get("permission"),
        }
        for team in teams
    ]
    return sorted(section, key=lambda team: team["slug"])


def team_levels(teams: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """Team slugs by level, from the permission flags, so custom roles count too (SNAP-8)."""
    levels: dict[str, list[str]] = {"admin_teams": [], "maintain_teams": [], "push_teams": []}
    for team in teams:
        flags = team.get("permissions") or {}
        for level in ("admin", "maintain", "push"):
            if flags.get(level) is True:
                levels[f"{level}_teams"].append(team["slug"])
                break
    return {name: sorted(slugs) for name, slugs in levels.items()}


def redact_webhook_url(url: str | None) -> str:
    """Remove everything of a webhook URL that may be a secret (SEC-3)."""
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises ValueError for an invalid port
    except ValueError:
        return ""
    if not parts.scheme or not parts.hostname:
        return ""
    host = parts.netloc.rpartition("@")[2]
    path = "/".join(_redact_segment(segment) for segment in parts.path.split("/"))
    return f"{parts.scheme}://{host}{path}"


def _redact_segment(segment: str) -> str:
    has_digit = any(char.isdigit() for char in segment)
    secret = len(segment) >= 16 or (len(segment) >= 6 and has_digit)
    return _REDACTED if secret else segment


def webhooks_section(hooks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    section = [
        {
            "id": hook["id"],
            "name": hook.get("name"),
            "active": hook.get("active"),
            "events": sorted(hook.get("events") or []),
            "url": redact_webhook_url((hook.get("config") or {}).get("url")),
        }
        for hook in hooks
    ]
    return sorted(section, key=lambda hook: hook["id"])


def collaborators_section(users: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    section = [{"login": user["login"], "role_name": user.get("role_name")} for user in users]
    return sorted(section, key=lambda user: user["login"])


def codeowners_errors_section(answer: Mapping[str, Any]) -> dict[str, Any]:
    errors = [
        {name: error.get(name) for name in ("path", "line", "kind", "message")}
        for error in answer.get("errors") or []
    ]
    return {"count": len(errors), "errors": errors}


def parse_codeowners(text: str) -> tuple[int, list[str]]:
    """The number of rule lines and the distinct owners (SNAP-12)."""
    count = 0
    owners: set[str] = set()
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        count += 1
        tokens = line.partition(" #")[0].split()
        owners.update(token for token in tokens[1:] if "@" in token)
    return count, sorted(owners)


def find_codeowners(paths: Sequence[str]) -> str | None:
    present = set(paths)
    return next((path for path in CODEOWNERS_PATHS if path in present), None)


def clone_section(
    paths: Sequence[str], codeowners_path: str | None, codeowners_text: str | None
) -> dict[str, Any]:
    codeowners = None
    if codeowners_path is not None:
        lines, owners = parse_codeowners(codeowners_text or "")
        codeowners = {"path": codeowners_path, "lines": lines, "owners": owners}
    workflows = [
        path.removeprefix(_WORKFLOWS_FOLDER)
        for path in paths
        if path.startswith(_WORKFLOWS_FOLDER) and path.endswith((".yml", ".yaml"))
    ]
    present = {path.lower() for path in paths}
    return {
        "codeowners": codeowners,
        "workflows": sorted(name for name in workflows if "/" not in name),
        "catalog_files": {name: name.lower() in present for name in CATALOG_FILES},
    }


# Summary


def summarize(
    snapshot: Mapping[str, Any],
    *,
    protection_state: str,
    rules_state: str,
    levels: Mapping[str, list[str]] | None,
) -> dict[str, Any]:
    """States are "yes", "no" or "unknown"; levels is None when teams could not be read."""
    states = (protection_state, rules_state)
    protection = (snapshot.get("protection") or {}) if protection_state == "yes" else {}
    repository = snapshot.get("repository") or {}
    clone = snapshot.get("clone")

    protected: bool | None = None
    if "yes" in states:
        protected = True
    elif states == ("no", "no"):
        protected = False

    enforce_admins: bool | None = None
    if protection_state != "unknown":
        enforce_admins = bool((protection.get("enforce_admins") or {}).get("enabled"))

    required_reviews: int | None = None
    if "unknown" not in states:
        required_reviews = max(
            _review_count(protection.get("required_pull_request_reviews")),
            *(
                _review_count(rule.get("parameters"))
                for rule in snapshot.get("rules") or []
                if rule.get("type") == "pull_request"
            ),
            0,
        )

    return {
        "protected": protected,
        "required_reviews": required_reviews,
        "enforce_admins": enforce_admins,
        **{
            name: None if levels is None else levels[name]
            for name in ("admin_teams", "maintain_teams", "push_teams")
        },
        "has_codeowners": clone.get("codeowners") is not None if clone else None,
        "workflow_count": len(clone.get("workflows") or []) if clone else None,
        "topics": repository.get("topics"),
        "archived": repository.get("archived"),
    }


def _review_count(settings: Mapping[str, Any] | None) -> int:
    return (settings or {}).get("required_approving_review_count") or 0


# Changes


def diff_snapshots(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> list[str]:
    """The change items of CHG-2. A value that is null on either side is not compared."""
    if old is None:
        return []
    items: list[str] = []

    before, after = _pair(old, new, "repository", "topics")
    if before is not None and after is not None:
        for topic in sorted(set(before) ^ set(after)):
            items.append(f"topic {'added' if topic in after else 'removed'}: {topic}")

    items += _flag_change("protection", *_pair(old, new, "summary", "protected"))
    items += _value_change("required reviews", *_pair(old, new, "summary", "required_reviews"))
    items += _team_changes(old, new)
    before, after = _pair(old, new, "repository", "archived")
    items += _value_change("archived", _true_false(before), _true_false(after))
    items += _value_change("default branch", *_pair(old, new, "repository", "default_branch"))
    items += _flag_change("CODEOWNERS", *_pair(old, new, "summary", "has_codeowners"))
    return items


def _pair(
    old: Mapping[str, Any], new: Mapping[str, Any], section: str, field: str
) -> tuple[Any, Any]:
    return (old.get(section) or {}).get(field), (new.get(section) or {}).get(field)


def _flag_change(label: str, before: bool | None, after: bool | None) -> list[str]:
    if before is None or after is None or before == after:
        return []
    return [f"{label} {'added' if after else 'removed'}"]


def _value_change(label: str, before: Any, after: Any) -> list[str]:
    if before is None or after is None or before == after:
        return []
    return [f"{label}: {before} -> {after}"]


def _true_false(value: bool | None) -> str | None:
    return None if value is None else str(bool(value)).lower()


def _team_changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    for snapshot in (old, new):
        if snapshot.get("teams") is None or "teams" in _errors(snapshot):
            return []
    before = {team["slug"]: team["permission"] for team in old["teams"]}
    after = {team["slug"]: team["permission"] for team in new["teams"]}
    items = []
    for slug in sorted(before.keys() | after.keys()):
        if slug not in before:
            items.append(f"team added: {slug} ({after[slug]})")
        elif slug not in after:
            items.append(f"team removed: {slug}")
        elif before[slug] != after[slug]:
            items.append(f"team permission: {slug} {before[slug]} -> {after[slug]}")
    return items


def changed_line(key: str, items: Sequence[str]) -> str:
    return f"changed {key}: {'; '.join(items)}"


# Index, state, output


def _errors(snapshot: Mapping[str, Any]) -> Mapping[str, str]:
    return (snapshot.get("snapshot") or {}).get("errors") or {}


def index_entry(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    head = snapshot.get("snapshot") or {}
    summary = snapshot.get("summary") or {}
    return {
        "taken": head.get("taken"),
        "tier": head.get("tier"),
        "requests": head.get("requests"),
        "error_count": len(_errors(snapshot)),
        "protected": summary.get("protected"),
        "has_codeowners": summary.get("has_codeowners"),
        "admin_teams": summary.get("admin_teams"),
    }


def snapshot_taken(snapshot: Any) -> datetime | None:
    """When the snapshot was taken; None when it is not a usable snapshot."""
    head = snapshot.get("snapshot") if isinstance(snapshot, Mapping) else None
    taken = head.get("taken") if isinstance(head, Mapping) else None
    try:
        return parse_utc(taken)
    except (TypeError, ValueError):
        return None


def snapshot_state(
    snapshot: Mapping[str, Any] | None, *, now: datetime, tier: str, max_age_days: float
) -> str:
    """ "missing", "stale" or "fresh" (META-2)."""
    taken = snapshot_taken(snapshot)
    if snapshot is None or taken is None:
        return "missing"
    if (now - taken).total_seconds() > max_age_days * 86400:
        return "stale"
    if tier == "full" and snapshot["snapshot"].get("tier") != "full":
        return "stale"
    return "fresh"


def snapshot_line(key: str, snapshot: Mapping[str, Any]) -> str:
    line = f"metadata {key}: {snapshot['snapshot']['requests']} requests"
    errors = _errors(snapshot)
    if errors:
        line += "; " + ", ".join(f"{section} {note}" for section, note in sorted(errors.items()))
    return line

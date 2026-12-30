"""Which repositories must be mirrored (SCOPE), and what a sync would do about it (PLAN)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from mirror.core.timeutil import format_size_kib, parse_utc
from mirror.sources.github.api import (
    GitHub,
    GitHubError,
    InvalidRepoError,
    RepoInfo,
    list_org_repos,
    lookup_repo,
)
from mirror.sources.github.config import GitHubConfig, OrgConfig
from mirror.sources.github.manifest import Entry, Manifest, has_clone
from mirror.sources.github.types import key_matches

ACTIONS = ("clone", "fetch", "up_to_date", "skip_large", "retire", "drop")

GUARD_MAX_RETIREMENTS = 20
GUARD_PERCENT = 10


@dataclass(frozen=True)
class ScopeRepo:
    alias: str
    info: RepoInfo
    large: bool

    @property
    def key(self) -> str:
        return f"{self.alias}/{self.info.name}"


@dataclass
class OrgScope:
    alias: str
    org: str
    mode: str
    readable: bool = True
    error: str | None = None
    repos: dict[str, ScopeRepo] = field(default_factory=dict)  # by lower-case name
    listing: dict[str, RepoInfo] = field(default_factory=dict)  # by lower-case name
    not_on_github: list[tuple[str, str]] = field(default_factory=list)  # (name, note or "")
    renamed: list[tuple[str, str]] = field(default_factory=list)  # (asked, answered)
    invalid: dict[str, str] = field(default_factory=dict)  # lower-case name -> note (GH-8)
    public_only: bool = False  # the listing holds only the public repositories (SCOPE-1)


def resolve_org(github: GitHub, org: OrgConfig, *, size_cap_mb: int) -> OrgScope:
    """The scope of one org (SCOPE-6). A failed read makes the org unreadable (SCOPE-8)."""
    scope = OrgScope(org.alias, org.github, org.mode)
    try:
        found = _find_repos(github, org, scope)
    except GitHubError as exc:
        return OrgScope(org.alias, org.github, org.mode, readable=False, error=exc.note)
    excluded = _lower(org.exclude)
    allowed = _lower(org.allow_large)
    for name, info in sorted(found.items()):
        if name not in excluded:
            large = info.size_kb > size_cap_mb * 1024 and name not in allowed
            scope.repos[name] = ScopeRepo(org.alias, info, large)
    return scope


def _find_repos(github: GitHub, org: OrgConfig, scope: OrgScope) -> dict[str, RepoInfo]:
    """The base set plus `include`; fills the scope's other fields."""
    found: dict[str, RepoInfo] = {}
    if org.mode == "all-non-archived":
        answer = list_org_repos(github, org.github)
        scope.listing = {repo.name.lower(): repo for repo in answer.repos}
        scope.invalid = {exc.name.lower(): exc.note for exc in answer.invalid}
        scope.public_only = answer.public_only
        found = {
            name: repo
            for name, repo in scope.listing.items()
            if not repo.archived and (org.include_forks or not repo.fork)
        }
    asked_names: dict[str, str] = {}
    for name in org.include:
        asked_names.setdefault(name.lower(), name)
    for asked in asked_names.values():
        info = scope.listing.get(asked.lower())
        if info is None:
            try:
                info = lookup_repo(github, org.github, asked)
            except InvalidRepoError as exc:
                scope.invalid[asked.lower()] = exc.note
                continue
            if info is None:
                scope.not_on_github.append((asked, ""))
                continue
            if info.owner.lower() != org.github.lower():
                scope.not_on_github.append((asked, f"moved to {info.full_name}"))
                continue
            if info.name != asked:
                scope.renamed.append((asked, info.name))
        found[info.name.lower()] = info
    scope.not_on_github.sort(key=lambda pair: pair[0].lower())
    scope.renamed.sort(key=lambda pair: pair[0].lower())
    return found


def resolve_scope(
    github: GitHub, config: GitHubConfig, *, org: str | None = None
) -> dict[str, OrgScope]:
    return {
        alias: resolve_org(github, org_config, size_cap_mb=config.size_cap_mb)
        for alias, org_config in config.orgs.items()
        if org is None or alias == org
    }


def out_of_scope_reason(entry: Entry, config: GitHubConfig, scope: OrgScope | None) -> str:
    """Why the repository of a manifest entry is not to be mirrored (SCOPE-9)."""
    org = next((o for o in config.orgs.values() if o.alias.lower() == entry.alias.lower()), None)
    if org is None or scope is None:
        return "org removed from config"
    name = entry.name.lower()
    if name in scope.repos:
        # In scope but set aside. Checked first: an archived repository or a fork can be in scope
        # through `include`, and then that is not the reason.
        return "over size cap"
    if name in _lower(org.exclude):
        return "excluded"
    if org.mode == "explicit":
        return "not on GitHub" if name in _lower(org.include) else "not in include list"
    listed = scope.listing.get(name)
    if listed is None:
        return "not on GitHub"
    return "archived" if listed.archived else "fork (include_forks = false)"


def _lower(names: Iterable[str]) -> set[str]:
    return {name.lower() for name in names}


@dataclass(frozen=True)
class PlanItem:
    key: str
    alias: str
    name: str
    action: str
    reason: str = ""
    info: RepoInfo | None = None


@dataclass
class OrgPlan:
    alias: str
    scope: OrgScope | None
    items: list[PlanItem]
    retire_count: int
    entry_count: int
    guard_tripped: bool


@dataclass
class Plan:
    orgs: dict[str, OrgPlan]

    def items(self, action: str | None = None) -> list[PlanItem]:
        """Ordered by alias, then by name, both case-insensitively (PLAN-4)."""
        return sorted(
            (
                item
                for org in self.orgs.values()
                for item in org.items
                if action is None or item.action == action
            ),
            key=_item_order,
        )

    def operations(
        self, *, force_retire: bool = False, only: str | None = None, limit: int | None = None
    ) -> list[PlanItem]:
        """The selected retirements, clones and fetches (SYNC-3)."""
        held_back = {
            item.key
            for org in self.orgs.values()
            if org.guard_tripped and not force_retire
            for item in org.items
            if item.action == "retire"
        }
        selected = [
            item
            for item in self.items()
            if item.action in ("retire", "clone", "fetch")
            and item.key not in held_back
            and (only is None or key_matches(only, item.key))
        ]
        return selected if limit is None else selected[:limit]

    def keys_in_scope(self) -> list[str]:
        in_scope = ("clone", "fetch", "up_to_date", "skip_large")
        return [item.key for item in self.items() if item.action in in_scope]


def _item_order(item: PlanItem) -> tuple[str, str]:
    return item.alias.lower(), item.name.lower()


def needs_fetch(entry: Entry, info: RepoInfo) -> bool:
    """FETCH-1."""
    last_fetch = _time(entry.last_fetch)
    if last_fetch is None:
        return True
    pushed_at = _time(info.pushed_at)
    return (
        (pushed_at is not None and pushed_at > last_fetch)
        or info.default_branch != entry.default_branch
        or entry.last_status in ("failed", "dirty", "diverged")
    )


def _time(text: str | None) -> datetime | None:
    try:
        return parse_utc(text)
    except ValueError:
        return None


def guard_trips(retire_count: int, entry_count: int) -> bool:
    """RET-5, in integers so that exactly 10% does not trip."""
    return (
        retire_count > GUARD_MAX_RETIREMENTS
        or retire_count * 100 > GUARD_PERCENT * entry_count
    )


def build_plan(
    config: GitHubConfig,
    manifest: Manifest,
    scopes: Mapping[str, OrgScope],
    *,
    org: str | None = None,
) -> Plan:
    """Compare the scope with the manifest. With `org`, only that alias is considered."""
    orgs: dict[str, OrgPlan] = {}
    for alias, scope in scopes.items():
        if org is None or alias == org:
            items = _org_items(config, manifest, scope) if scope.readable else []
            orgs[alias] = _org_plan(alias, scope, items, manifest)
    if org is None:
        configured = _lower(config.orgs)
        for alias in manifest.aliases():
            if alias.lower() not in configured:
                items = _items_out_of_scope(config, manifest, alias, None)
                if items:
                    orgs[alias] = _org_plan(alias, None, items, manifest)
    return Plan({alias: orgs[alias] for alias in sorted(orgs, key=str.lower)})


def _org_plan(
    alias: str, scope: OrgScope | None, items: list[PlanItem], manifest: Manifest
) -> OrgPlan:
    retire_count = sum(item.action == "retire" for item in items)
    entry_count = len(manifest.entries(alias=alias, include_retired=False))
    return OrgPlan(
        alias=alias,
        scope=scope,
        items=sorted(items, key=_item_order),
        retire_count=retire_count,
        entry_count=entry_count,
        guard_tripped=guard_trips(retire_count, entry_count),
    )


def _org_items(config: GitHubConfig, manifest: Manifest, scope: OrgScope) -> list[PlanItem]:
    items = _items_out_of_scope(config, manifest, scope.alias, scope)
    for repo in scope.repos.values():
        entry = manifest.get(repo.key)
        cloned = has_clone(entry, config.layout)
        if repo.large:
            if cloned:
                continue  # retired, see _items_out_of_scope
            action = "skip_large"
        elif not cloned or entry is None:
            action = "clone"
        else:
            action = "fetch" if needs_fetch(entry, repo.info) else "up_to_date"
        items.append(
            PlanItem(
                key=repo.key if entry is None else entry.key,
                alias=scope.alias,
                name=repo.info.name if entry is None else entry.name,
                action=action,
                info=repo.info,
            )
        )
    return items


def _items_out_of_scope(
    config: GitHubConfig, manifest: Manifest, alias: str, scope: OrgScope | None
) -> list[PlanItem]:
    """The retire and drop items of one alias."""
    items = []
    for entry in manifest.entries(alias=alias, include_retired=False):
        name = entry.name.lower()
        repo = scope.repos.get(name) if scope else None
        cloned = has_clone(entry, config.layout)
        if repo is not None and not (repo.large and cloned):
            continue
        if scope and repo is None and name in scope.invalid:
            continue  # GitHub's answer about it was unusable, which is no reason to retire it
        listed = repo.info if repo else scope.listing.get(name) if scope else None
        reason = out_of_scope_reason(entry, config, scope) if cloned else ""
        action = "retire" if cloned else "drop"
        items.append(PlanItem(entry.key, alias, entry.name, action, reason, listed))
    return items


def render_plan(
    plan: Plan,
    config: GitHubConfig,
    *,
    verbose: bool,
    github_requests: int,
    metadata_line: str,
) -> list[str]:
    """PLAN-6."""
    lines: list[str] = []
    for org in plan.orgs.values():
        lines += _render_org(org, config, verbose)
    clones = plan.items("clone")
    lines.append(
        f"Totals: to clone {len(clones)}{_total_size(clones)}, "
        f"to fetch {len(plan.items('fetch'))}, "
        f"up to date {len(plan.items('up_to_date'))}, "
        f"skipped_large {len(plan.items('skip_large'))}, "
        f"to retire {len(plan.items('retire'))}"
    )
    lines.append(f"GitHub requests: {github_requests}")
    lines.append(metadata_line)
    return lines


def _render_org(org: OrgPlan, config: GitHubConfig, verbose: bool) -> list[str]:
    by_action: dict[str, list[PlanItem]] = {action: [] for action in ACTIONS}
    for item in org.items:
        by_action[item.action].append(item)
    scope = org.scope
    lines: list[str] = []

    def block(title: str, names: Iterable[str], extra: str = "") -> None:
        names = list(names)
        if names:
            lines.append(f"  {title}: {len(names)}{extra}")
            lines.extend(f"    {name}" for name in names)

    if scope is None:
        lines.append(f"{org.alias} (removed from config)")
    else:
        head = f"{org.alias} (github {scope.org}, {scope.mode})"
        if not scope.readable:
            return [f"{head}: unreadable: {scope.error}"]
        lines.append(f"{head}: {len(scope.repos)} in scope")
        if scope.public_only:
            lines.append(
                f"  note: {scope.org} is another user's account; only its public repositories "
                "are visible"
            )
        for title, action in (
            ("to clone", "clone"),
            ("to fetch", "fetch"),
            ("up to date", "up_to_date"),
        ):
            items = by_action[action]
            size = _total_size(items) if action == "clone" else ""
            lines.append(f"  {title}: {len(items)}{size}")
            if verbose:
                sized = action == "clone"
                lines += [f"    {_name_and_size(i) if sized else i.name}" for i in items]
        block("skipped_large", map(_name_and_size, by_action["skip_large"]))
    block("to retire", (f"{item.name} ({item.reason})" for item in by_action["retire"]))
    if org.guard_tripped:
        lines.append(
            f"    mass-retirement guard: {org.retire_count} retirements would be held back "
            f"({guard_limit(org)}); sync --force-retire performs them"
        )
    block("to drop", (item.name for item in by_action["drop"]))
    if scope is not None:
        block(
            "not on GitHub",
            (f"{name} ({note})" if note else name for name, note in scope.not_on_github),
        )
        block("renamed", (f"{asked} -> {answered}" for asked, answered in scope.renamed))
        block("failed", scope.invalid.values())
    return lines


def guard_limit(org: OrgPlan) -> str:
    return f"limit: {GUARD_MAX_RETIREMENTS}, or {GUARD_PERCENT}% of {org.entry_count} entries"


def _size_kb(item: PlanItem) -> int:
    return item.info.size_kb if item.info else 0


def _name_and_size(item: PlanItem) -> str:
    return f"{item.name} {format_size_kib(_size_kb(item))}"


def _total_size(items: list[PlanItem]) -> str:
    return f" ({format_size_kib(sum(map(_size_kb, items)))})" if items else ""

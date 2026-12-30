"""The metadata refresh: due snapshots, request budget, index and run records (META, BUD, IDX).

The calling thread starts repositories, writes files and prints; the worker threads only read
from GitHub and from the clones.
"""

from __future__ import annotations

import signal
import threading
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mirror.core.context import Context
from mirror.core.errors import EXIT_FAILED, EXIT_OK, MirrorError, UsageError
from mirror.core.jsonio import read_json_or, write_json_atomic
from mirror.core.lock import RunLock
from mirror.core.progress import Reporter, metadata_progress_line
from mirror.core.progressfile import ProgressFile
from mirror.core.runner import Result, git_env, quote_command, redact_urls
from mirror.core.timeutil import utc_iso
from mirror.sources.github import snapshot as snap
from mirror.sources.github.api import ApiResponse, GitHub, error_note
from mirror.sources.github.config import GitHubConfig
from mirror.sources.github.layout import Layout
from mirror.sources.github.manifest import Entry, Manifest, has_clone
from mirror.sources.github.types import MetadataOptions, MetadataResult, key_matches, split_key

RATE_LIMIT_FLOOR = 600
MAX_CHANGES = 200
COUNT_NAMES = ("refreshed", "skipped_fresh", "skipped_budget", "failed", "not_cloned")

_GIT_TIMEOUT_SECONDS = 120.0
_TICK_SECONDS = 1.0
_NOT_CLONED = "not cloned"
_NO_DEFAULT_BRANCH = "no default branch"
_VARIABLE_NAMES = "[.variables[].name]"  # values never leave gh (SEC-2)
_VARIABLES_PAGE_SIZE = 30  # the most GitHub returns for this list; others allow 100 (GH-5)
_MALFORMED = (AttributeError, KeyError, TypeError, ValueError)

# 404 answers that state a fact about the repository instead of failing (ERR-3).
_PROTECTION_FACTS = {
    "Branch not protected": "not protected (404)",
    "Branch not found": "branch not found (404)",
}


# Reading one repository


class _Stopped(Exception):
    """A rate-limit answer arrived, here or in another thread (BUD-7)."""


class _Reads(GitHub):
    """The reads of one repository: counted on their own, and ended once `stop` is set.

    Paging is inherited and goes through `get`, so every page is counted and can be stopped.
    """

    def __init__(
        self,
        github: GitHub,
        stop: threading.Event,
        on_rate_limit: Callable[[str], None] = lambda message: None,
    ) -> None:
        self._github = github
        self._stop = stop
        self._on_rate_limit = on_rate_limit
        self._made = 0  # written by one worker, read by the thread that keeps the budget
        self.failure: str | None = None  # why the repository object could not be read

    @property
    def requests(self) -> int:
        return self._made

    def get(self, path: str, *, jq: str | None = None) -> ApiResponse:
        if self._stop.is_set():
            raise _Stopped
        self._made += 1
        response = self._github.get(path, jq=jq)
        if response.rate_limited:
            self._on_rate_limit(response.message)
            self._stop.set()
            raise _Stopped
        return response


def take_snapshot(
    ctx: Context,
    github: GitHub,
    layout: Layout,
    entry: Entry,
    *,
    tier: str,
    previous: Mapping[str, Any] | None,
    org_has_properties: bool,
    taken: datetime,
    stop: threading.Event,
) -> dict[str, Any] | None:
    """One repository. None when the repository object could not be read (ERR-5) or a rate-limit
    answer arrived (then `stop` is set)."""
    reads = github if isinstance(github, _Reads) else _Reads(github, stop)
    try:
        return _read_repository(
            ctx, reads, layout, entry, tier, previous or {}, org_has_properties, taken, stop
        )
    except _Stopped:
        return None


def _read_repository(
    ctx: Context,
    reads: _Reads,
    layout: Layout,
    entry: Entry,
    tier: str,
    previous: Mapping[str, Any],
    org_has_properties: bool,
    taken: datetime,
    stop: threading.Event,
) -> dict[str, Any] | None:
    base = f"repos/{quote(entry.org, safe='')}/{quote(entry.name, safe='')}"
    response = reads.get(base)
    if not response.ok:
        reads.failure = error_note(response)
        return None
    try:
        repository = snap.repository_section(response.data)
    except _MALFORMED:
        reads.failure = "unexpected answer: not a repository"
        return None

    errors: dict[str, str] = {}

    def section(
        name: str, response: ApiResponse, build: Callable[[Any], Any], old: Any
    ) -> tuple[Any, bool]:
        """The new value, or the old one and an error note (ERR-1)."""
        if response.ok:
            try:
                return build(response.data), True
            except _MALFORMED:
                errors[name] = "unexpected answer"
        else:
            errors[name] = error_note(response)
        return old, False

    result: dict[str, Any] = {"schema_version": 1, "repository": repository}
    protection_state = rules_state = "unknown"
    branch = repository["default_branch"] or entry.default_branch
    if branch:
        branch_path = quote(branch, safe="")
        response = reads.get(f"{base}/branches/{branch_path}/protection")
        fact = _PROTECTION_FACTS.get(response.message) if response.status == 404 else None
        if fact is not None:
            result["protection"], protection_state = None, "no"
            errors["protection"] = fact
        else:
            result["protection"], read = section(
                "protection", response, _protection, previous.get("protection")
            )
            protection_state = "yes" if read else "unknown"
        result["rules"], read = section(
            "rules",
            reads.get_pages(f"{base}/rules/branches/{branch_path}"),
            snap.rules_section,
            previous.get("rules"),
        )
        if read:
            rules_state = "yes" if result["rules"] else "no"
    else:
        for name in ("protection", "rules"):
            result[name] = previous.get(name)
            errors[name] = _NO_DEFAULT_BRANCH

    built, read = section(
        "teams",
        reads.get_pages(f"{base}/teams"),
        lambda teams: (snap.teams_section(teams), snap.team_levels(teams)),
        (previous.get("teams"), None),
    )
    result["teams"], levels = built

    if tier == "full":
        _read_full_sections(reads, base, section, result, errors, previous, org_has_properties)

    if stop.is_set():
        raise _Stopped
    if has_clone(entry, layout):
        clone, note = _read_clone(ctx, layout.clone_path(entry.alias, entry.name))
        result["clone"] = previous.get("clone") if note else clone
        if note:
            errors["clone"] = note
    else:
        errors["clone"] = _NOT_CLONED

    result["summary"] = snap.summarize(
        result, protection_state=protection_state, rules_state=rules_state, levels=levels
    )
    result["snapshot"] = {
        "taken": utc_iso(taken),
        "tier": tier,
        "requests": reads.requests,
        "errors": errors,
    }
    if stop.is_set():
        raise _Stopped
    return result


def _read_full_sections(
    reads: _Reads,
    base: str,
    section: Callable[[str, ApiResponse, Callable[[Any], Any], Any], tuple[Any, bool]],
    result: dict[str, Any],
    errors: dict[str, str],
    previous: Mapping[str, Any],
    org_has_properties: bool,
) -> None:
    old_actions = previous.get("actions") or {}
    permissions, _ = section(
        "actions.permissions",
        reads.get(f"{base}/actions/permissions"),
        lambda data: snap.strip_urls(_typed(data, dict)),
        old_actions.get("permissions"),
    )
    variables, _ = section(
        "actions.variables",
        reads.get_pages(
            f"{base}/actions/variables", jq=_VARIABLE_NAMES, page_size=_VARIABLES_PAGE_SIZE
        ),
        lambda names: sorted(_typed(name, str) for name in names),
        old_actions.get("variables"),
    )
    result["actions"] = {"permissions": permissions, "variables": variables}
    result["environments"], _ = section(
        "environments",
        reads.get_pages(f"{base}/environments", items="environments"),
        lambda found: sorted(environment["name"] for environment in found),
        previous.get("environments"),
    )
    result["collaborators"], _ = section(
        "collaborators",
        reads.get_pages(f"{base}/collaborators?affiliation=direct"),
        snap.collaborators_section,
        previous.get("collaborators"),
    )
    result["webhooks"], _ = section(
        "webhooks",
        reads.get_pages(f"{base}/hooks"),
        snap.webhooks_section,
        previous.get("webhooks"),
    )
    if org_has_properties:
        result["custom_properties"], _ = section(
            "custom_properties",
            reads.get(f"{base}/properties/values"),
            lambda data: _typed(data, list),
            previous.get("custom_properties"),
        )
    response = reads.get(f"{base}/codeowners/errors")
    if response.status == 404:
        result["codeowners_errors"] = None
        errors["codeowners_errors"] = "no CODEOWNERS file (404)"
    else:
        result["codeowners_errors"], _ = section(
            "codeowners_errors",
            response,
            snap.codeowners_errors_section,
            previous.get("codeowners_errors"),
        )


def _typed(value: Any, kind: type) -> Any:
    if not isinstance(value, kind):
        raise TypeError(f"expected {kind.__name__}")
    return value


def _protection(data: Any) -> Any:
    return snap.strip_urls(_typed(data, dict))


def _read_clone(ctx: Context, path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """The clone section, or None and the error note (SNAP-12, SNAP-13)."""

    def git(*args: str) -> Result:
        return ctx.runner.run(
            ["git", "-C", str(path), *args], env=git_env(ctx), timeout=_GIT_TIMEOUT_SECONDS
        )

    listing = git("ls-tree", "-r", "--name-only", "HEAD")
    if not listing.ok:
        return None, _unreadable(listing)
    paths = [line for line in listing.stdout.split("\n") if line]
    codeowners_path = snap.find_codeowners(paths)
    text = None
    if codeowners_path is not None:
        shown = git("show", f"HEAD:{codeowners_path}")
        if not shown.ok:
            return None, _unreadable(shown)
        text = shown.stdout
    return snap.clone_section(paths, codeowners_path, text), None


def _unreadable(result: Result) -> str:
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    return f"unreadable: {redact_urls(lines[-1]) if lines else f'git exited {result.returncode}'}"


class _OrgProperties:
    """Whether an org defines custom properties: read once, by its first repository (SNAP-14)."""

    def __init__(self, reads: _Reads, org: str) -> None:
        self._reads = reads
        self._path = f"orgs/{quote(org, safe='')}/properties/schema"
        self._lock = threading.Lock()
        self._defined: bool | None = None

    def defined(self) -> bool:
        with self._lock:
            if self._defined is None:
                response = self._reads.get(self._path)
                self._defined = isinstance(response.data, list) and bool(response.data)
            return self._defined


# One run


@dataclass(frozen=True)
class _Job:
    """A due snapshot."""

    entry: Entry
    previous: dict[str, Any] | None


class _RateLimitUnreadable(Exception):
    pass


class _Refresh:
    """One metadata run. Only the workers' reads happen outside the calling thread."""

    def __init__(
        self,
        ctx: Context,
        config: GitHubConfig,
        manifest: Manifest,
        github: GitHub,
        options: MetadataOptions,
        *,
        progress: ProgressFile,
        cancel: threading.Event,
        reporter: Reporter,
    ) -> None:
        self.ctx = ctx
        self.layout = config.layout
        self.manifest = manifest
        self.github = github
        self.options = options
        self.progress = progress
        self.cancel = cancel
        self.reporter = reporter

        self.requests_before = github.requests
        self.counts = dict.fromkeys(COUNT_NAMES, 0)
        self.failures: list[dict[str, str]] = []
        self.changes: list[dict[str, Any]] = []
        self.stopped: str | None = None
        self.request_limit: int | None = None
        self.rate_limit_remaining: int | None = None
        self.rate_limit_message: str | None = None
        self.stop = threading.Event()  # set by a rate-limit answer in any thread
        self.message_lock = threading.Lock()
        self.index_updates: dict[str, Mapping[str, Any]] = {}
        self.org_properties: dict[str, _OrgProperties] = {}

        aliases = {alias.lower() for alias in config.orgs}
        self.candidates = [
            entry
            for entry in manifest.entries(alias=options.org, include_retired=False)
            if entry.alias.lower() in aliases
            and (options.only is None or key_matches(options.only, entry.key))
        ]

    @property
    def spent(self) -> int:
        return self.github.requests - self.requests_before

    def run(self) -> None:
        due = self._due_jobs()
        self.counts["skipped_fresh"] = len(self.candidates) - len(due)
        self.progress.set_phase("metadata", total=len(due))
        self._repair_index()
        if not due:
            return
        try:
            if self.cancel.is_set():
                self.stopped = "interrupted"
                return
            self._read_rate_limit()
            self._refresh(due)
        except _Stopped:
            pass
        except _RateLimitUnreadable as exc:
            self.stopped = f"rate limit could not be read: {exc}"
        finally:
            handled = self.counts["refreshed"] + self.counts["failed"]
            self.counts["skipped_budget"] = len(due) - handled
            if self.rate_limit_message is not None:
                self.stopped = f"rate limit: {self.rate_limit_message}"

    def _due_jobs(self) -> list[_Job]:
        """The due snapshots in the order of META-4."""
        now = self.ctx.clock.now()
        missing: list[_Job] = []
        dated: list[tuple[datetime, _Job]] = []
        for entry in self.candidates:  # sorted by key
            path = self.layout.snapshot_path(entry.alias, entry.name)
            snapshot = read_json_or(path, None)
            taken = snap.snapshot_taken(snapshot)
            if taken is None:
                missing.append(_Job(entry, None))
                continue
            self.index_updates[entry.key] = snap.index_entry(snapshot)
            state = snap.snapshot_state(
                snapshot, now=now, tier=self.options.tier, max_age_days=self.options.max_age_days
            )
            if self.options.force or state != "fresh":
                dated.append((taken, _Job(entry, snapshot)))
        dated.sort(key=lambda pair: pair[0])  # stable: ties stay in key order
        return missing + [job for _, job in dated]

    def _repair_index(self) -> None:
        """Without this, a retired repository would stay in the index until the next refresh."""
        existing = _indexed(self.layout)
        if _index_repositories(self.layout, self.manifest, self.index_updates) != existing:
            self._write_index()

    def _write_index(self) -> None:
        rebuild_index(self.layout, self.manifest, self.index_updates, self.ctx.clock.now())

    def _note_rate_limit(self, message: str) -> None:
        with self.message_lock:
            if self.rate_limit_message is None:
                self.rate_limit_message = message

    def _reads(self) -> _Reads:
        return _Reads(self.github, self.stop, self._note_rate_limit)

    def _read_rate_limit(self) -> None:
        response = self._reads().get("rate_limit")
        if not response.ok:
            raise _RateLimitUnreadable(error_note(response))
        try:
            remaining = _typed(response.data["resources"]["core"]["remaining"], int)
        except _MALFORMED:
            raise _RateLimitUnreadable("unexpected answer") from None
        self.rate_limit_remaining = remaining
        self.request_limit = min(self.options.budget, remaining - RATE_LIMIT_FLOOR)

    def _refresh(self, due: Sequence[_Job]) -> None:
        assert self.request_limit is not None
        limit = self.options.limit
        waiting = deque(due if limit is None else due[:limit])
        if len(waiting) < len(due):
            self.stopped = "limit"  # unless something else ends the run first
        self.reporter.set_requests(self.spent, self.request_limit)
        self.reporter.start(len(due))
        running: dict[Future[dict[str, Any] | None], tuple[_Job, _Reads]] = {}
        settled = self.spent  # requests of ended work, the rate_limit and the schema reads
        estimate = snap.estimate(self.options.tier)

        with ThreadPoolExecutor(self.options.workers, thread_name_prefix="metadata") as pool:
            try:
                while True:
                    while (
                        waiting
                        and len(running) < self.options.workers
                        and not self.cancel.is_set()
                        and not self.stop.is_set()
                    ):
                        committed = settled + sum(
                            max(estimate, reads.requests) for _, reads in running.values()
                        )
                        if committed + estimate > self.request_limit:
                            self.stopped = "budget"
                            waiting.clear()
                            break
                        job = waiting.popleft()
                        settled += self._expect_schema_read(job.entry)
                        reads = self._reads()
                        self.reporter.begin(job.entry.key)
                        self.progress.update(current=job.entry.key)
                        running[pool.submit(self._read, job, reads)] = (job, reads)
                    if not running:
                        break
                    ended, _ = wait(running, timeout=_TICK_SECONDS, return_when=FIRST_COMPLETED)
                    for future in ended:
                        job, reads = running.pop(future)
                        settled += reads.requests
                        self._end(job, reads, future.result())
                    self._tick()
            except BaseException:
                self.stop.set()  # so that leaving the pool does not wait for whole snapshots
                raise
        if self.cancel.is_set():
            self.stopped = "interrupted"

    def _expect_schema_read(self, entry: Entry) -> int:
        """The schema requests that starting this repository adds: 1 for the first of its org."""
        org = entry.org.lower()
        if self.options.tier != "full" or org in self.org_properties:
            return 0
        self.org_properties[org] = _OrgProperties(self._reads(), entry.org)
        return 1

    def _read(self, job: _Job, reads: _Reads) -> dict[str, Any] | None:
        """Runs in a worker thread."""
        taken = self.ctx.clock.now()
        try:
            has_properties = (
                self.options.tier == "full"
                and self.org_properties[job.entry.org.lower()].defined()
            )
        except _Stopped:
            return None
        return take_snapshot(
            self.ctx,
            reads,
            self.layout,
            job.entry,
            tier=self.options.tier,
            previous=job.previous,
            org_has_properties=has_properties,
            taken=taken,
            stop=self.stop,
        )

    def _end(self, job: _Job, reads: _Reads, snapshot: dict[str, Any] | None) -> None:
        key = job.entry.key
        self.reporter.set_requests(self.spent, self.request_limit or 0)
        if snapshot is not None:
            path = self.layout.snapshot_path(job.entry.alias, job.entry.name)
            write_json_atomic(path, snapshot)
            self.index_updates[key] = snap.index_entry(snapshot)
            self._write_index()
            self.counts["refreshed"] += 1
            if snapshot["snapshot"]["errors"].get("clone") == _NOT_CLONED:
                self.counts["not_cloned"] += 1
            self.reporter.line(snap.snapshot_line(key, snapshot))
            items = snap.diff_snapshots(job.previous, snapshot)
            if items:
                self.changes.append({"name": key, "items": items})
                if self.options.diff:
                    self.reporter.always(snap.changed_line(key, items))
            self.reporter.end()
        elif reads.failure is not None:
            self.counts["failed"] += 1
            self.failures.append({"name": key, "message": reads.failure})
            self.reporter.line(f"failed metadata {key}: {reads.failure}")
            self.reporter.end(failed=True)
        # Otherwise a rate limit ended it: it counts as skipped_budget.

    def _tick(self) -> None:
        self.reporter.set_requests(self.spent, self.request_limit or 0)
        self.reporter.tick()
        self.progress.update(
            done=self.counts["refreshed"] + self.counts["failed"],
            failed=self.counts["failed"],
            github_requests=self.github.requests,
        )

    @property
    def exit_status(self) -> int:
        stopped_early = self.stopped not in (None, "budget", "limit")
        return EXIT_FAILED if self.counts["failed"] or stopped_early else EXIT_OK

    def all_failures(self) -> list[dict[str, str]]:
        failures = sorted(self.failures, key=lambda failure: failure["name"].lower())
        if self.rate_limit_message is not None:
            failures.append({"name": "rate limit", "message": self.rate_limit_message})
        return failures


def run_metadata(
    ctx: Context,
    config: GitHubConfig,
    manifest: Manifest,
    github: GitHub,
    options: MetadataOptions,
    *,
    progress: ProgressFile,
    cancel: threading.Event,
) -> MetadataResult:
    """One metadata run, up to and including its run record. The caller holds the lock, owns
    `progress` and prints the summary line."""
    started, start_seconds = ctx.clock.now(), ctx.clock.monotonic()
    reporter = Reporter(ctx, formatter=metadata_progress_line, quiet=options.quiet)
    refresh = _Refresh(
        ctx, config, manifest, github, options, progress=progress, cancel=cancel, reporter=reporter
    )
    with _commands_only_trace(ctx, options, reporter.line):
        try:
            refresh.run()
        finally:
            _clear_progress_line(ctx, options)
    progress.update(github_requests=github.requests)

    result = MetadataResult(
        counts=refresh.counts,
        github_requests=refresh.spent,
        request_limit=refresh.request_limit,
        failures=refresh.all_failures(),
        stopped=refresh.stopped,
        record_path=config.layout.new_run_record_path(started, kind="metadata"),
        exit_status=refresh.exit_status,
    )
    changes = sorted(refresh.changes, key=lambda change: change["name"].lower())
    assert result.record_path is not None
    write_json_atomic(
        result.record_path,
        {
            "schema_version": 1,
            "id": result.record_path.stem,
            "kind": "metadata",
            "trigger": options.trigger,
            "started": utc_iso(started),
            "finished": utc_iso(ctx.clock.now()),
            "duration_seconds": round(ctx.clock.monotonic() - start_seconds, 1),
            "exit_status": result.exit_status,
            "counts": result.counts,
            "github_requests": result.github_requests,
            "request_limit": result.request_limit,
            "rate_limit_remaining": refresh.rate_limit_remaining,
            "failures": result.failures,
            "changes": changes[:MAX_CHANGES],
            "changes_omitted": max(0, len(changes) - MAX_CHANGES),
            "stopped": result.stopped,
            "options": {
                "org": options.org,
                "only": options.only,
                "limit": options.limit,
                "tier": options.tier,
                "max_age_days": options.max_age_days,
                "budget": options.budget,
                "workers": options.workers,
                "force": options.force,
                "diff": options.diff,
            },
        },
    )
    return result


@contextmanager
def _commands_only_trace(
    ctx: Context, options: MetadataOptions, emit: Callable[[str], None]
) -> Iterator[None]:
    """Show commands and exit codes, never output (META-10, SEC-4).

    The hook of a verbose sync prints git output, so any installed hook is replaced for the time
    of the metadata run.
    """
    installed = ctx.runner.trace

    def trace(result: Result, cwd: Path | None) -> None:
        emit(f"$ {quote_command(result.args)}\nexit {result.returncode}")

    if options.verbose or installed is not None:
        ctx.runner.trace = trace
    try:
        yield
    finally:
        ctx.runner.trace = installed


def _clear_progress_line(ctx: Context, options: MetadataOptions) -> None:
    # Reporter clears its line only together with printing a summary, which is the caller's here.
    if ctx.stdout.isatty() and not options.quiet:
        ctx.stdout.write("\r\x1b[K")
        ctx.stdout.flush()


# The command


def metadata_command(ctx: Context, config: GitHubConfig, options: MetadataOptions) -> int:
    """`mirror github metadata` (META-6). Raises MirrorError for exit-2 cases."""
    org = options.org
    if org is not None and org.lower() not in {alias.lower() for alias in config.orgs}:
        raise UsageError(f"unknown org alias: {org}")
    layout = config.layout
    with _commands_only_trace(ctx, options, ctx.out):
        github = GitHub(ctx)
        github.check_auth()
        try:
            layout.ensure()
        except OSError as exc:
            raise MirrorError(f"cannot create {layout.state_dir}: {exc.strerror}") from exc
        cancel = threading.Event()
        with (
            RunLock(layout.lock_path, kind="metadata", label="mirror github", ctx=ctx),
            _cancel_on_signals(cancel),
        ):
            progress = ProgressFile(layout.progress_path, kind="metadata", ctx=ctx)
            try:
                progress.start(phase="metadata")
                manifest = Manifest.load(layout.manifest_path, warn=ctx.warn)
                if options.only is not None and not any(
                    key_matches(options.only, entry.key) for entry in manifest.entries(alias=org)
                ):
                    raise UsageError(f"no repository matches --only {options.only}")
                start_seconds = ctx.clock.monotonic()
                result = run_metadata(
                    ctx, config, manifest, github, options, progress=progress, cancel=cancel
                )
                ctx.out(metadata_summary_line(result, ctx.clock.monotonic() - start_seconds))
            finally:
                progress.close()
    return result.exit_status


@contextmanager
def _cancel_on_signals(cancel: threading.Event) -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    signals = (signal.SIGINT, signal.SIGTERM)
    before = {number: signal.getsignal(number) for number in signals}
    try:
        for number in signals:
            signal.signal(number, lambda *_: cancel.set())
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def metadata_summary_line(result: MetadataResult, duration_seconds: float) -> str:
    counts = ", ".join(
        f"{name} {result.counts[name]}" for name in COUNT_NAMES if result.counts.get(name)
    )
    of_limit = "" if result.request_limit is None else f" of {result.request_limit}"
    stopped = "" if result.stopped is None else f"; stopped: {result.stopped}"
    return (
        f"metadata done in {duration_seconds:.1f} s: {counts or 'nothing to do'}; "
        f"GitHub requests {result.github_requests}{of_limit}{stopped}; "
        f"run record {result.record_path}"
    )


# Index


def _indexed(layout: Layout) -> dict[str, Any]:
    index = read_json_or(layout.index_path, None)
    repositories = index.get("repositories") if isinstance(index, dict) else None
    return repositories if isinstance(repositories, dict) else {}


def _index_repositories(
    layout: Layout, manifest: Manifest, updates: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    existing = _indexed(layout)
    repositories: dict[str, Any] = {}
    for entry in manifest.entries(include_retired=False):
        key, path = entry.key, layout.snapshot_path(entry.alias, entry.name)
        if key in updates:
            repositories[key] = dict(updates[key])
        elif not path.is_file():
            continue
        elif key in existing:
            repositories[key] = existing[key]
        else:
            snapshot = read_json_or(path, None)
            if snap.snapshot_taken(snapshot) is not None:
                repositories[key] = snap.index_entry(snapshot)
    return repositories


def rebuild_index(
    layout: Layout,
    manifest: Manifest,
    updates: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> None:
    """Rewrite index.json (IDX-3). `updates` maps keys to index entries that replace what the
    file holds; for the other keys the file, or else the snapshot, is used."""
    write_json_atomic(
        layout.index_path,
        {
            "schema_version": 1,
            "updated_at": utc_iso(now),
            "repositories": _index_repositories(layout, manifest, updates),
        },
    )


# The plan's estimate


def plan_line(ctx: Context, config: GitHubConfig, keys: Sequence[str]) -> str:
    """The last line of the plan (PLAN-7, BUD-9). Reads snapshot files only."""
    settings = config.metadata
    if not settings.enabled:
        return "Metadata: not part of sync ([metadata] enabled = false)"
    now = ctx.clock.now()
    counts = {"missing": 0, "stale": 0, "fresh": 0}
    for key in keys:
        snapshot = read_json_or(config.layout.snapshot_path(*split_key(key)), None)
        state = snap.snapshot_state(
            snapshot, now=now, tier=settings.tier, max_age_days=settings.max_age_days
        )
        counts[state] += 1
    due = counts["missing"] + counts["stale"]
    cost = snap.estimate(settings.tier)
    refreshed = min(due, (settings.budget - 1) // cost)
    requests = 1 + refreshed * cost if refreshed else 0
    days = settings.max_age_days
    days = int(days) if float(days).is_integer() else days
    line = (
        f"Metadata ({settings.tier} tier, max age {days} days, budget {settings.budget} requests): "
        f"{due} of {len(keys)} snapshots due ({counts['missing']} missing, "
        f"{counts['stale']} stale, {counts['fresh']} fresh); "
        f"a run would refresh {refreshed} with about {requests} GitHub requests"
    )
    later = due - refreshed
    return f"{line}, and {later} in later runs" if later else line

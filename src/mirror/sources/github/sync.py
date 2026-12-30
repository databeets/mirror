"""`mirror github plan` and `mirror github sync` (PLAN-5, SYNC, RET, OUT, RUN)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from mirror.core.context import Context
from mirror.core.errors import EXIT_FAILED, EXIT_OK, MirrorError, UsageError
from mirror.core.jsonio import write_json_atomic
from mirror.core.lock import RunLock
from mirror.core.progress import Reporter, sync_progress_line
from mirror.core.progressfile import ProgressFile
from mirror.core.runner import (
    RC_NOT_FOUND,
    RC_TIMEOUT,
    Result,
    TraceHook,
    git_env,
    quote_command,
    redact_urls,
)
from mirror.core.timeutil import format_size_kib, utc_iso, utc_stamp
from mirror.sources.github.api import ApiResponse, GitHub, RepoInfo, check_git
from mirror.sources.github.config import GitHubConfig
from mirror.sources.github.layout import Layout
from mirror.sources.github.manifest import Entry, Manifest
from mirror.sources.github.scope import (
    Plan,
    PlanItem,
    build_plan,
    guard_limit,
    render_plan,
    resolve_scope,
)
from mirror.sources.github.types import (
    MetadataOptions,
    MetadataPlanLine,
    MetadataResult,
    MetadataStep,
    key_matches,
)

TRANSFER_TIMEOUT = 3600.0  # git commands that may download objects
GIT_TIMEOUT = 120.0  # every other git command
MAX_ERROR_LENGTH = 300

COUNTS = (
    "cloned",
    "fetched",
    "up_to_date",
    "dirty",
    "diverged",
    "failed",
    "skipped_large",
    "retired",
    "pending",
)
METADATA_COUNTS = ("refreshed", "skipped_fresh", "skipped_budget", "failed")

_CLONE_ARGS = {
    "blobless": ["--filter=blob:none"],
    "shallow": ["--depth", "1", "--no-single-branch"],
    "full": [],
}
_REFSPEC = "+refs/heads/*:refs/remotes/origin/*"
_REMOTE = re.compile(
    r"(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)"
    r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SyncOptions:
    org: str | None = None
    limit: int | None = None
    only: str | None = None
    dry_run: bool = False
    force_retire: bool = False
    no_metadata: bool = False
    quiet: bool = False
    verbose: bool = False


# --- one repository -------------------------------------------------------------------------


def parse_remote(url: str) -> tuple[str, str] | None:
    """(owner, name) in lower case for the URL forms of SYNC-15."""
    match = _REMOTE.fullmatch(url.strip())
    return (match[1].lower(), match[2].lower()) if match else None


def _git(ctx: Context, path: Path, *args: str, timeout: float = GIT_TIMEOUT) -> Result:
    return ctx.runner.run(["git", "-C", str(path), *args], env=git_env(ctx), timeout=timeout)


def _git_error(result: Result) -> str:
    """SYNC-23."""
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    if not lines:
        return f"git exited {result.returncode}"
    # git's own verdict line when there is one: its advice after it ("Please make sure ...") says less.
    verdicts = [line for line in lines if line.startswith(("fatal:", "error:"))]
    return redact_urls(verdicts[-1] if verdicts else lines[-1])[:MAX_ERROR_LENGTH]


def _os_error(exc: OSError) -> str:
    return (exc.strerror or str(exc))[:MAX_ERROR_LENGTH]


def _is_work_tree(path: Path) -> bool:
    """Whether the folder is a git clone itself.

    Without this check git would look for a repository in the parent folders, and could change
    one that the root happens to lie in.
    """
    return (path / ".git").exists()


def detect_clone_mode(ctx: Context, path: Path) -> str:
    if _git(ctx, path, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        return "shallow"
    partial = _git(ctx, path, "config", "--get", "remote.origin.partialclonefilter")
    return "blobless" if partial.stdout.strip() == "blob:none" else "full"


def clone_repo(ctx: Context, config: GitHubConfig, entry: Entry, info: RepoInfo) -> str:
    """Clone, or adopt what is already there. Updates `entry`.

    Returns "cloned", "adopted", "dirty", "diverged" or "failed".
    """
    started = utc_iso(ctx.clock.now())
    path = config.layout.clone_path(entry.alias, entry.name)
    # From here on the entry is about the clone being made, not about an earlier, retired or
    # vanished one (MAN-7).
    entry.path = f"{entry.alias}/{entry.name}"
    entry.cloned_at = None
    entry.retired_at = None
    if os.path.lexists(path):
        return _adopt(ctx, config.layout, entry, info, path, started)

    tmp = config.layout.tmp_clone_path(entry.alias, entry.name)
    url = info.ssh_url if config.transport == "ssh" else info.clone_url
    try:
        _remove_tmp(config.layout, tmp)
        tmp.parent.mkdir(parents=True, exist_ok=True)
        result = ctx.runner.run(
            ["git", "clone", *_CLONE_ARGS[config.clone], url, str(tmp)],
            env=git_env(ctx),
            timeout=TRANSFER_TIMEOUT,
        )
        if result.ok:
            result = _ensure_refspec(ctx, tmp)
        if not result.ok:
            _remove_tmp(config.layout, tmp)
            return _end(entry, "failed", _git_error(result))
        path.parent.mkdir(parents=True, exist_ok=True)
        os.rename(tmp, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            _remove_tmp(config.layout, tmp)
        return _end(entry, "failed", _os_error(exc))
    entry.clone_mode = config.clone
    entry.cloned_at = entry.last_fetch = started
    entry.default_branch = info.default_branch
    return _end(entry, "cloned")


def _adopt(
    ctx: Context, layout: Layout, entry: Entry, info: RepoInfo, path: Path, started: str
) -> str:
    """SYNC-15 to SYNC-17."""
    remote = None
    if _is_work_tree(path):
        answer = _git(ctx, path, "remote", "get-url", "origin")
        remote = parse_remote(answer.stdout) if answer.ok else None
    if remote != (info.owner.lower(), info.name.lower()):
        message = f"path exists and is not a clone of {info.owner}/{info.name}"
        return _end(entry, "failed", message)
    entry.clone_mode = detect_clone_mode(ctx, path)
    entry.cloned_at = started
    outcome = fetch_repo(ctx, layout, entry, info)
    if outcome != "fetched":
        return outcome
    entry.last_status = "cloned"
    return "adopted"


def _ensure_refspec(ctx: Context, path: Path) -> Result:
    """Make fetches bring every branch (SYNC-19).

    A clone made with `--depth 1` alone, or by some git versions from an empty repository, would
    never see a new default branch.
    """
    known = _git(ctx, path, "config", "--get-all", "remote.origin.fetch")
    if _REFSPEC in known.stdout.splitlines():
        return known
    return _git(ctx, path, "config", "--replace-all", "remote.origin.fetch", _REFSPEC)


def _remove_tmp(layout: Layout, path: Path) -> None:
    """Remove a temporary clone. Refuses anything outside `<root>/.github/tmp/` (SYNC-13)."""
    tmp_dir = layout.state_dir.resolve() / layout.tmp_dir.name
    # The parent is resolved, not the path: a link in its place is removed, not followed.
    if path.name in ("", "..") or tmp_dir not in (path.parent.resolve() / path.name).parents:
        raise OSError(f"refusing to remove {path}: it is not inside {tmp_dir}")
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _end(entry: Entry, status: str, error: str = "") -> str:
    entry.last_status = status
    entry.last_error = error
    return status


# Files the operating system leaves behind in any folder that is looked at (macOS Finder). Untracked
# or ignored, they say nothing about the clone and do not make it dirty (SYNC-20).
NOISE_NAMES = frozenset({".DS_Store"})
# One NUL-ended entry per path, every untracked file on its own line, an ignored folder as one entry.
STATUS_ARGS = ("status", "--porcelain=v1", "-z", "--ignored=matching", "--untracked-files=all")
_LS_TREE_CHUNK = 200


def parse_status(text: str) -> list[tuple[str, str]]:
    """The `(XY, path)` entries of `git status --porcelain=v1 -z` output.

    A renamed or copied entry is followed by its old path as a field of its own, which is not an
    entry. Paths come unquoted in this format, whatever characters they hold.
    """
    entries: list[tuple[str, str]] = []
    fields = text.split("\0")
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if len(field) < 4 or field[2] != " ":
            continue  # the empty field after the last NUL, or nothing this format writes
        code, path = field[:2], field[3:]
        if "R" in code or "C" in code:
            index += 1
        entries.append((code, path))
    return entries


def is_noise(code: str, path: str) -> bool:
    """An untracked or ignored file whose name is exactly one of NOISE_NAMES, in any folder."""
    return code in ("??", "!!") and not path.endswith("/") and path.rsplit("/", 1)[-1] in NOISE_NAMES


def _tracked_upstream(ctx: Context, path: Path, upstream: str, names: list[str]) -> list[str] | Result:
    """Those of `names` that `upstream` holds as files, or the failed git result."""
    found: list[str] = []
    for start in range(0, len(names), _LS_TREE_CHUNK):
        chunk = names[start : start + _LS_TREE_CHUNK]
        listed = _git(ctx, path, "ls-tree", "-r", "-z", "--name-only", upstream, "--", *chunk)
        if not listed.ok:
            return listed
        wanted = set(chunk)
        found.extend(name for name in listed.stdout.split("\0") if name in wanted)
    return found


def fetch_repo(ctx: Context, layout: Layout, entry: Entry, info: RepoInfo) -> str:
    """Bring a clone up to date (SYNC-20). Updates `entry`.

    Returns "fetched", "dirty", "diverged" or "failed".
    """
    started = utc_iso(ctx.clock.now())
    path = layout.clone_path(entry.alias, entry.name)
    branch = info.default_branch
    upstream = f"refs/remotes/origin/{branch}"

    def failed(result: Result) -> str:
        return _end(entry, "failed", _git_error(result))

    def fetched() -> str:
        entry.last_fetch = started
        entry.default_branch = branch
        return _end(entry, "fetched")

    if not _is_work_tree(path):
        return _end(entry, "failed", "the folder is not a git clone")
    # Ignored files count: a fast-forward overwrites them without a word when upstream adds a
    # file of that name. The last option overrides a `status.showUntrackedFiles = no`.
    status = _git(ctx, path, *STATUS_ARGS)
    if not status.ok:
        return failed(status)
    entries = parse_status(status.stdout)
    noise = [name for code, name in entries if is_noise(code, name)]
    changed = len(entries) - len(noise)
    if changed:
        return _end(entry, "dirty", f"{changed} changed, untracked or ignored paths")

    refspec = _ensure_refspec(ctx, path)
    if not refspec.ok:
        return failed(refspec)
    fetch = _git(ctx, path, "fetch", "--prune", "origin", timeout=TRANSFER_TIMEOUT)
    if not fetch.ok:
        return failed(fetch)
    known = _git(ctx, path, "rev-parse", "--verify", "--quiet", upstream)
    if known.returncode in (RC_TIMEOUT, RC_NOT_FOUND):
        return failed(known)
    if not known.ok:
        branches = _git(ctx, path, "for-each-ref", "--count=1", "refs/remotes/origin/")
        if not branches.ok:
            return failed(branches)
        if not branches.stdout.strip():
            return fetched()  # an empty repository
        message = f"origin has no branch {branch}, which GitHub names as the default branch"
        return _end(entry, "failed", message)

    if noise:
        # The one way a noise file could still be written over: upstream has a file at that very path.
        clash = _tracked_upstream(ctx, path, upstream, noise)
        if isinstance(clash, Result):
            return failed(clash)
        if clash:
            shown = clash[0] if len(clash) == 1 else f"{clash[0]} and {len(clash) - 1} more"
            return _end(entry, "dirty", f"origin/{branch} has a file where a local {shown} lies")

    current = _git(ctx, path, "symbolic-ref", "--short", "-q", "HEAD")
    if not current.ok or current.stdout.strip() != branch:
        # `--` and the full command keep git from taking the branch for a path of that name.
        local = _git(ctx, path, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        if local.returncode in (RC_TIMEOUT, RC_NOT_FOUND):
            return failed(local)
        target = [branch] if local.ok else ["-b", branch, "--track", f"origin/{branch}"]
        checkout = _git(ctx, path, "checkout", *target, "--", timeout=TRANSFER_TIMEOUT)
        if not checkout.ok:
            return failed(checkout)
    if _git(ctx, path, "rev-parse", "--verify", "--quiet", "HEAD").ok:
        ancestor = _git(ctx, path, "merge-base", "--is-ancestor", "HEAD", upstream)
        if ancestor.returncode == 1:
            return _end(entry, "diverged", f"{branch} cannot fast-forward to origin/{branch}")
        if not ancestor.ok:
            return failed(ancestor)
    merge = _git(ctx, path, "merge", "--ff-only", upstream, timeout=TRANSFER_TIMEOUT)
    return fetched() if merge.ok else failed(merge)


def retire_repo(ctx: Context, layout: Layout, entry: Entry, reason: str) -> str:
    """Move a clone into `_retired/` (RET-1 to RET-3). Updates `entry`.

    Returns "retired" or "failed". The manifest has no field for `reason`; the caller prints it.
    """
    now = ctx.clock.now()
    target = layout.retired_path(entry.alias, entry.name)
    if os.path.lexists(target):
        target = target.with_name(f"{entry.name}.{utc_stamp(now)}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(layout.clone_path(entry.alias, entry.name), target)
    except OSError as exc:
        return _end(entry, "failed", _os_error(exc))
    entry.path = target.relative_to(layout.root).as_posix()
    entry.retired_at = utc_iso(now)
    return _end(entry, "retired")


# --- output ---------------------------------------------------------------------------------


def command_trace(write: Callable[[str], None], *, git_output: bool) -> TraceHook:
    """The hook behind `--verbose`. Shows no output of `gh` (OUT-7, SEC-4) and no credentials
    in URLs (SEC-6)."""

    def trace(result: Result, cwd: Path | None) -> None:
        lines = [f"$ {quote_command(result.args)}"]
        if git_output and result.args[0] == "git":
            output = [*result.stdout.splitlines(), *result.stderr.splitlines()]
            lines += [f"    {redact_urls(line)}" for line in output]
        lines.append(f"exit {result.returncode}")
        write("\n".join(lines))  # in one piece: commands of several threads end together

    return trace


def nonzero_counts(counts: Mapping[str, int], order: tuple[str, ...]) -> str:
    parts = [f"{name} {counts[name]}" for name in order if counts.get(name)]
    return ", ".join(parts) or "nothing to do"


def sync_summary_line(record: Mapping[str, Any], record_path: Path | None) -> str:
    """OUT-8."""
    verb = "interrupted after" if record["interrupted"] else "done in"
    requests = f"GitHub requests {record['github_requests']}"
    parts = [f"sync {verb} {record['duration_seconds']:.1f} s: "
             f"{nonzero_counts(record['counts'], COUNTS)}"]
    metadata = record["metadata"]
    if metadata is None:
        parts.append(requests)
    else:
        parts.append(f"{requests} (metadata {metadata['github_requests']})")
        parts.append(f"metadata: {nonzero_counts(metadata, METADATA_COUNTS)}")
    if record_path is not None:
        parts.append(f"run record {record_path}")
    return "; ".join(parts)


def _outcome_line(item: PlanItem, outcome: str, entry: Entry) -> str:
    """OUT-1."""
    if outcome == "failed":
        return f"failed {item.action} {item.key}: {entry.last_error}"
    if outcome in ("dirty", "diverged"):
        return f"{outcome} {item.key}: {entry.last_error}; left untouched"
    if outcome == "retired":
        return f"retire {item.key} ({item.reason})"
    verb = {"cloned": "clone", "adopted": "adopt", "fetched": "fetch"}[outcome]
    return f"{verb} {item.key}"


# --- plan and dry run -----------------------------------------------------------------------


def run_plan(
    ctx: Context,
    config: GitHubConfig,
    *,
    org: str | None,
    verbose: bool,
    metadata_line: MetadataPlanLine,
) -> int:
    github = GitHub(ctx)
    github.check_auth()
    _warn_about_roster(ctx.warn, config)
    manifest = Manifest.load(config.layout.manifest_path, warn=ctx.warn)
    plan = build_plan(config, manifest, resolve_scope(github, config, org=org), org=org)
    for line in render_plan(
        plan,
        config,
        verbose=verbose,
        github_requests=github.requests,
        metadata_line=metadata_line(ctx, config, plan.keys_in_scope()),
    ):
        ctx.out(line)
    return EXIT_FAILED if _org_failures(plan) else EXIT_OK


def _dry_run(ctx: Context, config: GitHubConfig, options: SyncOptions, github: GitHub) -> int:
    """SYNC-4."""
    reporter = Reporter(ctx, formatter=sync_progress_line, quiet=options.quiet)
    _warn_about_roster(reporter.warn, config)
    manifest = Manifest.load(config.layout.manifest_path, warn=reporter.warn)
    scopes = resolve_scope(github, config, org=options.org)
    plan = build_plan(config, manifest, scopes, org=options.org)
    org_failures = _report_org_failures(reporter, plan)
    _check_only(plan, options.only)
    operations = _select(plan, options)
    for item in operations:
        reason = f" ({item.reason})" if item.action == "retire" else ""
        reporter.line(f"would {item.action} {item.key}{reason}")
    _warn_about_guard(reporter, plan, options)
    reporter.finish(f"dry run: {len(operations)} operations; GitHub requests {github.requests}")
    return EXIT_FAILED if org_failures else EXIT_OK


def _warn_about_roster(warn: Callable[[str], None], config: GitHubConfig) -> None:
    if config.roster_path:
        warn("[roster] path is set but rosters are not supported yet; ignored")


def _org_failures(plan: Plan) -> list[tuple[str, str]]:
    """(alias, message) of each org that could not be read (SCOPE-8) and of each repository
    skipped because of its name (GH-8)."""
    failures = []
    for org in plan.orgs.values():
        if org.scope is not None:
            if not org.scope.readable:
                failures.append((org.alias, org.scope.error or ""))
            failures += [(org.alias, note) for note in org.scope.invalid.values()]
    return failures


def _report_org_failures(reporter: Reporter, plan: Plan) -> list[tuple[str, str]]:
    failures = _org_failures(plan)
    for alias, message in failures:
        reporter.line(f"failed org {alias}: {message}")
    return failures


def _check_only(plan: Plan, only: str | None) -> None:
    """CLI-7."""
    if only is not None and not any(key_matches(only, item.key) for item in plan.items()):
        raise UsageError(f"no repository matches --only {only}")


def _select(plan: Plan, options: SyncOptions) -> list[PlanItem]:
    return plan.operations(
        force_retire=options.force_retire, only=options.only, limit=options.limit
    )


def _warn_about_guard(reporter: Reporter, plan: Plan, options: SyncOptions) -> dict[str, int]:
    """RET-6. Returns the number of retirements held back, by alias."""
    if options.force_retire:
        return {}
    held_back = {}
    for org in plan.orgs.values():
        if org.guard_tripped:
            held_back[org.alias] = org.retire_count
            # An alias that left the config is no longer a valid value of --org (CLI-6).
            narrowed = f" --org {org.alias}" if org.scope is not None else ""
            reporter.warn(
                f"{org.alias}: {org.retire_count} retirements held back by the mass-retirement "
                f"guard ({guard_limit(org)}). A short GitHub listing is the usual cause: check "
                '"gh auth status" and the token\'s SSO authorisation. Run "mirror github plan'
                f'{narrowed}" to see them and "mirror github sync --force-retire" if they '
                "are intended."
            )
    return held_back


# --- sync -----------------------------------------------------------------------------------


def run_sync(
    ctx: Context,
    config: GitHubConfig,
    options: SyncOptions,
    *,
    metadata_step: MetadataStep | None,
) -> int:
    github = _SyncGitHub(ctx)
    github.check_auth()
    check_git(ctx)
    if options.dry_run:
        return _dry_run(ctx, config, options, github)
    layout = config.layout
    try:
        layout.ensure()
    except OSError as exc:
        raise MirrorError(f"cannot create {layout.state_dir}: {_os_error(exc)}") from exc
    lock = RunLock(layout.lock_path, kind="sync", label="mirror github", ctx=ctx)
    trace = ctx.runner.trace
    with lock, _cancel_on_signals() as cancel:
        progress = ProgressFile(layout.progress_path, kind="sync", ctx=ctx)
        try:
            progress.start(phase="scope")
            return _Sync(ctx, config, options, github, progress, cancel).run(metadata_step)
        finally:
            ctx.runner.trace = trace
            progress.close()


@contextmanager
def _cancel_on_signals() -> Iterator[threading.Event]:
    """An event that SIGINT and SIGTERM set (SYNC-40)."""
    cancel = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield cancel
        return
    signals = (signal.SIGINT, signal.SIGTERM)
    previous = [signal.signal(signum, lambda *_: cancel.set()) for signum in signals]
    try:
        yield cancel
    finally:
        for signum, handler in zip(signals, previous):
            signal.signal(signum, handler)


class _Interrupted(Exception):
    """The run was interrupted while it read the scope."""


class _SyncGitHub(GitHub):
    """Calls `before_read` before and `after_read` after each read, while they are set."""

    before_read: Callable[[], None] | None = None
    after_read: Callable[[], None] | None = None

    def get(self, path: str, *, jq: str | None = None) -> ApiResponse:
        if self.before_read:
            self.before_read()
        response = super().get(path, jq=jq)
        if self.after_read:
            self.after_read()
        return response


class _Pacer:
    """Keeps a minimum gap between the starts of git operations (SYNC-10)."""

    def __init__(self, ctx: Context, gap: float, cancel: threading.Event) -> None:
        self._clock = ctx.clock
        self._gap = gap
        self._cancel = cancel
        self._lock = threading.Lock()
        self._last: float | None = None

    def wait(self) -> bool:
        """Wait for the next start. False when the run was cancelled meanwhile."""
        if self._gap > 0:
            with self._lock:
                while not self._cancel.is_set():
                    now = self._clock.monotonic()
                    if self._last is None or now - self._last >= self._gap:
                        self._last = now
                        break
                    self._clock.sleep(min(self._last + self._gap - now, 0.5))
        return not self._cancel.is_set()


class _Sync:
    """One sync run, from the scope to the summary (steps 4 to 11 of SYNC-1)."""

    def __init__(
        self,
        ctx: Context,
        config: GitHubConfig,
        options: SyncOptions,
        github: _SyncGitHub,
        progress: ProgressFile,
        cancel: threading.Event,
    ) -> None:
        self.ctx = ctx
        self.config = config
        self.options = options
        self.github = github
        self.progress = progress
        self.cancel = cancel
        self.layout = config.layout
        self.started = ctx.clock.now()
        self.started_monotonic = ctx.clock.monotonic()
        self.reporter = Reporter(ctx, formatter=sync_progress_line, quiet=options.quiet)
        self.manifest = Manifest(self.layout.manifest_path)
        self.outcomes: dict[str, tuple[str, str]] = {}  # key -> (outcome, last_error)
        self.phase_done = 0
        self.phase_failed = 0

    def run(self, metadata_step: MetadataStep | None) -> int:
        self.manifest = Manifest.load(self.layout.manifest_path, warn=self.reporter.warn)
        _warn_about_roster(self.reporter.warn, self.config)
        plan = self._plan()
        org_failures = _report_org_failures(self.reporter, plan)
        if not self.cancel.is_set():
            _check_only(plan, self.options.only)
        self._refresh_manifest(plan)
        held_back = _warn_about_guard(self.reporter, plan, self.options)
        operations = _select(plan, self.options)

        if self.options.verbose:
            self.ctx.runner.trace = command_trace(self.reporter.line, git_output=True)
        self.reporter.start(len(operations))
        self._retire([item for item in operations if item.action == "retire"])
        self._git([item for item in operations if item.action != "retire"])
        result, metadata = self._metadata(metadata_step)

        record_path = self.layout.new_run_record_path(self.started, kind="sync")
        record = self._record(record_path.stem, plan, org_failures, held_back, result, metadata)
        write_json_atomic(record_path, record)
        self.reporter.finish(sync_summary_line(record, record_path))
        return record["exit_status"]

    def _plan(self) -> Plan:
        def stop_when_cancelled() -> None:
            if self.cancel.is_set():
                raise _Interrupted

        self.github.before_read = stop_when_cancelled
        self.github.after_read = lambda: self.progress.update(
            github_requests=self.github.requests
        )
        try:
            scopes = resolve_scope(self.github, self.config, org=self.options.org)
            stop_when_cancelled()
        except _Interrupted:
            return Plan({})
        finally:
            self.github.before_read = self.github.after_read = None
        return build_plan(self.config, self.manifest, scopes, org=self.options.org)

    def _refresh_manifest(self, plan: Plan) -> None:
        """Step 6 of SYNC-1."""
        for item in plan.items():
            info = item.info
            if item.action == "drop":
                self.manifest.remove(item.key)
                if self.options.verbose:
                    self.reporter.line(f"drop {item.key} (no clone; left the scope)")
                continue
            if info is None or (item.action == "retire" and item.reason != "over size cap"):
                continue
            if item.action == "skip_large":
                size = format_size_kib(info.size_kb)
                self.reporter.line(f"skip-large {item.key} {size}")
            old = self.manifest.get(item.key)
            if old is not None and old.retired and item.action == "skip_large":
                continue  # kept unchanged (SYNC-26)
            login = self.config.orgs[item.alias].github
            entry = (
                Entry(item.alias, login, item.name, path=item.key)
                if old is None
                else replace(old, org=login)
            )
            entry.ssh_url = info.ssh_url
            entry.clone_url = info.clone_url
            entry.github_pushed_at = info.pushed_at
            entry.github_size_kb = info.size_kb
            entry.archived = info.archived
            entry.fork = info.fork
            if item.action != "fetch":
                entry.default_branch = info.default_branch
            if item.action == "up_to_date":
                _end(entry, "up_to_date")
            elif item.action == "skip_large":
                entry.cloned_at = None  # a clone made earlier is no longer there
                _end(entry, "skipped_large")
            self.manifest.put(entry)
        if plan.orgs:
            self.manifest.save(self.ctx.clock.now())

    def _start_phase(self, phase: str, total: int) -> None:
        self.phase_done = self.phase_failed = 0
        self.progress.set_phase(phase, total=total)

    def _begin(self, item: PlanItem) -> Entry:
        """Announce the operation. Returns a copy of the entry for it to change."""
        self.reporter.begin(f"{item.action} {item.key}")
        self.progress.update(current=item.key)
        entry = self.manifest.get(item.key)
        assert entry is not None  # step 6 made one
        return replace(entry)

    def _ended(self, item: PlanItem, outcome: str, entry: Entry) -> None:
        self.manifest.put(entry)
        self.manifest.save(self.ctx.clock.now())
        self.outcomes[item.key] = (outcome, entry.last_error)
        failed = outcome == "failed"
        self.phase_done += 1
        self.phase_failed += failed
        self.reporter.line(_outcome_line(item, outcome, entry))
        self.reporter.end(failed=failed)
        self.progress.update(done=self.phase_done, failed=self.phase_failed)

    def _retire(self, items: list[PlanItem]) -> None:
        self._start_phase("retire", len(items))
        for item in items:
            if self.cancel.is_set():
                break
            entry = self._begin(item)
            outcome = retire_repo(self.ctx, self.layout, entry, item.reason)
            self._ended(item, outcome, entry)

    def _git(self, items: list[PlanItem]) -> None:
        self._start_phase("git", len(items))
        if not items:
            return
        pacer = _Pacer(self.ctx, self.config.rate_sleep_seconds, self.cancel)

        def work(item: PlanItem) -> tuple[str, Entry] | None:
            """Runs in a worker thread. None when the run was cancelled before the start."""
            if not pacer.wait():
                return None
            assert item.info is not None
            entry = self._begin(item)
            if item.action == "clone":
                return clone_repo(self.ctx, self.config, entry, item.info), entry
            return fetch_repo(self.ctx, self.layout, entry, item.info), entry

        with ThreadPoolExecutor(self.config.workers) as pool:
            try:
                pending: dict[Future[tuple[str, Entry] | None], PlanItem] = {
                    pool.submit(work, item): item for item in items
                }
                while pending:
                    ended, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                    for future in ended:
                        item = pending.pop(future)
                        answer = future.result()
                        if answer is not None:
                            self._ended(item, *answer)
                    self.reporter.tick()
                    self.progress.update()
            except BaseException:
                self.cancel.set()  # so that leaving the pool does not wait for all the rest
                raise

    def _metadata(
        self, step: MetadataStep | None
    ) -> tuple[MetadataResult | None, dict[str, int] | None]:
        """The metadata step (SYNC-30): its result and the `metadata` block of the run record."""
        settings = self.config.metadata
        if (
            step is None
            or self.options.no_metadata
            or not settings.enabled
            or self.cancel.is_set()
        ):
            return None, None
        if self.options.verbose:  # SEC-4: no command output while metadata is read
            self.ctx.runner.trace = command_trace(self.ctx.out, git_output=False)
        options = MetadataOptions(
            org=self.options.org,
            only=self.options.only,
            tier=settings.tier,
            max_age_days=settings.max_age_days,
            budget=settings.budget,
            workers=settings.workers,
            quiet=self.options.quiet,
            verbose=self.options.verbose,
            trigger="sync",
        )
        before = self.github.requests
        result = step(
            self.ctx,
            self.config,
            self.manifest,
            self.github,
            options,
            progress=self.progress,
            cancel=self.cancel,
        )
        block = {name: result.counts.get(name, 0) for name in METADATA_COUNTS}
        return result, {**block, "github_requests": self.github.requests - before}

    def _record(
        self,
        run_id: str,
        plan: Plan,
        org_failures: list[tuple[str, str]],
        held_back: dict[str, int],
        result: MetadataResult | None,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any]:
        """RUN-1 to RUN-5."""
        counts = dict.fromkeys(COUNTS, 0)
        failures = []
        for item in plan.items():
            if item.key in self.outcomes:
                outcome, error = self.outcomes[item.key]
                counts["cloned" if outcome == "adopted" else outcome] += 1
                if outcome == "failed":
                    failures.append({"name": item.key, "message": f"{item.action}: {error}"})
            elif item.action in ("clone", "fetch"):
                counts["pending"] += 1
            elif item.action == "up_to_date":
                counts["up_to_date"] += 1
            elif item.action == "skip_large":
                counts["skipped_large"] += 1
        failures += [{"name": alias, "message": message} for alias, message in org_failures]
        for failure in result.failures if result else []:
            if failure["name"] == "rate limit":
                message = f"rate limit: {failure['message']}"
                failures.append({"name": "metadata", "message": message})
            else:
                message = f"metadata: {failure['message']}"
                failures.append({"name": failure["name"], "message": message})
        interrupted = self.cancel.is_set()
        bad = failures or interrupted or (result is not None and result.exit_status)
        options = self.options
        return {
            "schema_version": 1,
            "id": run_id,
            "kind": "sync",
            "started": utc_iso(self.started),
            "finished": utc_iso(self.ctx.clock.now()),
            "duration_seconds": round(self.ctx.clock.monotonic() - self.started_monotonic, 1),
            "exit_status": EXIT_FAILED if bad else EXIT_OK,
            "interrupted": interrupted,
            "counts": counts,
            "github_requests": self.github.requests,
            "failures": failures,
            "retirement_skipped": held_back,
            "metadata": metadata,
            "options": {
                "org": options.org,
                "only": options.only,
                "limit": options.limit,
                "force_retire": options.force_retire,
                "no_metadata": options.no_metadata,
                "quiet": options.quiet,
                "verbose": options.verbose,
                "config_path": str(self.config.path),
                "clone": self.config.clone,
                "transport": self.config.transport,
                "workers": self.config.workers,
            },
        }

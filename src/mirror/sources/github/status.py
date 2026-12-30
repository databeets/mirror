"""What the files under the root say about the mirror (STAT), and the run records (API-14)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from mirror.core.context import Context
from mirror.core.disk import DiskMeter
from mirror.core.errors import MirrorError
from mirror.core.jsonio import read_json_or
from mirror.core.progressfile import read_progress
from mirror.core.schedule import next_slot
from mirror.core.timeutil import format_elapsed, format_size_kib, parse_utc, utc_iso
from mirror.sources.github.config import GitHubConfig, find_config, load_config
from mirror.sources.github.layout import Layout
from mirror.sources.github.manifest import STATUSES, Entry, Manifest

SOURCE_NAME = "github"
SOURCE_TITLE = "GitHub repositories"
RUN_ID_PATTERN = r"^(metadata-)?[0-9]{8}T[0-9]{6}Z(-[0-9]+)?$"
RUN_KINDS = ("sync", "metadata")

_COUNTS = (
    "in_scope",
    "cloned",
    "pending",
    "fresh",
    "stale",
    "dirty",
    "diverged",
    "failed",
    "skipped_large",
    "retired",
)
_NULL_WITHOUT_CONFIG = (
    "root",
    "root_exists",
    "schedule",
    "next_run",
    "disk",
    "repositories",
    "orgs",
    "oldest_fetch",
    "last_run",
    "last_metadata_run",
    "metadata",
)
_LAST_RUN_FIELDS = (
    "id",
    "started",
    "finished",
    "duration_seconds",
    "exit_status",
    "interrupted",
    "counts",
    "github_requests",
    "failures",
    "retirement_skipped",
)
_LAST_METADATA_RUN_FIELDS = (
    "id",
    "trigger",
    "started",
    "finished",
    "duration_seconds",
    "exit_status",
    "counts",
    "github_requests",
    "request_limit",
    "stopped",
    "failures",
)
_PROGRESS_FIELDS = (
    "kind",
    "pid",
    "started",
    "phase",
    "done",
    "total",
    "failed",
    "current",
    "github_requests",
)
_RUN_COUNTS = (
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
_METADATA_RUN_COUNTS = ("refreshed", "skipped_fresh", "skipped_budget", "failed", "not_cloned")


# --- the status object ----------------------------------------------------------------------


def source_status(
    ctx: Context,
    config_path: Path | None,
    *,
    disk: DiskMeter,
    org: str | None = None,
    warn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """The source status object (STAT-3). Config and manifest problems are reported in it.

    `warn` is told about skipped manifest entries; the daemon, which asks often, leaves it out.
    """
    path = find_config(ctx, config_path)
    if path is not None:
        path = ctx.cwd / path
    if path is None or not path.exists():
        return _without_config(None, None)
    try:
        config = load_config(ctx, path)
        manifest = Manifest.load(config.layout.manifest_path, warn=warn)
    except MirrorError as exc:
        return _without_config(path, str(exc))

    layout = config.layout
    now = ctx.clock.now()
    root_exists = layout.root.is_dir()
    entries = {
        alias: manifest.entries(alias=alias)
        for alias in _aliases(config, manifest)
        if org is None or alias.lower() == org.lower()
    }
    usage = _disk(disk, layout, list(entries), org) if root_exists else None
    org_counts = {alias: _counts(found) for alias, found in entries.items()}
    next_run = next_slot(config.schedule, now, ctx.clock.local_zone())
    return {
        "source": SOURCE_NAME,
        "title": SOURCE_TITLE,
        "configured": True,
        "config_path": str(path),
        "config_error": None,
        "root": str(layout.root),
        "root_exists": root_exists,
        "schedule": list(config.schedule),
        "next_run": utc_iso(next_run) if next_run else None,
        "disk": usage,
        "repositories": {
            name: sum(counts[name] for counts in org_counts.values()) for name in _COUNTS
        },
        "orgs": {
            alias: {
                "github": config.orgs[alias].github if alias in config.orgs else None,
                **counts,
                "disk_bytes": usage["orgs"][alias] if usage else None,
            }
            for alias, counts in org_counts.items()
        },
        "oldest_fetch": _oldest_fetch(e for found in entries.values() for e in found),
        "last_run": _last_run(layout, "sync", _LAST_RUN_FIELDS),
        "last_metadata_run": _last_run(layout, "metadata", _LAST_METADATA_RUN_FIELDS),
        "metadata": _metadata(layout, [e for found in entries.values() for e in found], org),
        "run": _run(layout, now),
    }


def _without_config(path: Path | None, error: str | None) -> dict[str, Any]:
    return {
        "source": SOURCE_NAME,
        "title": SOURCE_TITLE,
        "configured": path is not None,
        "config_path": None if path is None else str(path),
        "config_error": error,
        **dict.fromkeys(_NULL_WITHOUT_CONFIG),
        "run": {"in_progress": False},
    }


def _aliases(config: GitHubConfig, manifest: Manifest) -> list[str]:
    configured = {alias.lower() for alias in config.orgs}
    others = [alias for alias in manifest.aliases() if alias.lower() not in configured]
    return sorted([*config.orgs, *others], key=str.lower)


def _disk(
    disk: DiskMeter, layout: Layout, aliases: Sequence[str], org: str | None
) -> dict[str, Any] | None:
    """With `org`, only that org's folder is measured (STAT-8)."""
    paths = [layout.org_dir(alias) for alias in aliases]
    if org is None:
        paths += [layout.retired_dir, layout.state_dir]
    reading = disk.measure(SOURCE_NAME, paths)
    if reading is None:
        return None
    sizes = reading.bytes_by_path
    orgs = {alias: sizes.get(str(layout.org_dir(alias)), 0) for alias in aliases}
    retired = sizes.get(str(layout.retired_dir), 0)
    state = sizes.get(str(layout.state_dir), 0)
    return {
        "bytes": sum(orgs.values()) + retired + state,
        "measured_at": utc_iso(reading.measured_at),
        "orgs": orgs,
        "retired_bytes": retired,
        "state_bytes": state,
    }


def _time(text: Any) -> datetime | None:
    try:
        return parse_utc(text)
    except (TypeError, ValueError):
        return None


def _is_cloned(entry: Entry) -> bool:
    return not entry.retired and entry.cloned_at is not None


def _is_fresh(entry: Entry) -> bool:
    pushed, fetched = _time(entry.github_pushed_at), _time(entry.last_fetch)
    return pushed is None or (fetched is not None and fetched >= pushed)


def _counts(entries: Sequence[Entry]) -> dict[str, int]:
    """STAT-5."""
    counts = dict.fromkeys(_COUNTS, 0)
    for entry in entries:
        if entry.last_status in ("dirty", "diverged", "failed", "skipped_large", "retired"):
            counts[entry.last_status] += 1
        if entry.retired:
            continue
        counts["in_scope"] += 1
        if _is_cloned(entry):
            counts["cloned"] += 1
            counts["fresh" if _is_fresh(entry) else "stale"] += 1
        elif entry.last_status != "skipped_large":
            counts["pending"] += 1
    return counts


def _oldest_fetch(entries: Iterable[Entry]) -> dict[str, str] | None:
    fetched = [(e.last_fetch, e.key) for e in entries if _is_cloned(e) and e.last_fetch]
    if not fetched:
        return None
    last_fetch, key = min(fetched)
    return {"name": key, "last_fetch": last_fetch}


def _last_run(layout: Layout, kind: str, fields: Sequence[str]) -> dict[str, Any] | None:
    runs = list_runs(layout, limit=1, kind=kind)
    return {name: runs[0].get(name) for name in fields} if runs else None


def _metadata(layout: Layout, entries: Sequence[Entry], org: str | None) -> dict[str, Any]:
    """STAT-6. With `org`, only the index entries of that alias."""
    index = read_json_or(layout.index_path, None)
    found = index.get("repositories") if isinstance(index, dict) else None
    snapshots = {
        key: value
        for key, value in (found if isinstance(found, dict) else {}).items()
        if isinstance(value, dict)
        and (org is None or key.lower().startswith(f"{org.lower()}/"))
    }
    present = {key.lower() for key in snapshots}
    taken = [(value["taken"], key) for key, value in snapshots.items() if value.get("taken")]
    oldest = min(taken, default=None)
    return {
        "snapshots": len(snapshots),
        "missing": sum(not e.retired and e.key.lower() not in present for e in entries),
        "oldest": {"name": oldest[1], "taken": oldest[0]} if oldest else None,
        "unprotected": sum(v.get("protected") is False for v in snapshots.values()),
        "without_codeowners": sum(v.get("has_codeowners") is False for v in snapshots.values()),
    }


def _run(layout: Layout, now: datetime) -> dict[str, Any]:
    progress = read_progress(layout.progress_path)
    if progress is None:
        return {"in_progress": False}
    started = _time(progress.get("started"))
    elapsed = max(0.0, (now - started).total_seconds()) if started else 0.0
    return {
        "in_progress": True,
        **{name: progress.get(name) for name in _PROGRESS_FIELDS},
        "elapsed_seconds": round(elapsed, 1),
    }


# --- text -----------------------------------------------------------------------------------


def render_status(status: Mapping[str, Any]) -> list[str]:
    """STAT-9, or the one line of STAT-11 when there is no usable config."""
    source = status["source"]
    if not status["configured"]:
        return [f"{source}: not configured"]
    if status["config_error"]:
        return [f"{source}: config error: {status['config_error']}"]

    disk = status["disk"]
    note = "" if status["root_exists"] else " (the folder does not exist yet)"
    if disk:
        note = f" ({_size(disk['bytes'])})"
    lines = [f"{source} mirror at {status['root']}{note}", *_table(status)]
    if status["last_run"]:
        lines += _last_run_lines(status["last_run"])
    oldest = status["oldest_fetch"]
    if oldest:
        lines.append(f"oldest fetch: {oldest['name']} {oldest['last_fetch']}")
    lines.append(_metadata_line(status["metadata"]))
    if status["last_metadata_run"]:
        lines += _last_metadata_run_lines(status["last_metadata_run"])
    schedule = ", ".join(status["schedule"]) or "none"
    following = f" (next {status['next_run']})" if status["next_run"] else ""
    lines.append(f"schedule: {schedule}{following}")
    run = status["run"]
    if run["in_progress"]:
        current = f", current {run['current']}" if run["current"] else ""
        lines.append(
            f"run in progress: {run['kind']}, phase {run['phase']}, "
            f"{run['done']}/{run['total']}, failed {run['failed']}{current}, "
            f"elapsed {format_elapsed(run['elapsed_seconds'])}"
        )
    return lines


def _size(size_bytes: int) -> str:
    return format_size_kib(size_bytes // 1024)


def _table(status: Mapping[str, Any]) -> list[str]:
    disk = status["disk"]
    rows = [["org", *_COUNTS, "disk"]]
    for alias, org in status["orgs"].items():
        size = "-" if org["disk_bytes"] is None else _size(org["disk_bytes"])
        rows.append([alias, *(str(org[name]) for name in _COUNTS), size])
    totals = status["repositories"]
    size = _size(disk["bytes"]) if disk else "-"
    rows.append(["total", *(str(totals[name]) for name in _COUNTS), size])
    widths = [max(map(len, column)) for column in zip(*rows)]
    return [
        " ".join(
            [row[0].ljust(widths[0])]
            + [cell.rjust(width) for cell, width in zip(row[1:], widths[1:])]
        )
        for row in rows
    ]


def _nonzero(counts: Mapping[str, int] | None, order: Sequence[str]) -> str:
    counts = counts or {}
    return ", ".join(f"{n} {counts[n]}" for n in order if counts.get(n)) or "nothing to do"


def _last_run_lines(run: Mapping[str, Any]) -> list[str]:
    interrupted = " (interrupted)" if run["interrupted"] else ""
    lines = [
        f"last run: {run['started']}, {run['duration_seconds']} s, "
        f"exit {run['exit_status']}{interrupted}: {_nonzero(run['counts'], _RUN_COUNTS)}"
    ]
    lines += [f"  failed {f['name']}: {f['message']}" for f in run["failures"] or []]
    skipped = run["retirement_skipped"]
    if skipped:
        held_back = ", ".join(f"{alias} {count}" for alias, count in sorted(skipped.items()))
        lines.append(f"  retirement skipped: {held_back}")
    return lines


def _metadata_line(metadata: Mapping[str, Any]) -> str:
    oldest = metadata["oldest"]
    parts = [f"{metadata['snapshots']} snapshots", f"{metadata['missing']} missing"]
    if oldest:
        parts.append(f"oldest {oldest['name']} {oldest['taken']}")
    parts.append(f"{metadata['unprotected']} unprotected default branches")
    parts.append(f"{metadata['without_codeowners']} without CODEOWNERS")
    return f"metadata: {', '.join(parts)}"


def _last_metadata_run_lines(run: Mapping[str, Any]) -> list[str]:
    limit = "" if run["request_limit"] is None else f" of {run['request_limit']}"
    stopped = f"; stopped: {run['stopped']}" if run["stopped"] else ""
    lines = [
        f"last metadata run: {run['started']} ({run['trigger']}), {run['duration_seconds']} s, "
        f"{run['github_requests']}{limit} requests: "
        f"{_nonzero(run['counts'], _METADATA_RUN_COUNTS)}{stopped}"
    ]
    lines += [f"  failed metadata {f['name']}: {f['message']}" for f in run["failures"] or []]
    return lines


# --- run records and repositories -----------------------------------------------------------


def _run_order(path: Path) -> tuple[str, int, bool]:
    """The stamp in the name is the start time, so no file has to be read to sort them."""
    is_metadata = path.stem.startswith("metadata-")
    stamp, _, suffix = path.stem.removeprefix("metadata-").partition("-")
    return stamp, int(suffix or 1), is_metadata


def list_runs(layout: Layout, *, limit: int, kind: str | None = None) -> list[dict[str, Any]]:
    """Run records, newest first. Files that cannot be parsed are skipped."""
    if kind is not None and kind not in RUN_KINDS:
        raise ValueError(f"unknown kind: {kind}")
    if not layout.runs_dir.is_dir():
        return []
    paths = [
        path
        for path in layout.runs_dir.glob("*.json")
        if re.fullmatch(RUN_ID_PATTERN, path.stem)
        and (kind is None or path.stem.startswith("metadata-") == (kind == "metadata"))
    ]
    runs: list[dict[str, Any]] = []
    for path in sorted(paths, key=_run_order, reverse=True):
        if len(runs) >= limit:
            break
        record = read_json_or(path, None)
        if isinstance(record, dict):
            runs.append(record)
    return runs


def get_run(layout: Layout, run_id: str) -> dict[str, Any] | None:
    if not re.fullmatch(RUN_ID_PATTERN, run_id) or run_id.endswith("\n"):
        return None
    record = read_json_or(layout.runs_dir / f"{run_id}.json", None)
    return record if isinstance(record, dict) else None


def list_repositories(
    manifest: Manifest, *, org: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    """API-16. Raises ValueError for an unknown status."""
    wanted = None
    if status is not None:
        wanted = set(status.split(","))
        unknown = sorted(wanted - {*STATUSES, "pending"})
        if unknown:
            raise ValueError(f"unknown status: {', '.join(unknown)}")
    return [
        {"key": entry.key, **entry.to_dict()}
        for entry in manifest.entries(alias=org)
        if wanted is None or (entry.last_status or "pending") in wanted
    ]

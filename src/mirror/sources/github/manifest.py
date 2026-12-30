"""The manifest: one entry per repository the tool knows about (MAN)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any

from mirror.core.errors import ManifestError
from mirror.core.jsonio import read_json, write_json_atomic
from mirror.core.timeutil import utc_iso
from mirror.sources.github.layout import Layout
from mirror.sources.github.types import is_alias, is_repo_name, split_key

SCHEMA_VERSION = 1
STATUSES = (
    "cloned",
    "fetched",
    "up_to_date",
    "dirty",
    "diverged",
    "failed",
    "skipped_large",
    "retired",
)


@dataclass
class Entry:
    """One repository. Field names equal the JSON keys of MAN-1."""

    alias: str
    org: str
    name: str
    ssh_url: str = ""
    clone_url: str = ""
    default_branch: str = ""
    github_pushed_at: str | None = None
    github_size_kb: int = 0
    archived: bool = False
    fork: bool = False
    clone_mode: str | None = None
    path: str = ""
    cloned_at: str | None = None
    last_fetch: str | None = None
    last_status: str = ""
    last_error: str = ""
    retired_at: str | None = None

    @property
    def key(self) -> str:
        return f"{self.alias}/{self.name}"

    @property
    def retired(self) -> bool:
        return self.last_status == "retired"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Entry:
        """Unknown keys are ignored, missing ones defaulted. A wrong type is a ValueError."""
        values: dict[str, Any] = {"alias": "", "org": "", "name": ""}
        for field in fields(cls):
            if field.name not in data:
                continue
            value = data[field.name]
            if type(value).__name__ not in _TYPES[str(field.type)]:
                raise ValueError(f"{field.name}: expected {field.type}")
            values[field.name] = value
        return cls(**values)


_TYPES = {
    "str": ("str",),
    "str | None": ("str", "NoneType"),
    "int": ("int",),
    "bool": ("bool",),
}


class Manifest:
    """In-memory manifest with a lock; every public method is thread-safe.

    `get` and `entries` return the stored objects, not copies. A thread that changes several
    fields of an entry while others save should change a copy and `put` it, so that no save sees
    a half-changed entry.
    """

    def __init__(self, path: Path, entries: Mapping[str, Entry] | None = None) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._entries: dict[str, Entry] = {}  # lower-case key -> entry
        for entry in (entries or {}).values():
            self.put(entry)

    @classmethod
    def load(cls, path: Path, *, warn: Callable[[str], None] | None = None) -> Manifest:
        """`warn` is told about each entry that is skipped because of its key (MAN-8)."""
        try:
            return cls(path, _read_entries(path, warn or (lambda text: None)))
        except FileNotFoundError:
            return cls(path)
        except OSError as exc:
            raise ManifestError(f"unreadable manifest: {path}: {exc.strerror}") from exc
        except ValueError as exc:
            reason = str(exc).removeprefix(f"{path}: ")
            raise ManifestError(f"unreadable manifest: {path}: {reason}") from exc

    def save(self, now: datetime) -> None:
        # The lock is held while writing, so that an older state never replaces a newer one.
        with self._lock:
            write_json_atomic(
                self.path,
                {
                    "schema_version": SCHEMA_VERSION,
                    "updated_at": utc_iso(now),
                    "repositories": {e.key: e.to_dict() for e in self._entries.values()},
                },
            )

    def get(self, key: str) -> Entry | None:
        with self._lock:
            return self._entries.get(key.lower())

    def put(self, entry: Entry) -> None:
        with self._lock:
            self._entries[entry.key.lower()] = entry

    def remove(self, key: str) -> None:
        """Removing an unknown key does nothing."""
        with self._lock:
            self._entries.pop(key.lower(), None)

    def entries(self, *, alias: str | None = None, include_retired: bool = True) -> list[Entry]:
        with self._lock:
            return [
                entry
                for _, entry in sorted(self._entries.items())
                if (alias is None or entry.alias.lower() == alias.lower())
                and (include_retired or not entry.retired)
            ]

    def aliases(self) -> list[str]:
        """Each alias once, sorted case-insensitively."""
        found: dict[str, str] = {}
        for entry in self.entries():
            found.setdefault(entry.alias.lower(), entry.alias)
        return [found[lower] for lower in sorted(found)]


def _read_entries(path: Path, warn: Callable[[str], None]) -> dict[str, Entry]:
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"schema_version is {data.get('schema_version')}, expected 1")
    repositories = data.get("repositories")
    if not isinstance(repositories, dict):
        raise ValueError("no repositories object")
    entries: dict[str, Entry] = {}
    seen: set[str] = set()
    for key, value in repositories.items():
        if not _is_safe_key(key):
            warn(f"manifest entry skipped: not an <alias>/<name> key: {json.dumps(key)}")
            continue
        alias, name = split_key(key)
        if not isinstance(value, dict):
            raise ValueError(f"{key}: not an object")
        if key.lower() in seen:
            raise ValueError(f"{key}: listed twice with different letter case")
        seen.add(key.lower())
        try:
            entries[key] = Entry.from_dict({**value, "alias": alias, "name": name})
        except ValueError as exc:
            raise ValueError(f"{key}: {exc}") from exc
    return entries


def _is_safe_key(key: str) -> bool:
    try:
        alias, name = split_key(key)
    except ValueError:
        return False
    return is_alias(alias) and is_repo_name(name)


def has_clone(entry: Entry | None, layout: Layout) -> bool:
    """PLAN-1: cloned at some time, not retired, and the folder is there."""
    return (
        entry is not None
        and entry.cloned_at is not None
        and not entry.retired
        and layout.clone_path(entry.alias, entry.name).is_dir()
    )

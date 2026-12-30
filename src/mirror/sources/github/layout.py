"""Every path under the root (LAY)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mirror.core.jsonio import write_text_atomic
from mirror.core.timeutil import utc_stamp
from mirror.sources.github.types import is_alias, is_repo_name

STATE_DIR_NAME = ".github"
RETIRED_DIR_NAME = "_retired"

README_TEXT = """\
# Mirror

This folder is maintained by the `mirror` tool. It is a read-only cache for searching.

- `<alias>/<name>/` are clones of remote repositories. Do not edit, commit or push here.
- `_retired/` holds clones that left the configured scope. Delete them by hand to free space.
- `.github/` holds the tool's state: manifest, run records and metadata snapshots.
"""


def _alias(alias: str) -> str:
    if not is_alias(alias):
        raise ValueError(f"not usable as an alias in a path: {alias!r}")
    return alias


def _name(name: str) -> str:
    if not is_repo_name(name):
        raise ValueError(f"not usable as a repository name in a path: {name!r}")
    return name


@dataclass(frozen=True)
class Layout:
    """The methods that take an alias or a name raise ValueError for one that is not a single
    safe path component (LAY-6)."""

    root: Path

    @property
    def state_dir(self) -> Path:
        return self.root / STATE_DIR_NAME

    @property
    def manifest_path(self) -> Path:
        return self.state_dir / "manifest.json"

    @property
    def runs_dir(self) -> Path:
        return self.state_dir / "runs"

    @property
    def metadata_dir(self) -> Path:
        return self.state_dir / "metadata"

    @property
    def index_path(self) -> Path:
        return self.metadata_dir / "index.json"

    @property
    def lock_path(self) -> Path:
        return self.state_dir / "sync.lock"

    @property
    def progress_path(self) -> Path:
        return self.state_dir / "progress.json"

    @property
    def tmp_dir(self) -> Path:
        return self.state_dir / "tmp"

    @property
    def retired_dir(self) -> Path:
        return self.root / RETIRED_DIR_NAME

    @property
    def readme_path(self) -> Path:
        return self.root / "README.md"

    def org_dir(self, alias: str) -> Path:
        return self.root / _alias(alias)

    def clone_path(self, alias: str, name: str) -> Path:
        return self.root / _alias(alias) / _name(name)

    def tmp_clone_path(self, alias: str, name: str) -> Path:
        return self.tmp_dir / _alias(alias) / _name(name)

    def retired_path(self, alias: str, name: str) -> Path:
        return self.retired_dir / _alias(alias) / _name(name)

    def snapshot_path(self, alias: str, name: str) -> Path:
        return self.metadata_dir / _alias(alias) / f"{_name(name)}.json"

    def new_run_record_path(self, started: datetime, *, kind: str) -> Path:
        """A path not in use yet, for kind "sync" or "metadata" (LAY-5)."""
        prefix = {"sync": "", "metadata": "metadata-"}[kind]
        stem = prefix + utc_stamp(started)
        path = self.runs_dir / f"{stem}.json"
        suffix = 2
        while path.exists():
            path = self.runs_dir / f"{stem}-{suffix}.json"
            suffix += 1
        return path

    def ensure(self) -> None:
        """Create the root and the state folder, and write README.md once."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if not self.readme_path.exists():
            write_text_atomic(self.readme_path, README_TEXT)

"""A pretend GitHub and git for the sync-side tests. Clones are real folders with a `.git`."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from mirror.core.testing import Call, fail, ok
from mirror.sources.github.config import GitHubConfig, load_config
from mirror.sources.github.manifest import Entry, Manifest

PUSHED = "2026-10-20T00:00:00Z"
FETCHED = "2026-10-24T00:00:00Z"
CONFIG = """\
[mirror]
root = "{root}"
{mirror}
{orgs}
[metadata]
enabled = true
"""
ACME = '[orgs.acme]\ngithub = "acme"\nmode = "all-non-archived"\n'


class World:
    def __init__(self, ctx, runner, root: Path) -> None:
        self.ctx = ctx
        self.runner = runner
        self.root = root
        self.repos: dict[str, dict[str, Any]] = {}  # "owner/name" as asked, lower case
        self.org_errors: dict[str, tuple[int, str]] = {}  # login -> answer of its listing
        self.lookup_errors: dict[str, tuple[int, str]] = {}
        self.users: set[str] = set()
        self.viewer: str | tuple[int, str] = "someone"  # the authenticated login, or a failure
        self.git: dict[tuple[str, str], Any] = {}  # (key, git command start) -> result
        self.clone_result: dict[str, Any] = {}  # repository name -> result or callable
        runner.on(["gh", "auth", "status"], ok())
        runner.on(["git", "--version"], ok("git version 2.50"))
        runner.on(["gh", "api"], self._api)
        runner.on(["git", "clone"], self._clone)
        runner.on(["git", "-C"], self._git)

    # config and manifest

    def config(self, orgs: str = ACME, mirror: str = "") -> GitHubConfig:
        path = self.ctx.cwd / "mirror-github.toml"
        path.write_text(CONFIG.format(root=self.root, mirror=mirror, orgs=orgs))
        return load_config(self.ctx)

    @property
    def manifest_path(self) -> Path:
        return self.root / ".github" / "manifest.json"

    def manifest(self) -> Manifest:
        return Manifest.load(self.manifest_path)

    def entry(self, key: str) -> Entry:
        entry = self.manifest().get(key)
        assert entry is not None, key
        return entry

    def have(self, key: str, *, folder: bool = True, **fields: Any) -> Entry:
        """A manifest entry, by default of an up-to-date clone that is on disk."""
        alias, name = key.split("/")
        values = {
            "default_branch": "main",
            "clone_mode": "blobless",
            "cloned_at": FETCHED,
            "last_fetch": FETCHED,
            "last_status": "fetched",
            "path": key,
            **fields,
        }
        entry = Entry(alias, alias, name, **values)
        manifest = self.manifest()
        manifest.put(entry)
        manifest.save(self.ctx.clock.now())
        if folder:
            (self.root / key / ".git").mkdir(parents=True, exist_ok=True)
        return entry

    # GitHub

    def repo(self, full_name: str, *, asked: str | None = None, **fields: Any) -> None:
        owner, name = full_name.split("/")
        self.repos[(asked or full_name).lower()] = {
            "name": name,
            "full_name": full_name,
            "owner": {"login": owner},
            "ssh_url": f"git@github.com:{full_name}.git",
            "clone_url": f"https://github.com/{full_name}.git",
            "default_branch": "main",
            "pushed_at": PUSHED,
            "size": 100,
            "archived": False,
            "fork": False,
            **fields,
        }

    def _api(self, call: Call):
        path = call.args[2]
        if path == "user":
            if isinstance(self.viewer, tuple):
                return _http(*self.viewer)
            return ok(json.dumps({"login": self.viewer}))
        path = path.replace(
            "user/repos?affiliation=owner&visibility=all", f"users/{self.viewer}/repos?type=all"
        )
        listing = re.fullmatch(r"(orgs|users)/([^/]+)/repos\?type=all&per_page=100&page=(\d+)", path)
        if listing:
            kind, login, page = listing[1], listing[2], int(listing[3])
            if kind == "orgs" and login in self.users:
                return fail(1, "gh: Not Found (HTTP 404)\n")
            if login in self.org_errors:
                return _http(*self.org_errors[login])
            found = [
                r
                for asked, r in self.repos.items()
                if asked.startswith(f"{login.lower()}/")
                and not (r.get("private") and "user/" not in call.args[2])
            ]
            return ok(json.dumps(found[(page - 1) * 100 : page * 100]))
        lookup = re.fullmatch(r"repos/([^/]+/[^/]+)", path)
        assert lookup, f"unexpected read: {path}"
        if lookup[1] in self.lookup_errors:
            return _http(*self.lookup_errors[lookup[1]])
        found = self.repos.get(lookup[1].lower())
        return ok(json.dumps(found)) if found else _http(404, "Not Found")

    # git

    def _clone(self, call: Call):
        target = Path(call.args[-1])
        assert not target.exists(), "git refuses to clone into an existing folder"
        (target / ".git").mkdir(parents=True)
        result = self.clone_result.get(target.name, ok())
        return result(call) if callable(result) else result

    def _git(self, call: Call):
        path = Path(call.args[2])
        assert path.is_dir(), path
        key = path.relative_to(self.root).as_posix()
        command = " ".join(call.args[3:])
        for (wanted, start), result in self.git.items():
            if wanted == key and command.startswith(start):
                return result(call) if callable(result) else result
        if command.startswith("for-each-ref"):
            return ok("0123 commit\trefs/remotes/origin/other\n")
        if command.startswith("symbolic-ref"):
            return ok("main\n")
        if command.startswith("remote get-url"):
            return ok(f"git@github.com:{key}.git\n")
        if command == "config --get-all remote.origin.fetch":
            return ok("+refs/heads/*:refs/remotes/origin/*\n")
        if command.startswith("config --get"):
            return fail(1)
        return ok()

    def git_commands(self, key: str | None = None) -> list[str]:
        """Commands run in clones, without `git -C <path>`."""
        return [
            " ".join(call.args[3:])
            for call in self.runner.calls_matching(["git", "-C"])
            if key is None or call.args[2] == str(self.root / key)
        ]

    # output

    @property
    def out(self) -> list[str]:
        return self.ctx.stdout.getvalue().splitlines()

    @property
    def err(self) -> str:
        return self.ctx.stderr.getvalue()

    def records(self) -> list[dict[str, Any]]:
        return [
            json.loads(path.read_text())
            for path in sorted((self.root / ".github" / "runs").glob("*.json"))
        ]


def _http(status: int, message: str):
    return fail(1, f"gh: {message} (HTTP {status})\n")


@pytest.fixture
def world(ctx, runner, tmp_path) -> World:
    return World(ctx, runner, tmp_path / "root")

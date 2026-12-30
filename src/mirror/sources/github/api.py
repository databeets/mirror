"""Reads from GitHub through `gh api` (GH)."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from mirror.core.context import Context
from mirror.core.errors import ToolError
from mirror.core.runner import RC_NOT_FOUND, Result, git_env

_PAGE_SIZE = 100
_ERROR_LINE = re.compile(r"^gh: (.*) \(HTTP ([0-9]{3})\)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class ApiResponse:
    ok: bool
    status: int | None
    data: Any
    message: str
    rate_limited: bool


class GitHubError(Exception):
    """A read that the caller cannot continue without."""

    def __init__(self, note: str, response: ApiResponse) -> None:
        super().__init__(note)
        self.note = note
        self.response = response


class GitHub:
    """Counts and performs `gh api` reads. Thread-safe."""

    def __init__(self, ctx: Context, *, timeout: float = 60.0) -> None:
        self._ctx = ctx
        self._timeout = timeout
        self._requests = 0
        self._lock = threading.Lock()

    @property
    def requests(self) -> int:
        with self._lock:
            return self._requests

    def get(self, path: str, *, jq: str | None = None) -> ApiResponse:
        args = ["gh", "api", path]
        if jq is not None:
            args += ["--jq", jq]
        with self._lock:
            self._requests += 1
        result = self._ctx.runner.run(args, env=dict(self._ctx.environ), timeout=self._timeout)
        return _response(result)

    def get_pages(
        self, path: str, *, jq: str | None = None, items: str | None = None
    ) -> ApiResponse:
        return self._read_pages(path, jq=jq, items=items)[0]

    def check_auth(self) -> None:
        result = self._ctx.runner.run(
            ["gh", "auth", "status"], env=dict(self._ctx.environ), timeout=self._timeout
        )
        if result.returncode == RC_NOT_FOUND:
            raise ToolError("gh not found on PATH")
        if not result.ok:
            raise ToolError('gh is not authenticated: run "gh auth status" and "gh auth login"')

    def _read_pages(
        self, path: str, *, jq: str | None = None, items: str | None = None
    ) -> tuple[ApiResponse, int]:
        """The answer of `get_pages` and the number of the last page read."""
        separator = "&" if "?" in path else "?"
        collected: list[Any] = []
        page = 1
        while True:
            response = self.get(
                f"{path}{separator}per_page={_PAGE_SIZE}&page={page}", jq=jq
            )
            if not response.ok:
                return response, page
            found = response.data
            if items is not None:
                found = found.get(items) if isinstance(found, dict) else None
            if not isinstance(found, list):
                return _failure(None, "unexpected answer: not a list"), page
            collected += found
            if len(found) < _PAGE_SIZE:
                return ApiResponse(True, 200, collected, "", False), page
            page += 1


def _failure(status: int | None, message: str) -> ApiResponse:
    limited = status in (403, 429) and "rate limit" in message.lower()
    return ApiResponse(False, status, None, message, limited)


def _response(result: Result) -> ApiResponse:
    problem = f"gh exited {result.returncode}"
    if result.ok:
        try:
            return ApiResponse(True, 200, json.loads(result.stdout), "", False)
        except ValueError:
            problem = "the answer is not valid JSON"
    matches = _ERROR_LINE.findall(result.stderr)
    if matches:
        message, status = matches[-1]
        return _failure(int(status), message)
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    return _failure(None, lines[0] if lines else problem)


@dataclass(frozen=True)
class RepoInfo:
    name: str
    full_name: str
    owner: str
    ssh_url: str
    clone_url: str
    default_branch: str
    pushed_at: str | None
    size_kb: int
    archived: bool
    fork: bool


def repo_info(obj: Mapping[str, Any]) -> RepoInfo:
    return RepoInfo(
        name=obj["name"],
        full_name=obj["full_name"],
        owner=obj["owner"]["login"],
        ssh_url=obj.get("ssh_url") or "",
        clone_url=obj.get("clone_url") or "",
        default_branch=obj.get("default_branch") or "",
        pushed_at=obj.get("pushed_at") or None,
        size_kb=int(obj.get("size") or 0),
        archived=bool(obj.get("archived")),
        fork=bool(obj.get("fork")),
    )


def error_note(response: ApiResponse) -> str:
    if response.status == 403:
        return "not permitted (403)"
    if response.status == 404:
        return "not found (404)"
    if response.status is not None:
        return f"{response.message} (HTTP {response.status})"
    return response.message


def _error(response: ApiResponse) -> GitHubError:
    return GitHubError(error_note(response), response)


def _parse_repo(obj: Any) -> RepoInfo:
    try:
        return repo_info(obj)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise _error(_failure(None, "unexpected answer: not a repository")) from None


def list_org_repos(github: GitHub, org: str) -> list[RepoInfo]:
    """The repositories of an organisation, or else of a user (SCOPE-1)."""
    login = quote(org, safe="")
    response, page = github._read_pages(f"orgs/{login}/repos?type=all")
    is_user = response.status == 404 and page == 1
    if is_user:
        response = github.get_pages(f"users/{login}/repos?type=all")
    if not response.ok:
        raise _error(response)
    repos = [_parse_repo(obj) for obj in response.data]
    if is_user:
        repos = [repo for repo in repos if repo.owner.lower() == org.lower()]
    return repos


def lookup_repo(github: GitHub, org: str, name: str) -> RepoInfo | None:
    """None for 404. The caller compares the owner (SCOPE-3)."""
    response = github.get(f"repos/{quote(org, safe='')}/{quote(name, safe='')}")
    if response.status == 404:
        return None
    if not response.ok:
        raise _error(response)
    return _parse_repo(response.data)


def check_git(ctx: Context) -> None:
    result = ctx.runner.run(["git", "--version"], env=git_env(ctx), timeout=120)
    if result.returncode == RC_NOT_FOUND:
        raise ToolError("git not found on PATH")

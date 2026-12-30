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
from mirror.sources.github.types import is_login, is_repo_name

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


class InvalidRepoError(Exception):
    """GitHub answered with a repository whose name or owner must not be used (GH-8)."""

    def __init__(self, name: Any, owner: Any) -> None:
        self.name = name if isinstance(name, str) else ""
        self.owner = owner if isinstance(owner, str) else ""
        if is_repo_name(self.name):
            what, value = "owner", owner
        else:
            what, value = "name", name
        # JSON quoting, so that control characters cannot reach the terminal.
        shown = json.dumps(value)[:120]
        self.note = f"repository skipped: invalid {what} in GitHub's answer: {shown}"
        super().__init__(self.note)


class GitHub:
    """Counts and performs `gh api` reads. Thread-safe."""

    def __init__(self, ctx: Context, *, timeout: float = 60.0) -> None:
        self._ctx = ctx
        self._timeout = timeout
        self._requests = 0
        self._lock = threading.Lock()
        self._user: ApiResponse | None = None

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
        self,
        path: str,
        *,
        jq: str | None = None,
        items: str | None = None,
        page_size: int = _PAGE_SIZE,
    ) -> ApiResponse:
        """`page_size` must not be more than the endpoint allows: a short page is the last."""
        return self._read_pages(path, jq=jq, items=items, page_size=page_size)[0]

    def user(self) -> ApiResponse:
        """The authenticated account. Read once; one run resolves its orgs in one thread."""
        if self._user is None:
            self._user = self.get("user")
        return self._user

    def check_auth(self) -> None:
        result = self._ctx.runner.run(
            ["gh", "auth", "status"], env=dict(self._ctx.environ), timeout=self._timeout
        )
        if result.returncode == RC_NOT_FOUND:
            raise ToolError("gh not found on PATH")
        if not result.ok:
            raise ToolError('gh is not authenticated: run "gh auth status" and "gh auth login"')

    def _read_pages(
        self,
        path: str,
        *,
        jq: str | None = None,
        items: str | None = None,
        page_size: int = _PAGE_SIZE,
    ) -> tuple[ApiResponse, int]:
        """The answer of `get_pages` and the number of the last page read."""
        separator = "&" if "?" in path else "?"
        collected: list[Any] = []
        page = 1
        while True:
            response = self.get(f"{path}{separator}per_page={page_size}&page={page}", jq=jq)
            if not response.ok:
                return response, page
            found = response.data
            if items is not None:
                found = found.get(items) if isinstance(found, dict) else None
            if not isinstance(found, list):
                return _failure(None, "unexpected answer: not a list"), page
            collected += found
            if len(found) < page_size:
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
    """Raises InvalidRepoError for a name or an owner that GitHub cannot have (GH-8)."""
    name, owner = obj["name"], obj["owner"]["login"]
    if not (is_repo_name(name) and is_login(owner)):
        raise InvalidRepoError(name, owner)
    return RepoInfo(
        name=name,
        full_name=obj["full_name"],
        owner=owner,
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


@dataclass(frozen=True)
class OrgListing:
    repos: list[RepoInfo]
    invalid: list[InvalidRepoError]  # skipped (GH-8)
    public_only: bool = False  # another user's account: GitHub lists its public repositories only


def list_org_repos(github: GitHub, org: str) -> OrgListing:
    """The repositories of an organisation, or else of a user (SCOPE-1)."""
    login = quote(org, safe="")
    response, page = github._read_pages(f"orgs/{login}/repos?type=all")
    is_user = response.status == 404 and page == 1
    is_self = is_user and _is_authenticated_user(github, org)
    if is_self:
        response = github.get_pages("user/repos?affiliation=owner&visibility=all")
    elif is_user:
        response = github.get_pages(f"users/{login}/repos?type=all")
    if not response.ok:
        raise _error(response)
    repos: list[RepoInfo] = []
    invalid: list[InvalidRepoError] = []
    for obj in response.data:
        try:
            repo = _parse_repo(obj)
        except InvalidRepoError as exc:
            if not is_user or exc.owner.lower() == org.lower():
                invalid.append(exc)
            continue
        if not is_user or repo.owner.lower() == org.lower():
            repos.append(repo)
    return OrgListing(repos, invalid, public_only=is_user and not is_self)


def _is_authenticated_user(github: GitHub, login: str) -> bool:
    response = github.user()
    if response.status in (403, 404) and not response.rate_limited:
        return False  # a token without a user, such as that of a GitHub App
    if not response.ok:
        # Guessing "no" would list the public repositories only, and retire the private ones.
        raise _error(response)
    found = response.data.get("login") if isinstance(response.data, dict) else None
    if not isinstance(found, str):
        raise _error(_failure(None, "unexpected answer: not a user"))
    return found.lower() == login.lower()


def lookup_repo(github: GitHub, org: str, name: str) -> RepoInfo | None:
    """None for 404. The caller compares the owner (SCOPE-3). Raises InvalidRepoError too."""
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

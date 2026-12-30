from __future__ import annotations

import os
import sys
import time

import pytest

from mirror.core.runner import (
    RC_NOT_FOUND,
    RC_TIMEOUT,
    Result,
    SubprocessRunner,
    git_env,
    quote_command,
    redact_urls,
)
from mirror.core.testing import FakeRunner, fail, ok

# These tests start the Python interpreter itself, never gh, git or du (TEST-1).


def python(code: str, **options) -> Result:
    return SubprocessRunner().run([sys.executable, "-c", code], **options)


def test_captures_output_and_exit_code():
    result = python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)")
    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\n")
    assert not result.ok
    assert result.args[0] == sys.executable


def test_undecodable_output_is_replaced():
    assert python("import sys; sys.stdout.buffer.write(b'a\\xff')").stdout == "a\ufffd"


def test_cwd_env_and_closed_stdin(tmp_path):
    code = "import os, sys; print(os.getcwd(), os.environ.get('MARK'), repr(sys.stdin.read()))"
    result = python(code, cwd=tmp_path, env={"MARK": "x"})
    assert result.stdout == f"{tmp_path.resolve()} x ''\n"


def test_program_not_found(tmp_path):
    result = SubprocessRunner().run(["no-such-program"], env={"PATH": str(tmp_path)})
    assert (result.returncode, result.stderr) == (RC_NOT_FOUND, "program not found: no-such-program")


def test_missing_working_folder_is_named(tmp_path):
    result = python("pass", cwd=tmp_path / "gone")
    assert result.returncode == RC_NOT_FOUND
    assert result.stderr == f"working folder not found: {tmp_path / 'gone'}"


def test_timeout_ends_the_whole_process_group():
    # The grandchild inherits the pipes; if it survived, run() would wait for it.
    code = (
        "import subprocess, sys, time; print('partial', flush=True);"
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"
    )
    started = time.monotonic()
    result = python(code, timeout=1)
    assert time.monotonic() - started < 30
    assert (result.returncode, result.stderr) == (RC_TIMEOUT, "timed out after 1 s")
    assert result.stdout == "partial\n"


def test_sync_40_commands_do_not_share_the_terminal_process_group():
    assert int(python("import os; print(os.getpgid(0))").stdout) != os.getpgid(0)


def test_trace_hook_sees_every_command(tmp_path):
    seen = []
    runner = SubprocessRunner(trace=lambda result, cwd: seen.append((result.returncode, cwd)))
    runner.run([sys.executable, "-c", "pass"], cwd=tmp_path)
    runner.trace = None
    runner.run([sys.executable, "-c", "pass"])
    assert seen == [(0, tmp_path)]


def test_sync_8_git_env(ctx):
    ctx.environ = {"HOME": "/h"}
    assert git_env(ctx) == {
        "HOME": "/h",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
    }
    ctx.environ = {"GIT_SSH_COMMAND": "ssh -i key"}
    assert git_env(ctx)["GIT_SSH_COMMAND"] == "ssh -i key"
    assert ctx.environ == {"GIT_SSH_COMMAND": "ssh -i key"}


def test_sync_8_git_env_drops_variables_that_name_another_repository(ctx):
    ctx.environ = {"HOME": "/h", "GIT_DIR": "/other/.git", "GIT_WORK_TREE": "/other", "GIT_INDEX_FILE": "/other/i"}
    env = git_env(ctx)
    assert "GIT_DIR" not in env and "GIT_WORK_TREE" not in env and "GIT_INDEX_FILE" not in env
    assert env["HOME"] == "/h"


def test_gh_8_owner_login_may_hold_an_underscore():
    from mirror.sources.github.types import is_login

    assert is_login("name_company") and is_login("acme-inc") and not is_login("a/b") and not is_login("..")


def test_quote_command():
    assert quote_command(["git", "clone", "a b"]) == "git clone 'a b'"


def test_fake_runner_prefers_the_longest_then_the_latest_rule():
    runner = FakeRunner()
    runner.on(["git"], ok("any"))
    runner.on(["git", "fetch"], ok("old"))
    runner.on(["git", "fetch"], lambda call: fail(2, f"cwd {call.cwd}"))
    assert runner.run(["git", "status"]).stdout == "any"
    result = runner.run(["git", "fetch", "origin"], timeout=5)
    assert (result.returncode, result.stderr) == (2, "cwd None")
    assert result.args == ("git", "fetch", "origin")
    assert [call.timeout for call in runner.calls_matching(["git", "fetch"])] == [5]
    with pytest.raises(AssertionError, match="unexpected command"):
        runner.run(["gh"])


def test_fake_runner_gh_api():
    runner = FakeRunner()
    runner.on_gh_api("rate_limit", {"a": 1})
    runner.on_gh_api("repos/a/b", status=404, message="Not Found")
    assert runner.run(["gh", "api", "rate_limit"]).stdout == '{"a": 1}'
    assert runner.run(["gh", "api", "repos/a/b"]).stderr == "gh: Not Found (HTTP 404)\n"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("https://user:token@host/a/b.git", "https://<redacted>@host/a/b.git"),
        ("'HTTPS://token@host/a': 'http://u:p@q@proxy:80'",
         "'HTTPS://<redacted>@host/a': 'http://<redacted>@proxy:80'"),
        ("https://host/a?x=b@c and git@github.com:a/b.git",
         "https://host/a?x=b@c and git@github.com:a/b.git"),
    ],
)
def test_sec_6_credentials_in_urls_are_redacted(text, shown):
    assert redact_urls(text) == shown


def test_sec_6_quoted_command_shows_no_credentials():
    command = quote_command(["git", "clone", "https://user:token@host/a", "x"])
    assert command == "git clone 'https://<redacted>@host/a' x"

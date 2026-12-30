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

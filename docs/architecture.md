# mirror: architecture

This document is the module map of `mirror`. It lists every file of the project, what each file
owns, and the exact Python signatures that cross module boundaries. `requirements.md` states the
behaviour; identifiers such as `SYNC-20` refer to it.

The work is split into three implementation packages (A, B, C) with disjoint file ownership
(section 9). A signature given here is a contract: the owner implements it exactly, and the other
packages code against it before the owner has finished.

## 1. Principles

1. Runtime code uses the Python 3.11 standard library only. External programs are `git`, `gh`
   and `du`, always started through `Context.runner`.
2. No module reads global state. The home folder, working folder, environment, clock, output
   streams and command runner come from the `Context` object passed down from `cli.main`. The
   only place that touches `os.environ`, `sys.stdout`, `Path.home()` and friends is
   `core/context.py:real_context`.
3. A source is one package under `src/mirror/sources/<name>/` plus one line in
   `core/registry.py`. Code shared by sources lives in `src/mirror/core/`. `core/` never imports
   from `sources/` or `server/`, except `core/registry.py`, which imports each source package
   lazily inside `all_sources()`.
4. `server/` knows sources only through the `Source` protocol. It never imports
   `mirror.sources.github`.
5. Dependencies between packages A, B and C that would form an import cycle at start-up are
   resolved by lazy imports inside functions, or by passing callables (section 6.3).
6. All modules begin with `from __future__ import annotations`. Public dataclasses are frozen
   unless stated otherwise. Paths are `pathlib.Path`. Times inside the program are
   timezone-aware `datetime` in UTC; they become strings only at the JSON boundary.

## 2. Project tree

```text
pyproject.toml                         A
.gitignore                             A
LICENSE                                A   MIT
mirror-github.example.toml             A   content: requirements EX-1
docs/requirements.md
docs/architecture.md
src/mirror/
  __init__.py                          A   __version__ = "0.1.0"
  __main__.py                          A   raise SystemExit(main())
  cli.py                               A   top-level dispatch
  core/
    __init__.py                        A   empty
    errors.py                          A   exception types, exit codes
    runner.py                          A   Result, Runner, SubprocessRunner, git_env
    context.py                         A   Clock, SystemClock, Context, real_context
    timeutil.py                        A   UTC time helpers
    jsonio.py                          A   atomic JSON read and write
    tomlconf.py                        A   strict TOML table reader
    rootdir.py                         A   override file, root resolution
    settings.py                        A   daemon settings file mirror.toml
    schedule.py                        A   HH:MM parsing, slot arithmetic
    lock.py                            A   RunLock
    progress.py                        A   Reporter for terminal and plain streams
    progressfile.py                    A   ProgressFile writer, read_progress
    disk.py                            A   DiskMeter, DiskReading, DuMeter
    launchagent.py                     A   plist rendering
    source.py                          A   Source protocol
    registry.py                        A   source registry
    testing.py                         A   FakeRunner, FakeClock, make_context
  sources/
    __init__.py                        A   empty
    github/
      __init__.py                      A   SOURCE = GitHubSource(), created on first access
      source.py                        A   GitHubSource (implements Source)
      layout.py                        A   Layout: every path under the root
      types.py                         A   types shared by A and B
      config.py                        A   GitHubConfig, load_config
      api.py                           A   GitHub client over gh api
      scope.py                         A   scope resolution, plan building, plan text
      manifest.py                      A   Entry, Manifest
      sync.py                          A   run_sync, run_plan
      status.py                        A   status object, runs, repositories
      cli.py                           A   argparse for mirror github ...
      snapshot.py                      B   snapshot shape, summary, changes (pure)
      metadata.py                      B   refresh, budget, index, records
  server/
    __init__.py                        C   empty
    scheduler.py                       C   Scheduler
    diskcache.py                       C   CachedDiskMeter
    httpapi.py                         C   routing and handlers
    daemon.py                          C   serve(): wires scheduler and HTTP server
    commands.py                        C   serve, launchagent command entry points
tests/
  conftest.py                          A   fixtures built on core/testing.py
  core/test_runner.py                  A   also FakeRunner
  core/test_context.py                 A
  core/test_tomlconf.py                A
  core/test_rootdir.py                 A
  core/test_settings.py                A
  core/test_schedule.py                A
  core/test_jsonio_timeutil.py         A
  core/test_lock.py                    A
  core/test_progress.py                A
  core/test_progressfile.py            A
  core/test_disk.py                    A
  core/test_launchagent.py             A
  core/test_registry.py                A
  test_cli.py                          A
  github/conftest.py                   A   pretend GitHub and git for the sync-side tests
  github/test_layout_types.py          A
  github/test_config.py                A
  github/test_api.py                   A
  github/test_scope.py                 A
  github/test_plan.py                  A
  github/test_manifest.py              A
  github/test_sync.py                  A
  github/test_status.py                A
  github/test_cli.py                   A
  github/test_snapshot.py              B
  github/test_metadata.py              B
  server/test_scheduler.py             C
  server/test_diskcache.py             C
  server/test_httpapi.py               C
  server/test_daemon.py                C
  server/test_commands.py              C
```

Test folders have no `__init__.py`; `pyproject.toml` sets
`[tool.pytest.ini_options] testpaths = ["tests"]` and `addopts = "--import-mode=importlib"`.

`pyproject.toml` essentials: `[project] name = "mirror"`, `version = "0.1.0"`,
`requires-python = ">=3.11"`, `dependencies = []`, `license = "MIT"`,
`[project.scripts] mirror = "mirror.cli:main"`, `[build-system] requires = ["hatchling"]`,
`build-backend = "hatchling.build"`, `[tool.hatch.build.targets.wheel] packages = ["src/mirror"]`,
`[dependency-groups] dev = ["pytest>=8"]`.

## 3. core/

### 3.1 core/errors.py

```python
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CANNOT_RUN = 2

class MirrorError(Exception):
    """Base of all errors the CLI turns into `mirror: error: <message>` and exit code 2."""
    exit_code: int = EXIT_CANNOT_RUN

class ConfigError(MirrorError): ...        # bad or missing config, override file, settings file
class ToolError(MirrorError): ...          # gh or git missing, gh not authenticated
class ManifestError(MirrorError): ...      # unreadable manifest
class UsageError(MirrorError): ...         # bad option value found after argparse

class LockBusy(MirrorError):
    def __init__(self, message: str, *, kind: str | None, pid: int | None) -> None: ...
    kind: str | None
    pid: int | None
```

### 3.2 core/runner.py

```python
@dataclass(frozen=True)
class Result:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float = 0.0

    @property
    def ok(self) -> bool: ...              # returncode == 0

TraceHook = Callable[[Result, Path | None], None]   # called after every command with (result, cwd)

class Runner(Protocol):
    trace: TraceHook | None                # may be reassigned at any time
    def run(self, args: Sequence[str], *, cwd: Path | None = None,
            env: Mapping[str, str] | None = None,
            timeout: float | None = None) -> Result: ...

class SubprocessRunner:
    """Runner over subprocess. Thread-safe. Never raises for command outcomes. Each command runs
    in its own session: Ctrl-C reaches only `mirror`, a timeout ends the whole process group."""
    def __init__(self, trace: TraceHook | None = None) -> None: ...
    trace: TraceHook | None
    def run(self, args, *, cwd=None, env=None, timeout=None) -> Result: ...

RC_NOT_FOUND = 127     # the program could not be started; stderr is "program not found: <name>"
RC_TIMEOUT = 124       # ended by timeout; stderr is "timed out after <N> s"

def git_env(ctx: Context) -> dict[str, str]: ...
    # copy of ctx.environ plus GIT_TERMINAL_PROMPT=0 and the default GIT_SSH_COMMAND (SYNC-8)

def redact_urls(text: str) -> str: ...               # SEC-6: hides user:password@ in every URL
def quote_command(args: Sequence[str]) -> str: ...   # for display: redact_urls, then shlex.join
```

Rules: every call site passes `env=dict(ctx.environ)` or `env=git_env(ctx)` explicitly, so the
environment always comes from the context. `SubprocessRunner` falls back to the process
environment only when `env` is None. stdout and stderr are decoded as UTF-8 with `errors="replace"`.
stdin is `DEVNULL`. The trace hook is called from the thread that ran the command; hooks must be
thread-safe.

### 3.3 core/context.py

```python
class Clock(Protocol):
    def now(self) -> datetime: ...            # aware, UTC
    def monotonic(self) -> float: ...         # seconds, for elapsed time
    def sleep(self, seconds: float) -> None: ...
    def local_zone(self) -> tzinfo: ...       # the machine's local time zone

class SystemClock:                            # implements Clock with the real system
    ...

@dataclass
class Context:
    runner: Runner
    stdout: TextIO
    stderr: TextIO
    home: Path
    cwd: Path
    environ: Mapping[str, str]
    clock: Clock
    executable: Path | None = None            # absolute path of the running `mirror` command
    pid: int = 0                              # this process's pid

    def config_dir(self) -> Path: ...         # home / ".config" / "databeets"
    def out(self, text: str = "") -> None: ...        # write line to stdout and flush
    def warn(self, text: str) -> None: ...            # "warning: <text>" to stderr
    def error(self, text: str) -> None: ...           # "mirror: error: <text>" to stderr

def real_context() -> Context: ...
    # SubprocessRunner, sys.stdout/stderr, Path.home(), Path.cwd(), os.environ, SystemClock,
    # executable from sys.argv[0] when its file name is "mirror" (resolved; falls back to
    # shutil.which("mirror"); else None),
    # pid from os.getpid().
```

`Context` is not frozen: the CLI sets `ctx.runner.trace` for `--verbose`.

### 3.4 core/timeutil.py

```python
def utc_iso(dt: datetime) -> str: ...            # "2026-10-25T13:15:00Z"
def utc_stamp(dt: datetime) -> str: ...          # "20261025T131500Z"
def parse_utc(text: str | None) -> datetime | None: ...
    # accepts "...Z" and "+00:00" forms; None or "" gives None; raises ValueError otherwise
def format_elapsed(seconds: float) -> str: ...   # "6:41", "1:02:03"  (GEN-12)
def format_size_kib(kib: int) -> str: ...        # "2.3 GiB", "512.0 MiB", "900 KiB"  (GEN-11)
```

### 3.5 core/jsonio.py

```python
def read_json(path: Path) -> Any: ...
    # raises FileNotFoundError when missing, ValueError(with path) when not valid JSON
def read_json_or(path: Path, default: Any) -> Any: ...   # default when missing or invalid
def write_json_atomic(path: Path, data: Any) -> None: ...
    # creates parent folders; temp file "<name>.tmp.<pid>.<thread id>" in the same folder;
    # indent=2, sort_keys=True, ensure_ascii=False, trailing newline; fsync, os.replace, fsync of the folder
def write_text_atomic(path: Path, text: str) -> None: ...
```

### 3.6 core/tomlconf.py

Strict reader used by every config file.

```python
class Table:
    """One TOML table with a record of which keys were consumed."""
    def __init__(self, data: Mapping[str, Any], *, file: Path, name: str) -> None: ...
    file: Path
    name: str                                   # "" for the document root, else "mirror", "orgs.acme"
    def keys(self) -> list[str]: ...
    def has(self, key: str) -> bool: ...
    def table(self, key: str, *, required: bool = False) -> Table: ...      # empty Table when absent
    def tables(self, key: str) -> dict[str, Table]: ...                     # table of tables, e.g. orgs
    def string(self, key: str, default: str | None = None, *,
               choices: Sequence[str] | None = None, required: bool = False) -> str: ...
        # absent without a default (None) is an error, as with required=True
    def integer(self, key: str, default: int, *, minimum: int | None = None,
                maximum: int | None = None) -> int: ...
    def number(self, key: str, default: float, *, minimum: float | None = None) -> float: ...
    def boolean(self, key: str, default: bool) -> bool: ...
    def string_list(self, key: str, default: Sequence[str] = ()) -> tuple[str, ...]: ...
    def string_or_list(self, key: str, default: Sequence[str]) -> tuple[str, ...]: ...
    def finish(self) -> None: ...               # raises ConfigError for any key never asked for,
                                                # here or in a sub-table handed out by this one

def load_toml(path: Path) -> Table: ...         # raises ConfigError (missing file, bad TOML)
```

Every getter raises `ConfigError` with the message
`<file name>: [<table>] <key>: <problem>`; `finish` raises
`<file name>: unknown key [<table>] <key>` or `<file name>: unknown section [<name>]`. `integer`
and `number` reject `bool`. `number` returns an `int` when the TOML value is an integer.

### 3.7 core/rootdir.py

```python
ENV_FILE_NAME = "mirror.env"
ROOT_VARIABLE = "MIRROR_ROOT"

@dataclass(frozen=True)
class RootResolution:
    root: Path
    origin: str                   # "override file" | "environment" | "config"
    files_read: tuple[Path, ...]  # the override file when it exists

def read_env_file(path: Path, home: Path) -> dict[str, str]: ...
    # {} when the file is missing; keys normalised to "ROOT"; raises ConfigError "<path>:<line>: ..."
def resolve_root(config_value: str, ctx: Context) -> RootResolution: ...   # CFG-15..17
```

### 3.8 core/settings.py

```python
DEFAULT_PORT = 4280
SETTINGS_FILE_NAME = "mirror.toml"

@dataclass(frozen=True)
class Settings:
    port: int = DEFAULT_PORT
    path: Path | None = None      # the file, when it exists

def load_settings(ctx: Context) -> Settings: ...   # CFG-25; raises ConfigError
```

### 3.9 core/schedule.py

```python
def parse_schedule(values: Sequence[str]) -> tuple[str, ...]: ...
    # validates "HH:MM", removes duplicates, sorts; raises ValueError naming the bad value
def slot_instant(day: date, hhmm: str, zone: tzinfo) -> datetime: ...   # aware UTC
def slots_between(schedule: Sequence[str], after: datetime, until: datetime,
                  zone: tzinfo) -> list[tuple[datetime, str]]: ...
    # slots s with after < s <= until, ascending, as (UTC instant, "HH:MM")
def next_slot(schedule: Sequence[str], after: datetime, zone: tzinfo) -> datetime | None: ...
    # first slot strictly after `after`; None for an empty schedule
def missed_slot(schedule: Sequence[str], last_started: datetime | None, now: datetime,
                zone: tzinfo) -> tuple[datetime, str] | None: ...
    # DMN-13: the most recent slot of the 24 hours before `now`, when it is later than
    # `last_started` (None: no sync was ever recorded); None when there is nothing to catch up on
```

### 3.10 core/lock.py

```python
class RunLock:
    """Exclusive non-blocking flock on a file (LOCK-2). Usable as a context manager."""
    def __init__(self, path: Path, *, kind: str, label: str, ctx: Context) -> None: ...
        # label is the command prefix for messages, e.g. "mirror github"
    def acquire(self) -> None: ...     # raises LockBusy with the message of LOCK-3
    def release(self) -> None: ...     # idempotent
    def __enter__(self) -> RunLock: ...
    def __exit__(self, *exc: object) -> None: ...
```

### 3.11 core/progress.py

```python
@dataclass
class ProgressState:
    done: int = 0
    total: int = 0
    failed: int = 0
    current: str = ""               # "clone acme/api" for sync, "acme/api" for metadata
    elapsed_seconds: float = 0.0
    requests: int = 0               # metadata only
    request_limit: int = 0          # metadata only

def sync_progress_line(state: ProgressState) -> str: ...       # OUT-2
def metadata_progress_line(state: ProgressState) -> str: ...   # OUT-3

class Reporter:
    """Per-item lines plus a progress line. Thread-safe. Terminal or plain by stream.isatty()."""
    def __init__(self, ctx: Context, *, formatter: Callable[[ProgressState], str],
                 quiet: bool = False, every_items: int = 25, every_seconds: float = 15.0) -> None: ...
    state: ProgressState
    def start(self, total: int) -> None: ...
    def line(self, text: str) -> None: ...            # an item line; suppressed by quiet
    def always(self, text: str) -> None: ...          # printed even when quiet (e.g. --diff lines)
    def warn(self, text: str) -> None: ...            # ctx.warn without garbling the progress line
    def begin(self, current: str) -> None: ...        # an item started
    def end(self, *, failed: bool = False) -> None: ...   # an item ended: done += 1
    def set_requests(self, spent: int, limit: int) -> None: ...
    def tick(self) -> None: ...                       # redraw or emit by time; safe to call often
    def finish(self, summary: str) -> None: ...       # clears the progress line, prints summary
```

The reporter has no thread. Whoever waits for the workers calls `tick()` at least once a second
(OUT-4), for example between `concurrent.futures.wait(..., timeout=1)` calls.

### 3.12 core/progressfile.py

```python
def pid_alive(pid: int) -> bool: ...       # os.kill(pid, 0); PermissionError counts as alive

class ProgressFile:
    """Writes progress.json (PROG). Thread-safe; throttled to one write a second."""
    def __init__(self, path: Path, *, kind: str, ctx: Context) -> None: ...
    def start(self, *, phase: str) -> None: ...                 # writes at once
    def set_phase(self, phase: str, *, total: int) -> None: ...  # resets done/failed; writes at once
    def update(self, *, done: int | None = None, failed: int | None = None,
               current: str | None = None, github_requests: int | None = None,
               total: int | None = None) -> None: ...            # throttled
    def close(self) -> None: ...                                 # removes the file; idempotent

def read_progress(path: Path, *, alive: Callable[[int], bool] = pid_alive) -> dict[str, Any] | None: ...
    # the file's object, or None when missing, invalid, or its pid is not alive (PROG-6)
```

`phase` is `scope`, `retire`, `git` or `metadata` (PROG-2). In `update`, None leaves a field as it
is. A change held back by the throttle is written by the next `update()` call after the second has
passed, so a waiting caller calls `update()` without arguments along with `Reporter.tick()`.

### 3.13 core/disk.py

```python
@dataclass(frozen=True)
class DiskReading:
    bytes_by_path: Mapping[str, int]     # str(path) -> bytes, only for paths that were measured
    measured_at: datetime

class DiskMeter(Protocol):
    def measure(self, key: str, paths: Sequence[Path]) -> DiskReading | None: ...
        # key identifies the caller (the source name); None means "not measured yet"

class DuMeter:
    """Synchronous: runs `du -sk` on every call (STAT-7)."""
    def __init__(self, ctx: Context, *, timeout: float = 600.0) -> None: ...
    def measure(self, key: str, paths: Sequence[Path]) -> DiskReading | None: ...
```

`DuMeter.measure` drops paths that do not exist, returns a reading with an empty mapping when
none is left, and never raises.

### 3.14 core/launchagent.py

```python
DAEMON_LABEL = "xyz.databeets.mirror"
FIXED_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

def source_label(source: str) -> str: ...            # "xyz.databeets.mirror.github"
def launch_path(executable: Path) -> str: ...        # LA-5: folder of the executable, then FIXED_PATH
def log_paths(home: Path, stem: str) -> tuple[Path, Path]: ...
    # (<home>/Library/Logs/databeets/<stem>.out.log, ...err.log)

def render_daemon_plist(*, executable: Path, home: Path, configs: Mapping[str, Path],
                        port: int | None, extra_env: Mapping[str, str]) -> str: ...     # LA-2
def render_schedule_plist(*, source: str, executable: Path, home: Path,
                          program_args: Sequence[str], schedule: Sequence[str],
                          extra_env: Mapping[str, str]) -> str: ...                      # LA-3
def install_hints(*, label: str, command: str, kickstart: bool) -> str: ...               # LA-7
```

Rendering uses `plistlib.dumps(..., sort_keys=True)` decoded as UTF-8. `configs` is rendered in
source-name order. `program_args` are the arguments after the executable. The renderers set `PATH`
themselves; `extra_env` holds only the additions. A plist ends with a newline, the text of
`install_hints` does not.

### 3.15 core/source.py

```python
class Source(Protocol):
    name: str                      # "github"; also the CLI word
    title: str                     # "GitHub repositories"
    item_kinds: tuple[str, ...]    # collections served under /sources/<name>/<kind>: ("repositories",)

    def main(self, argv: Sequence[str], ctx: Context) -> int: ...
        # runs `mirror <name> <argv...>`; returns the exit code; prints its own errors

    def find_config(self, ctx: Context, explicit: Path | None = None) -> Path | None: ...
        # the config file by the search order; None when none exists; explicit is returned as is

    def schedule(self, ctx: Context, config_path: Path) -> tuple[str, ...]: ...
        # raises ConfigError

    def sync_args(self, config_path: Path) -> list[str]: ...
        # arguments after the executable for a scheduled sync:
        # ["github", "sync", "--config", "<absolute path>"]

    def launch_env(self, ctx: Context, config_path: Path) -> dict[str, str]: ...
        # extra EnvironmentVariables for a plist (LA-5); raises ConfigError

    def status(self, ctx: Context, config_path: Path | None, *, disk: DiskMeter,
               only: str | None = None) -> dict[str, Any]: ...
        # the source status object (STAT-3); never raises for config or manifest problems;
        # `only` narrows to one sub-unit (for github: an org alias)

    def render_status(self, status: Mapping[str, Any]) -> list[str]: ...
        # the text lines of STAT-9 / STAT-11 for a status object

    def list_runs(self, ctx: Context, config_path: Path, *, limit: int,
                  kind: str | None = None) -> list[dict[str, Any]]: ...
        # raises ConfigError; ValueError for an unknown kind

    def get_run(self, ctx: Context, config_path: Path, run_id: str) -> dict[str, Any] | None: ...

    def list_items(self, ctx: Context, config_path: Path, kind: str,
                   filters: Mapping[str, str]) -> list[dict[str, Any]]: ...
        # raises ValueError for an invalid filter value (HTTP 400), ConfigError (HTTP 409)
```

### 3.16 core/registry.py

```python
def all_sources() -> dict[str, Source]: ...     # name -> source, sorted by name
def get_source(name: str) -> Source | None: ...
```

`all_sources` holds the one line per source:

```python
def all_sources() -> dict[str, Source]:
    from mirror.sources.github import SOURCE as github     # one line per source
    return {s.name: s for s in sorted([github], key=lambda s: s.name)}
```

### 3.17 core/testing.py

Test doubles shipped inside the package so that all three packages use the same ones. Standard
library only.

```python
@dataclass(frozen=True)
class Call:
    args: tuple[str, ...]
    cwd: Path | None
    env: Mapping[str, str] | None
    timeout: float | None = None

Responder = Result | Callable[[Call], Result]

class FakeRunner:
    """Runner double. Matches a call to the registered rule with the longest argument prefix;
    among equal lengths the rule registered last wins. An unmatched call raises AssertionError."""
    def __init__(self) -> None: ...
    trace: TraceHook | None
    calls: list[Call]
    def on(self, prefix: Sequence[str], responder: Responder) -> None: ...
    def on_gh_api(self, path: str, data: Any = None, *, status: int | None = None,
                  message: str = "") -> None: ...
        # registers ["gh", "api", path]; data is JSON-encoded to stdout; with status set the
        # call fails with stderr "gh: <message> (HTTP <status>)" and returncode 1
    def run(self, args, *, cwd=None, env=None, timeout=None) -> Result: ...
    def calls_matching(self, prefix: Sequence[str]) -> list[Call]: ...

def ok(stdout: str = "", stderr: str = "") -> Result: ...
def fail(returncode: int = 1, stderr: str = "", stdout: str = "") -> Result: ...

class FakeClock:
    """Clock double. sleep() advances the time and never blocks."""
    def __init__(self, start: datetime, zone: tzinfo = timezone.utc) -> None: ...
    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
    def local_zone(self) -> tzinfo: ...
    def advance(self, seconds: float) -> None: ...
    def set(self, when: datetime) -> None: ...    # wall clock only; monotonic() is unchanged

def make_context(tmp_path: Path, *, runner: FakeRunner | None = None,
                 clock: FakeClock | None = None, environ: Mapping[str, str] | None = None,
                 tty: bool = False) -> Context: ...
    # home = tmp_path/"home", cwd = tmp_path/"cwd" (both created), stdout and stderr are
    # io.StringIO objects (isatty() returns `tty`), executable = Path("/opt/mirror/bin/mirror"),
    # pid = os.getpid(), clock defaults to FakeClock(2026-10-25T13:15:00Z)
```

`tests/conftest.py` provides the fixtures `runner` (a `FakeRunner`), `clock` (a `FakeClock`) and
`ctx` (from `make_context` with those two).

## 4. cli.py (top level)

```python
def main(argv: Sequence[str] | None = None, ctx: Context | None = None) -> int: ...
```

Behaviour: build `real_context()` when `ctx` is None; `argv` defaults to `sys.argv[1:]`. Dispatch
on the first word:

| First word | Handled by |
| --- | --- |
| `--version` | prints `mirror <__version__>` |
| `sources` | prints the registry |
| `status` | `status_command(argv[1:], ctx)` in this file |
| `serve` | `mirror.server.commands.serve_command(argv[1:], ctx)` (imported inside the branch) |
| `launchagent` | `mirror.server.commands.launchagent_command(argv[1:], ctx)` (imported inside the branch) |
| a source name | `source.main(argv[1:], ctx)` |
| anything else | usage text to stderr, exit 2 |

`main` catches `MirrorError` (prints with `ctx.error`, returns its `exit_code`) and
`KeyboardInterrupt` outside a run (returns 1). argparse usage errors exit 2 as argparse does.

```python
def parse_source_configs(values: Sequence[str]) -> dict[str, Path]: ...
    # ["github=/x/mirror-github.toml"] -> {"github": Path(...)}; raises UsageError (CLI-4)
def all_status(ctx: Context, configs: Mapping[str, Path], *, disk: DiskMeter) -> dict[str, Any]: ...
    # the object of API-10: generated_at, version, sources{name: source.status(...)}
def status_command(argv: Sequence[str], ctx: Context) -> int: ...
```

`all_status` is the one function behind `mirror status --json` and `GET /api/v1/status`. For each
source it calls `source.find_config(ctx, configs.get(name))` and `source.status(...)`.

## 5. sources/github/ (package A part)

### 5.1 layout.py

```python
STATE_DIR_NAME = ".github"
RETIRED_DIR_NAME = "_retired"

@dataclass(frozen=True)
class Layout:
    root: Path
    @property
    def state_dir(self) -> Path: ...        # root/.github
    @property
    def manifest_path(self) -> Path: ...
    @property
    def runs_dir(self) -> Path: ...
    @property
    def metadata_dir(self) -> Path: ...
    @property
    def index_path(self) -> Path: ...
    @property
    def lock_path(self) -> Path: ...
    @property
    def progress_path(self) -> Path: ...
    @property
    def tmp_dir(self) -> Path: ...
    @property
    def retired_dir(self) -> Path: ...
    @property
    def readme_path(self) -> Path: ...
    def org_dir(self, alias: str) -> Path: ...
    def clone_path(self, alias: str, name: str) -> Path: ...
    def tmp_clone_path(self, alias: str, name: str) -> Path: ...
    def retired_path(self, alias: str, name: str) -> Path: ...
    def snapshot_path(self, alias: str, name: str) -> Path: ...
        # the methods that take an alias raise ValueError for an unsafe alias or name (LAY-6)
    def new_run_record_path(self, started: datetime, *, kind: str) -> Path: ...
        # kind "sync" or "metadata"; applies the suffix rule of LAY-5
    def ensure(self) -> None: ...           # creates root and state folder, writes README.md once

README_TEXT: str                            # the text of LAY-4
```

### 5.2 types.py

Types that both A and B use. Owned by A so that B and A never wait for each other's modules.

```python
@dataclass(frozen=True)
class MetadataOptions:
    org: str | None = None
    only: str | None = None
    limit: int | None = None
    tier: str = "core"                # "core" | "full"
    max_age_days: float = 7
    budget: int = 1500
    workers: int = 4
    force: bool = False
    diff: bool = False
    quiet: bool = False
    verbose: bool = False
    trigger: str = "command"          # "command" | "sync"

@dataclass
class MetadataResult:
    counts: dict[str, int]            # refreshed, skipped_fresh, skipped_budget, failed, not_cloned
    github_requests: int
    request_limit: int | None
    failures: list[dict[str, str]]    # [{"name", "message"}]
    stopped: str | None
    record_path: Path | None
    exit_status: int                  # 0 or 1

class MetadataStep(Protocol):
    def __call__(self, ctx: Context, config: GitHubConfig, manifest: Manifest, github: GitHub,
                 options: MetadataOptions, *, progress: ProgressFile,
                 cancel: threading.Event) -> MetadataResult: ...

class MetadataPlanLine(Protocol):
    def __call__(self, ctx: Context, config: GitHubConfig, keys: Sequence[str]) -> str: ...
        # the last line of the plan output (PLAN-7, BUD-9) for the candidate keys

ALIAS_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
REPO_NAME_PATTERN = r"^[A-Za-z0-9._-]+$"
LOGIN_PATTERN = r"^[A-Za-z0-9-]+$"

def is_alias(text: str) -> bool: ...                  # CFG-8
def is_repo_name(text: str) -> bool: ...              # GH-8; False for "." and ".."
def is_login(text: str) -> bool: ...                  # GH-8
def key_matches(only: str, key: str) -> bool: ...     # CLI-7: "name" or "alias/name", case-insensitive
def split_key(key: str) -> tuple[str, str]: ...       # "acme/api" -> ("acme", "api")
```

### 5.3 config.py

```python
CONFIG_FILE_NAME = "mirror-github.toml"

@dataclass(frozen=True)
class OrgConfig:
    alias: str
    github: str
    mode: str                          # "explicit" | "all-non-archived"
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    allow_large: tuple[str, ...]
    include_forks: bool

@dataclass(frozen=True)
class MetadataConfig:
    enabled: bool
    tier: str
    max_age_days: float
    budget: int
    workers: int

@dataclass(frozen=True)
class GitHubConfig:
    path: Path                         # absolute path of the config file
    files_read: tuple[Path, ...]
    root: Path
    root_from: str                     # "override file" | "environment" | "config"
    workers: int
    clone: str                         # "blobless" | "shallow" | "full"
    size_cap_mb: int
    schedule: tuple[str, ...]
    rate_sleep_seconds: float
    transport: str                     # "ssh" | "https"
    orgs: Mapping[str, OrgConfig]      # alias -> org, in alias order (case-insensitive sort)
    roster_path: str
    metadata: MetadataConfig

    @property
    def layout(self) -> Layout: ...

def search_paths(ctx: Context) -> list[Path]: ...                    # CFG-2, without --config
def find_config(ctx: Context, explicit: Path | None = None) -> Path | None: ...
def load_config(ctx: Context, explicit: Path | None = None) -> GitHubConfig: ...
    # raises ConfigError (not found, invalid, root unresolved)
def config_to_dict(config: GitHubConfig) -> dict[str, Any]: ...      # the object of CFG-30
```

### 5.4 api.py

```python
@dataclass(frozen=True)
class ApiResponse:
    ok: bool
    status: int | None           # HTTP status of a failure when known; 200 on success
    data: Any                    # parsed JSON on success, else None
    message: str                 # GitHub's message on failure, else ""
    rate_limited: bool           # GH-4

class GitHubError(Exception):
    """A read that the caller cannot continue without."""
    def __init__(self, note: str, response: ApiResponse) -> None: ...
    note: str                    # the error note of GH-7
    response: ApiResponse

class GitHub:
    """Counts and performs `gh api` reads. Thread-safe."""
    def __init__(self, ctx: Context, *, timeout: float = 60.0) -> None: ...
    @property
    def requests(self) -> int: ...                       # invocations so far
    def get(self, path: str, *, jq: str | None = None) -> ApiResponse: ...     # one request
    def get_pages(self, path: str, *, jq: str | None = None,
                  items: str | None = None, page_size: int = 100) -> ApiResponse: ...
        # GH-5: appends per_page=<page_size>&page=N; concatenates the pages into data (a list);
        # `items` names the list inside each page object ("environments"); stops at the first
        # failed page and returns that failure
    def user(self) -> ApiResponse: ...                   # `user`, read once per GitHub object
    def check_auth(self) -> None: ...                    # GH-1; raises ToolError; not counted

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

class InvalidRepoError(Exception):                       # GH-8
    name: str
    owner: str
    note: str                                            # "repository skipped: invalid name ..."

@dataclass(frozen=True)
class OrgListing:
    repos: list[RepoInfo]
    invalid: list[InvalidRepoError]
    public_only: bool = False                            # read from users/{org}/repos

def repo_info(obj: Mapping[str, Any]) -> RepoInfo: ...   # raises InvalidRepoError
def error_note(response: ApiResponse) -> str: ...        # GH-7
def list_org_repos(github: GitHub, org: str) -> OrgListing: ...         # SCOPE-1; raises GitHubError
def lookup_repo(github: GitHub, org: str, name: str) -> RepoInfo | None: ...
    # SCOPE-3 without the owner check: None for 404; raises GitHubError for other failures
    # and InvalidRepoError
def check_git(ctx: Context) -> None: ...                 # raises ToolError when git is missing
```

`get` builds `["gh", "api", path]` plus `["--jq", jq]` when given, and runs it with
`env=dict(ctx.environ)`.

### 5.5 manifest.py

```python
STATUSES = ("cloned", "fetched", "up_to_date", "dirty", "diverged", "failed",
            "skipped_large", "retired")

@dataclass
class Entry:                           # mutable; field names equal the JSON keys of MAN-1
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
    def key(self) -> str: ...          # "<alias>/<name>"
    @property
    def retired(self) -> bool: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Entry: ...   # unknown keys ignored, missing keys defaulted

class Manifest:
    """In-memory manifest with a lock; every public method is thread-safe."""
    def __init__(self, path: Path, entries: Mapping[str, Entry] | None = None) -> None: ...
    path: Path
    @classmethod
    def load(cls, path: Path, *, warn: Callable[[str], None] | None = None) -> Manifest: ...
        # empty when missing; raises ManifestError; tells warn about skipped entries (MAN-8)
    def save(self, now: datetime) -> None: ...          # MAN-1, atomic
    def get(self, key: str) -> Entry | None: ...        # case-insensitive; the stored object, not a copy
    def put(self, entry: Entry) -> None: ...            # replaces an entry with the same key, case-insensitively
    def remove(self, key: str) -> None: ...
    def entries(self, *, alias: str | None = None, include_retired: bool = True) -> list[Entry]: ...
        # sorted by key, case-insensitively
    def aliases(self) -> list[str]: ...

def has_clone(entry: Entry | None, layout: Layout) -> bool: ...   # PLAN-1
```

A worker thread that changes an entry while other threads save works on a copy
(`dataclasses.replace(entry)`) and calls `put`, so that no save sees a half-changed entry.

### 5.6 scope.py

```python
@dataclass(frozen=True)
class ScopeRepo:
    alias: str
    info: RepoInfo
    large: bool                        # over the cap and not in allow_large
    @property
    def key(self) -> str: ...

@dataclass
class OrgScope:
    alias: str
    org: str
    mode: str
    readable: bool = True
    error: str | None = None                         # error note when unreadable
    repos: dict[str, ScopeRepo] = field(default_factory=dict)       # lower-case name -> repo in scope
    listing: dict[str, RepoInfo] = field(default_factory=dict)      # lower-case name -> every listed repo
    not_on_github: list[tuple[str, str]] = field(default_factory=list)   # (name, note or "")
    renamed: list[tuple[str, str]] = field(default_factory=list)         # (asked, answered)
    invalid: dict[str, str] = field(default_factory=dict)                # lower-case name -> note (GH-8)
    public_only: bool = False                                            # SCOPE-1

def resolve_org(github: GitHub, org: OrgConfig, *, size_cap_mb: int) -> OrgScope: ...   # SCOPE-6, never raises
def resolve_scope(github: GitHub, config: GitHubConfig, *,
                  org: str | None = None) -> dict[str, OrgScope]: ...    # alias -> scope, alias order
def out_of_scope_reason(entry: Entry, config: GitHubConfig,
                        scope: OrgScope | None) -> str: ...              # SCOPE-9

ACTIONS = ("clone", "fetch", "up_to_date", "skip_large", "retire", "drop")

@dataclass(frozen=True)
class PlanItem:
    key: str                           # manifest key when an entry exists, else GitHub's spelling
    alias: str
    name: str
    action: str                        # one of ACTIONS
    reason: str = ""                   # for retire
    info: RepoInfo | None = None       # None for retire/drop of repositories GitHub no longer lists

@dataclass
class OrgPlan:
    alias: str
    scope: OrgScope | None             # None for an alias removed from the config
    items: list[PlanItem]
    retire_count: int                  # R of RET-5
    entry_count: int                   # E of RET-5
    guard_tripped: bool

@dataclass
class Plan:
    orgs: dict[str, OrgPlan]           # alias order
    def items(self, action: str | None = None) -> list[PlanItem]: ...
    def operations(self, *, force_retire: bool = False, only: str | None = None,
                   limit: int | None = None) -> list[PlanItem]: ...        # SYNC-3
    def keys_in_scope(self) -> list[str]: ...      # keys with action clone, fetch, up_to_date, skip_large

def needs_fetch(entry: Entry, info: RepoInfo) -> bool: ...                 # FETCH-1
def guard_trips(retire_count: int, entry_count: int) -> bool: ...          # RET-5
def build_plan(config: GitHubConfig, manifest: Manifest, scopes: Mapping[str, OrgScope], *,
               org: str | None = None) -> Plan: ...                        # PLAN-1..4, SCOPE-10
def render_plan(plan: Plan, config: GitHubConfig, *, verbose: bool, github_requests: int,
                metadata_line: str) -> list[str]: ...                      # PLAN-6
```

### 5.7 sync.py

```python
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

def run_plan(ctx: Context, config: GitHubConfig, *, org: str | None, verbose: bool,
             metadata_line: MetadataPlanLine) -> int: ...                  # PLAN-5
def run_sync(ctx: Context, config: GitHubConfig, options: SyncOptions, *,
             metadata_step: MetadataStep | None) -> int: ...               # SYNC-1; returns the exit code

# Building blocks, public for tests:
def parse_remote(url: str) -> tuple[str, str] | None: ...                  # (owner, name) lower-cased; SYNC-15
def detect_clone_mode(ctx: Context, path: Path) -> str: ...                # SYNC-16
def clone_repo(ctx: Context, config: GitHubConfig, entry: Entry, info: RepoInfo) -> str: ...
    # performs clone or adoption; updates entry; returns "cloned" | "adopted" | "dirty" | "diverged" | "failed"
def fetch_repo(ctx: Context, layout: Layout, entry: Entry, info: RepoInfo) -> str: ...
    # SYNC-20; updates entry; returns "fetched" | "dirty" | "diverged" | "failed"
def retire_repo(ctx: Context, layout: Layout, entry: Entry, reason: str) -> str: ...
    # RET-1..3; updates entry; returns "retired" | "failed"
def sync_summary_line(record: Mapping[str, Any], record_path: Path | None) -> str: ...   # OUT-8
```

`run_sync` owns the lock, the `ProgressFile`, the `Reporter`, the signal handling (a
`threading.Event` set by SIGINT and SIGTERM handlers, passed to the metadata step as `cancel`),
the worker pool (`concurrent.futures.ThreadPoolExecutor`), the manifest saves and the run record.
When `metadata_step` is None the metadata step is treated as skipped (the run record's `metadata`
is null).

### 5.8 status.py

```python
def source_status(ctx: Context, config_path: Path | None, *, disk: DiskMeter,
                  org: str | None = None,
                  warn: Callable[[str], None] | None = None) -> dict[str, Any]: ...   # STAT-3..8
def render_status(status: Mapping[str, Any]) -> list[str]: ...         # STAT-9, STAT-11 one-liners
def list_runs(layout: Layout, *, limit: int, kind: str | None = None) -> list[dict[str, Any]]: ...  # API-14
def get_run(layout: Layout, run_id: str) -> dict[str, Any] | None: ... # API-15, validates the id
def list_repositories(manifest: Manifest, *, org: str | None = None,
                      status: str | None = None) -> list[dict[str, Any]]: ...   # API-16; ValueError on bad status
RUN_ID_PATTERN = r"^(metadata-)?[0-9]{8}T[0-9]{6}Z(-[0-9]+)?$"
```

`source_status` asks `disk.measure("github", [org dirs..., retired dir, state dir])` and treats
`None` as "not measured".

### 5.9 source.py and __init__.py

```python
class GitHubSource:                       # implements core.source.Source
    name = "github"
    title = "GitHub repositories"
    item_kinds = ("repositories",)
    # main -> cli.main; find_config -> config.find_config; schedule -> load_config(...).schedule;
    # sync_args -> ["github", "sync", "--config", str(config_path)];
    # launch_env -> {"MIRROR_ROOT": <value>} when root_from == "environment", else {};
    # status -> status.source_status(..., org=only); render_status -> status.render_status;
    # list_runs / get_run -> status.list_runs / status.get_run with the config's layout;
    # list_items("repositories", filters) -> status.list_repositories(org=..., status=...)
```

`sources/github/__init__.py` creates `SOURCE = GitHubSource()` on first access, through a module
`__getattr__` that imports `source.py`. `from mirror.sources.github import SOURCE` works as usual,
while importing one module of the package (for example `config`) does not import the rest.
`GitHubSource` imports `cli` inside `main` to keep the registry import cheap.

### 5.10 cli.py (github)

```python
def build_parser() -> argparse.ArgumentParser: ...       # prog "mirror github"
def main(argv: Sequence[str], ctx: Context) -> int: ...
```

Dispatch:

| Command | Calls |
| --- | --- |
| `plan` | `sync.run_plan(..., metadata_line=metadata.plan_line)` |
| `sync` | `sync.run_sync(..., metadata_step=metadata.run_metadata)` |
| `metadata` | `metadata.metadata_command(ctx, config, options)` |
| `status` | `status.source_status` with `DuMeter(ctx)`; prints JSON or `render_status` |
| `config` | `config.config_to_dict`; prints JSON or text |
| `launchagent` | `mirror.server.commands.source_launchagent_command(SOURCE, config_path, ctx)` |

`metadata` (package B) and `mirror.server.commands` (package C) are imported inside the branch
that needs them. `main` sets `ctx.runner.trace` for `--verbose` (OUT-7; for the `metadata`
command the hook prints no output, META-10). `main` lets `MirrorError` propagate to the
top-level `cli.main`.

## 6. sources/github/ (package B part)

### 6.1 snapshot.py

Pure functions: no I/O, no clock, no runner. Everything here is testable with literals.

```python
CORE_ESTIMATE = 4
FULL_ESTIMATE = 11
CATALOG_FILES = ("catalog-info.yaml", "catalog-info.yml", ".github/dependabot.yml",
                 "renovate.json", "CODE_OF_CONDUCT.md", "SECURITY.md", "README.md")
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")

def estimate(tier: str) -> int: ...
def repository_section(obj: Mapping[str, Any]) -> dict[str, Any]: ...            # SNAP-3
def strip_urls(value: Any) -> Any: ...                                           # SNAP-5: drops url and *_url keys at every depth
def rules_section(rules: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]: ...   # SNAP-6
def teams_section(teams: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]: ...   # SNAP-7
def team_levels(teams: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]: ...
    # raw team objects -> {"admin_teams": [...], "maintain_teams": [...], "push_teams": [...]}  (SNAP-8)
def redact_webhook_url(url: str | None) -> str: ...                              # SEC-3
def webhooks_section(hooks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]: ...   # SNAP-10
def collaborators_section(users: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]: ...
def codeowners_errors_section(answer: Mapping[str, Any]) -> dict[str, Any]: ...  # SNAP-11
def parse_codeowners(text: str) -> tuple[int, list[str]]: ...                    # (rule lines, owners)
def find_codeowners(paths: Sequence[str]) -> str | None: ...                     # first of CODEOWNERS_PATHS present
def clone_section(paths: Sequence[str], codeowners_path: str | None,
                  codeowners_text: str | None) -> dict[str, Any]: ...            # SNAP-12
def summarize(snapshot: Mapping[str, Any], *, protection_state: str, rules_state: str,
              levels: Mapping[str, list[str]] | None) -> dict[str, Any]: ...     # SUM-1..3
    # states are "yes" | "no" | "unknown"; levels is None when teams could not be read
def diff_snapshots(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> list[str]: ...   # CHG-2, CHG-3
def changed_line(key: str, items: Sequence[str]) -> str: ...                     # CHG-1
def index_entry(snapshot: Mapping[str, Any]) -> dict[str, Any]: ...              # IDX-1, IDX-2
def snapshot_state(snapshot: Mapping[str, Any] | None, *, now: datetime, tier: str,
                   max_age_days: float) -> str: ...                              # "missing" | "stale" | "fresh"  (META-2)
def snapshot_line(key: str, snapshot: Mapping[str, Any]) -> str: ...             # META-8
```

### 6.2 metadata.py

```python
def run_metadata(ctx: Context, config: GitHubConfig, manifest: Manifest, github: GitHub,
                 options: MetadataOptions, *, progress: ProgressFile,
                 cancel: threading.Event) -> MetadataResult: ...
    # Implements types.MetadataStep. The caller holds the lock and owns `progress`.
    # Selects candidates (META-1), orders due ones (META-4), applies the budget (BUD), reads
    # with options.workers threads, writes snapshots and index.json, prints item and progress
    # lines through its own Reporter, writes the metadata run record (RUN-6), and returns.
    # Calls progress.set_phase("metadata", total=<due>) and progress.update(...) as it goes.
    # Does not print the summary line. While it runs, any installed ctx.runner.trace is replaced
    # by one that shows commands and exit codes only (SEC-4), and restored afterwards.

def metadata_command(ctx: Context, config: GitHubConfig, options: MetadataOptions) -> int: ...
    # META-6: gh check, layout.ensure(), RunLock(kind="metadata", label="mirror github"),
    # ProgressFile(kind="metadata"), Manifest.load, signal handling, run_metadata, summary line
    # (META-11), cleanup. Returns the exit code. Raises MirrorError for exit-2 cases.

def plan_line(ctx: Context, config: GitHubConfig, keys: Sequence[str]) -> str: ...
    # Implements types.MetadataPlanLine (PLAN-7, BUD-9). Reads snapshot files only.

def take_snapshot(ctx: Context, github: GitHub, layout: Layout, entry: Entry, *, tier: str,
                  previous: Mapping[str, Any] | None, org_has_properties: bool,
                  taken: datetime, stop: threading.Event) -> dict[str, Any] | None: ...
    # One repository. Returns the new snapshot, or None when the repository object could not be
    # read (ERR-5) or a rate-limit answer arrived (then `stop` is set). Public for tests.

def rebuild_index(layout: Layout, manifest: Manifest, updates: Mapping[str, Mapping[str, Any]],
                  now: datetime) -> None: ...                                    # IDX-3
    # updates: key -> index entry (snapshot.index_entry) that replaces what the file holds
def metadata_summary_line(result: MetadataResult, duration_seconds: float) -> str: ...   # META-11
```

### 6.3 How A and B meet

- A never imports `metadata` or `snapshot` at module level. `sync.run_sync` and `sync.run_plan`
  receive the metadata functions as arguments (`metadata_step`, `metadata_line`). Only the github
  `cli.py` names `metadata.run_metadata`, `metadata.plan_line` and `metadata.metadata_command`,
  inside the dispatch branch.
- `status.py` reads `index.json` and the metadata run records as plain JSON by the shapes in
  `requirements.md` (IDX-1, RUN-6). It does not import B.
- The sync run record's `metadata` block and its `metadata: ` failures are built by A from the
  `MetadataResult` returned by the step: `metadata = {refreshed, skipped_fresh, skipped_budget,
  failed (from counts), github_requests}`; each `failures` entry of the result is added to the
  sync record with the message prefixed `metadata: `, except an entry named `rate limit`, which
  becomes `{"name": "metadata", "message": "rate limit: <message>"}` (RUN-4). The step's
  `exit_status` of 1 makes the sync exit 1.
- Request counting is shared through the one `GitHub` object: A reads `github.requests` before
  and after the step.

## 7. server/ (package C)

### 7.1 scheduler.py

```python
@dataclass
class ScheduledSource:
    name: str
    config_path: Path | None           # explicit path from --config, or None for the search order
    running: bool = False
    last_error: str | None = None      # last config error that was logged

class Scheduler:
    def __init__(self, ctx: Context, sources: Mapping[str, Source],
                 configs: Mapping[str, Path], *, log: Callable[[str], None],
                 on_finished: Callable[[str], None] | None = None,
                 start_thread: Callable[[Callable[[], None]], None] | None = None) -> None: ...
        # on_finished(source name) is called when a child sync ends (used to refresh disk usage).
        # start_thread runs the child-waiting function; the default starts a daemon thread.
        # Tests pass a function that calls it inline.
    def tick(self) -> list[str]: ...
        # One pass of DMN-4 at ctx.clock.now(); returns the names of the sources it started.
        # The first call records the time and does the catch-up of DMN-13: per source, the newest
        # sync record is source.list_runs(ctx, path, limit=1, kind="sync"), and a slot returned by
        # core.schedule.missed_slot starts one sync. Later calls only do DMN-4.
    def next_run(self, name: str) -> datetime | None: ...
    def is_running(self, name: str) -> bool: ...
    def run_forever(self, stop: threading.Event, *, interval: float = 30.0) -> None: ...
        # loop: tick(); stop.wait(interval)
```

A child sync is `ctx.runner.run([str(ctx.executable), *source.sync_args(config_path)],
env=dict(ctx.environ))` with no timeout. The scheduler uses `core.schedule.slots_between` and
`core.schedule.missed_slot` with `ctx.clock.local_zone()`.

### 7.2 diskcache.py

```python
class CachedDiskMeter:                 # implements core.disk.DiskMeter
    def __init__(self, inner: DiskMeter, ctx: Context, *, max_age_seconds: float = 300.0,
                 start_thread: Callable[[Callable[[], None]], None] | None = None) -> None: ...
    def measure(self, key: str, paths: Sequence[Path]) -> DiskReading | None: ...
        # returns the cached reading (or None) at once; starts a background measurement when
        # there is none or it is older than max_age_seconds and none is running for this key
    def invalidate(self, key: str) -> None: ...     # next measure() starts a new measurement
```

### 7.3 httpapi.py

```python
@dataclass(frozen=True)
class ApiResult:
    status: int
    body: dict[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)    # extra headers, e.g. Allow

@dataclass
class ApiState:
    ctx: Context
    sources: Mapping[str, Source]
    configs: Mapping[str, Path]        # explicit config paths
    disk: DiskMeter
    started: datetime
    port: int
    scheduler_enabled: bool

def handle(state: ApiState, method: str, target: str, host: str | None) -> ApiResult: ...
    # Pure routing and handling of one request (API-2..16): method, request target with query,
    # and the Host header value. No sockets; the unit under test for most API tests.

def error(status: int, code: str, message: str) -> ApiResult: ...

def make_server(state: ApiState) -> http.server.ThreadingHTTPServer: ...
    # binds ("127.0.0.1", state.port); port 0 picks a free port and updates state.port;
    # the request handler calls handle() for every method and writes the result (API-6);
    # request logging to stderr is turned off
```

`handle` builds `GET /api/v1/status` with `mirror.cli.all_status(state.ctx, state.configs,
disk=state.disk)` (imported inside the function), so the CLI and the API share one function.

### 7.4 daemon.py

```python
def serve(ctx: Context, *, port: int, configs: Mapping[str, Path], schedule: bool = True,
          stop: threading.Event | None = None) -> int: ...
    # Builds CachedDiskMeter(DuMeter(ctx)), ApiState, the HTTP server and the Scheduler; logs
    # (DMN-9); installs SIGINT/SIGTERM handlers when `stop` is None; runs until stopped;
    # returns 0. Raises MirrorError when the port cannot be bound (DMN-10).
```

### 7.5 commands.py

```python
def serve_command(argv: Sequence[str], ctx: Context) -> int: ...
    # mirror serve [--port N] [--no-schedule] [--config SOURCE=PATH]...   (DMN-12)
def launchagent_command(argv: Sequence[str], ctx: Context) -> int: ...
    # mirror launchagent [--port N] [--config SOURCE=PATH]...             (LA-1, LA-2)
def source_launchagent_command(source: Source, config_path: Path | None, ctx: Context) -> int: ...
    # mirror <source> launchagent [--config PATH]                         (LA-3)
```

These use `mirror.cli.parse_source_configs`, `core.settings.load_settings`,
`core.launchagent.*`, `Source.find_config`, `Source.schedule`, `Source.sync_args` and
`Source.launch_env`.

## 8. Data flow

```text
mirror github sync
  cli.main -> github.cli.main -> load_config
    -> sync.run_sync
         GitHub.check_auth, check_git
         Layout.ensure, RunLock.acquire, ProgressFile.start(phase="scope")
         Manifest.load
         scope.resolve_scope -> scope.build_plan -> Plan.operations
         retire phase (retire_repo) -> git phase (clone_repo / fetch_repo in a thread pool)
              each ended operation: Manifest.save, Reporter.end, ProgressFile.update
         metadata_step(...)                      [package B]
         run record, summary, ProgressFile.close, RunLock.release

mirror serve
  cli.main -> server.commands.serve_command -> daemon.serve
       Scheduler.run_forever (thread)  -> runner.run([mirror, "github", "sync", "--config", path])
       make_server(...).serve_forever  -> httpapi.handle -> Source.status / list_runs / list_items
```

The daemon and a sync started by hand share nothing in memory. They meet only through files in
the state folder: the lock, `progress.json`, the manifest, the run records and `index.json`.

## 9. Implementation packages

File ownership is as marked in section 2. No package edits a file it does not own. When a
package needs a change in another package's file, it asks that package's owner; it does not
patch around it.

### 9.1 Package A: core, top-level CLI, github sync side

Owns: `pyproject.toml`, `.gitignore`, `LICENSE`, `mirror-github.example.toml`,
`src/mirror/__init__.py`, `__main__.py`, `cli.py`, everything in `core/`, and in
`sources/github/`: `__init__.py`, `source.py`, `layout.py`, `types.py`, `config.py`, `api.py`,
`scope.py`, `manifest.py`, `sync.py`, `status.py`, `cli.py`; tests marked A.

Implements requirements: GEN, CLI, EXIT, CFG, LAY, GH, SCOPE, PLAN (except the metadata line's
computation), FETCH, SYNC, RET, OUT-1, OUT-2, OUT-4 to OUT-8, MAN, RUN-1 to RUN-5, LOCK, PROG
(for sync), STAT, EX, the plist rendering of LA-2, LA-3, LA-5, LA-7, and TEST for its files.

Consumes from B (by name only, inside `sources/github/cli.py`):
`metadata.run_metadata`, `metadata.plan_line`, `metadata.metadata_command`. In A's own tests
these are replaced by fakes with the `MetadataStep` and `MetadataPlanLine` shapes.

Consumes from C (by name only, inside lazy imports):
`server.commands.serve_command`, `server.commands.launchagent_command`,
`server.commands.source_launchagent_command`.

Order of work inside A, so that B and C are unblocked early: first `core/errors.py`,
`core/runner.py`, `core/context.py`, `core/testing.py`, `core/timeutil.py`, `core/jsonio.py`,
`sources/github/types.py`, `layout.py`, `manifest.py`, `api.py`, `config.py`; then the rest.

### 9.2 Package B: metadata

Owns: `src/mirror/sources/github/snapshot.py`, `src/mirror/sources/github/metadata.py`,
`tests/github/test_snapshot.py`, `tests/github/test_metadata.py`.

Implements requirements: META, SNAP, SUM, ERR, CHG, IDX, BUD, SEC, OUT-3, RUN-6 to RUN-9, PROG
for the metadata phase and the metadata command, and the computation behind PLAN-7.

Consumes from A:

| From | Signatures |
| --- | --- |
| `core.context` | `Context`, `Clock` |
| `core.errors` | `MirrorError`, `ToolError`, `ManifestError`, `LockBusy`, exit code constants |
| `core.runner` | `Result`, `git_env`, `quote_command` |
| `core.jsonio` | `read_json`, `read_json_or`, `write_json_atomic` |
| `core.timeutil` | `utc_iso`, `utc_stamp`, `parse_utc`, `format_elapsed` |
| `core.lock` | `RunLock` |
| `core.progress` | `Reporter`, `ProgressState`, `metadata_progress_line` |
| `core.progressfile` | `ProgressFile` |
| `core.testing` | `FakeRunner`, `FakeClock`, `make_context`, `ok`, `fail` |
| `sources.github.types` | `MetadataOptions`, `MetadataResult`, `key_matches`, `split_key` |
| `sources.github.config` | `GitHubConfig`, `MetadataConfig`, `OrgConfig` |
| `sources.github.layout` | `Layout` |
| `sources.github.manifest` | `Manifest`, `Entry`, `has_clone` |
| `sources.github.api` | `GitHub`, `ApiResponse`, `error_note` |

`snapshot.py` consumes nothing from A and can be written and tested first. B's tests build
`GitHubConfig` and `Manifest` objects directly through their constructors; they do not need
`load_config` or the sync code.

### 9.3 Package C: daemon, HTTP API, LaunchAgent commands

Owns: everything in `src/mirror/server/`, and `tests/server/`.

Implements requirements: DMN, API, the command behaviour of LA-1, LA-4, LA-6, LA-8, and TEST-5,
TEST-6.

Consumes from A:

| From | Signatures |
| --- | --- |
| `core.context` | `Context`, `Clock` |
| `core.errors` | `MirrorError`, `ConfigError`, `UsageError`, exit code constants |
| `core.runner` | `Result` |
| `core.timeutil` | `utc_iso`, `parse_utc` |
| `core.schedule` | `slots_between`, `next_slot`, `missed_slot` |
| `core.settings` | `load_settings`, `Settings`, `DEFAULT_PORT` |
| `core.disk` | `DiskMeter`, `DiskReading`, `DuMeter` |
| `core.launchagent` | `render_daemon_plist`, `render_schedule_plist`, `install_hints`, `DAEMON_LABEL`, `source_label` |
| `core.source` | `Source` |
| `core.registry` | `all_sources`, `get_source` |
| `core.testing` | `FakeRunner`, `FakeClock`, `make_context`, `ok`, `fail` |
| `mirror` | `__version__` |
| `mirror.cli` | `all_status`, `parse_source_configs` |

C's tests use a small fake `Source` class defined in `tests/server/` that implements the
protocol with canned answers, so they need neither the github source nor a mirror root. One test
in `tests/server/test_httpapi.py` runs against the real registry once package A is complete.

### 9.4 Shared rules for all packages

1. Signatures in this document are fixed. A package may add private helpers (names starting with
   `_`) and extra public functions in its own files, but may not change or remove a listed
   signature.
2. No package adds a runtime dependency.
3. Every module is importable without side effects: no I/O, no thread, no signal handler at
   import time.
4. Threads that outlive a function call are daemon threads, and every blocking wait goes through
   `Context.clock.sleep` or a `threading.Event`, so tests never block.
5. Signal handlers are installed only by `run_sync`, `metadata_command` and `daemon.serve`, only
   when running in the main thread, and are restored on exit.
6. Tests follow TEST-1 to TEST-7 and use `mirror.core.testing` for doubles.

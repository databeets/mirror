"""The `mirror` command: top-level commands and dispatch to the sources (CLI)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, NoReturn

from mirror import __version__
from mirror.core import registry
from mirror.core.context import Context, real_context
from mirror.core.disk import DiskMeter, DuMeter
from mirror.core.errors import (
    EXIT_CANNOT_RUN,
    EXIT_FAILED,
    EXIT_OK,
    MirrorError,
    UsageError,
)
from mirror.core.timeutil import utc_iso

_USAGE = """\
usage: mirror <command> [options]
       mirror <source> <command> [options]

commands:
  sources       list the sources
  status        show the state of every source
  serve         run the daemon: scheduled syncs and the HTTP API
  launchagent   print the daemon's LaunchAgent plist
  --version     print the version

sources: {sources} (see "mirror <source> --help")
"""


class CommandParser(argparse.ArgumentParser):
    """argparse with this program's error form and without abbreviated options."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**{"allow_abbrev": False, **options})

    def error(self, message: str) -> NoReturn:
        raise UsageError(f"{message}\n{self.format_usage().rstrip()}")


def parse_command(
    parser: argparse.ArgumentParser, argv: Sequence[str], ctx: Context
) -> argparse.Namespace:
    """Parse with argparse's own output (`--help`) going to the context's streams."""
    with redirect_stdout(ctx.stdout), redirect_stderr(ctx.stderr):
        return parser.parse_args(list(argv))


def main(argv: Sequence[str] | None = None, ctx: Context | None = None) -> int:
    if ctx is None:
        ctx = real_context()
    if argv is None:
        argv = sys.argv[1:]
    try:
        return _dispatch(argv, ctx)
    except MirrorError as exc:
        ctx.error(str(exc))
        return exc.exit_code
    except KeyboardInterrupt:
        return EXIT_FAILED
    except SystemExit as exc:  # argparse, after --help
        return exc.code if isinstance(exc.code, int) else EXIT_OK


def _dispatch(argv: Sequence[str], ctx: Context) -> int:
    word, rest = (argv[0], argv[1:]) if argv else ("", [])
    if word == "--version":
        ctx.out(f"mirror {__version__}")
        return EXIT_OK
    if word == "status":
        return status_command(rest, ctx)
    if word == "serve":
        from mirror.server.commands import serve_command

        return serve_command(rest, ctx)
    if word == "launchagent":
        from mirror.server.commands import launchagent_command

        return launchagent_command(rest, ctx)

    sources = registry.all_sources()
    if word == "sources":
        for source in sources.values():
            ctx.out(f"{source.name}  {source.title}")
        return EXIT_OK
    if word in sources:
        return sources[word].main(rest, ctx)
    usage = _USAGE.format(sources=", ".join(sources))
    if word in ("-h", "--help"):
        ctx.stdout.write(usage)
        return EXIT_OK
    if word:
        ctx.error(f"unknown command: {word}")
    ctx.stderr.write(usage)
    return EXIT_CANNOT_RUN


def parse_source_configs(values: Sequence[str]) -> dict[str, Path]:
    """The `--config SOURCE=PATH` options of the top-level commands (CLI-4)."""
    known = registry.all_sources()
    configs: dict[str, Path] = {}
    for value in values:
        name, equals, path = value.partition("=")
        if not equals or not path:
            raise UsageError(f"--config: expected SOURCE=PATH, got {value}")
        if name not in known:
            raise UsageError(f"--config: unknown source: {name}")
        if name in configs:
            raise UsageError(f"--config: given twice for {name}")
        configs[name] = Path(path)
    return configs


def all_status(
    ctx: Context, configs: Mapping[str, Path], *, disk: DiskMeter
) -> dict[str, Any]:
    """The object of API-10, for `mirror status --json` and `GET /api/v1/status`."""
    return {
        "generated_at": utc_iso(ctx.clock.now()),
        "version": __version__,
        "sources": {
            name: source.status(ctx, source.find_config(ctx, configs.get(name)), disk=disk)
            for name, source in registry.all_sources().items()
        },
    }


def status_command(argv: Sequence[str], ctx: Context) -> int:
    parser = CommandParser(prog="mirror status", description="Show the state of every source.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config", action="append", default=[], metavar="SOURCE=PATH")
    args = parse_command(parser, argv, ctx)
    status = all_status(ctx, parse_source_configs(args.config), disk=DuMeter(ctx))
    if args.json:
        ctx.out(json.dumps(status, indent=2, ensure_ascii=False))
        return EXIT_OK
    sources = registry.all_sources()
    for name, source_status in status["sources"].items():
        for line in sources[name].render_status(source_status):
            ctx.out(line)
    return EXIT_OK

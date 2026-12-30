"""`mirror github ...` (CLI-3)."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mirror.cli import CommandParser, parse_command
from mirror.core.context import Context
from mirror.core.disk import DuMeter
from mirror.core.errors import EXIT_CANNOT_RUN, EXIT_OK, ConfigError, UsageError
from mirror.sources.github.config import GitHubConfig, config_to_dict, find_config, load_config
from mirror.sources.github.status import render_status, source_status
from mirror.sources.github.sync import SyncOptions, command_trace, run_plan, run_sync
from mirror.sources.github.types import MetadataOptions


def _count(text: str) -> int:
    if text.isascii() and text.isdecimal() and int(text) >= 1:
        return int(text)
    raise argparse.ArgumentTypeError("expected an integer of 1 or more")


def _days(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value >= 0):
        raise argparse.ArgumentTypeError("expected a number of 0 or more")
    return int(value) if value.is_integer() else value


def build_parser() -> argparse.ArgumentParser:
    parser = CommandParser(
        prog="mirror github", description="Mirror the repositories of GitHub organisations."
    )
    commands = parser.add_subparsers(dest="command", metavar="<command>")

    def command(name: str, text: str, *, org: bool = False, output: bool = False) -> CommandParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.add_argument("--config", type=Path, metavar="PATH", help="the config file")
        if org:
            sub.add_argument("--org", metavar="ALIAS", help="only this org")
        if output:
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--quiet", action="store_true", help="only the summary line")
            group.add_argument("--verbose", action="store_true", help="show every command")
        return sub

    plan = command("plan", "Show what a sync would do.", org=True)
    plan.add_argument("--verbose", action="store_true", help="list every repository")

    sync = command("sync", "Make the clones match the config.", org=True, output=True)
    sync.add_argument("--limit", type=_count, metavar="N", help="at most N operations")
    sync.add_argument("--only", metavar="NAME", help="only this repository")
    sync.add_argument("--dry-run", action="store_true", help="show the operations, do nothing")
    sync.add_argument(
        "--force-retire", action="store_true", help="retire despite the mass-retirement guard"
    )
    sync.add_argument("--no-metadata", action="store_true", help="skip the metadata step")

    metadata = command("metadata", "Refresh the metadata snapshots.", org=True, output=True)
    metadata.add_argument("--only", metavar="NAME", help="only this repository")
    metadata.add_argument("--limit", type=_count, metavar="N", help="at most N snapshots")
    metadata.add_argument("--tier", choices=("core", "full"), help="how much to read")
    metadata.add_argument("--max-age", type=_days, metavar="DAYS", help="older ones are due")
    metadata.add_argument("--budget", type=_count, metavar="N", help="at most N GitHub requests")
    metadata.add_argument("--force", action="store_true", help="refresh fresh ones too")
    metadata.add_argument("--diff", action="store_true", help="print what changed")

    status = command("status", "Show the state of the mirror.", org=True)
    status.add_argument("--json", action="store_true")
    config = command("config", "Show the effective settings.")
    config.add_argument("--json", action="store_true")
    command("launchagent", "Print a LaunchAgent that runs the sync on schedule.")
    return parser


def main(argv: Sequence[str], ctx: Context) -> int:
    """Raises MirrorError (exit code 2), and SystemExit after `--help`."""
    parser = build_parser()
    args = parse_command(parser, argv, ctx)
    if args.command is None:
        ctx.stderr.write(parser.format_help())
        return EXIT_CANNOT_RUN
    if args.command == "status":
        return _status(args, ctx)
    if args.command == "launchagent":
        from mirror.server.commands import source_launchagent_command
        from mirror.sources.github import SOURCE

        return source_launchagent_command(SOURCE, find_config(ctx, args.config), ctx)

    config = load_config(ctx, args.config)
    if args.command == "config":
        _print_config(config, args.json, ctx)
        return EXIT_OK
    _check_org(args.org, config)

    from mirror.sources.github import metadata

    if args.command == "plan":
        return run_plan(
            ctx, config, org=args.org, verbose=args.verbose, metadata_line=metadata.plan_line
        )
    trace = ctx.runner.trace
    if args.verbose:
        ctx.runner.trace = command_trace(ctx.out, git_output=False)
    try:
        if args.command == "sync":
            options = SyncOptions(
                org=args.org,
                limit=args.limit,
                only=args.only,
                dry_run=args.dry_run,
                force_retire=args.force_retire,
                no_metadata=args.no_metadata,
                quiet=args.quiet,
                verbose=args.verbose,
            )
            return run_sync(ctx, config, options, metadata_step=metadata.run_metadata)
        return metadata.metadata_command(ctx, config, _metadata_options(args, config))
    finally:
        ctx.runner.trace = trace


def _metadata_options(args: argparse.Namespace, config: GitHubConfig) -> MetadataOptions:
    settings = config.metadata
    return MetadataOptions(
        org=args.org,
        only=args.only,
        limit=args.limit,
        tier=args.tier or settings.tier,
        max_age_days=settings.max_age_days if args.max_age is None else args.max_age,
        budget=args.budget or settings.budget,
        workers=settings.workers,
        force=args.force,
        diff=args.diff,
        quiet=args.quiet,
        verbose=args.verbose,
        trigger="command",
    )


def _check_org(org: str | None, config: GitHubConfig) -> None:
    if org is not None and org not in config.orgs:
        raise UsageError(f"unknown org alias: {org}")


def _status(args: argparse.Namespace, ctx: Context) -> int:
    if args.org is not None:
        try:
            _check_org(args.org, load_config(ctx, args.config))
        except ConfigError:
            pass  # the status object says so
    status = source_status(
        ctx, args.config, disk=DuMeter(ctx), org=args.org, warn=ctx.warn
    )
    if args.json:
        ctx.out(json.dumps(status, indent=2, ensure_ascii=False))
    else:
        for line in render_status(status):
            ctx.out(line)
    usable = status["configured"] and status["config_error"] is None
    return EXIT_OK if usable else EXIT_CANNOT_RUN


def _print_config(config: GitHubConfig, as_json: bool, ctx: Context) -> None:
    data = config_to_dict(config)
    if as_json:
        ctx.out(json.dumps(data, indent=2, ensure_ascii=False))
        return
    ctx.out(f"config_path = {data['config_path']}")
    ctx.out(f"files_read = {', '.join(data['files_read'])}")
    ctx.out(f"root = {data['root']} (from {data['root_from']})")
    sections: list[tuple[str, dict[str, Any]]] = [("mirror", data["mirror"])]
    sections += [(f"orgs.{alias}", org) for alias, org in data["orgs"].items()]
    sections += [("roster", data["roster"]), ("metadata", data["metadata"])]
    for name, values in sections:
        ctx.out()
        ctx.out(f"[{name}]")
        for key, value in values.items():
            ctx.out(f"{key} = {json.dumps(value, ensure_ascii=False)}")

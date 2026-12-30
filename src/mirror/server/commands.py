"""`mirror serve` and the two `launchagent` commands."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

from mirror.core import registry
from mirror.core.context import Context
from mirror.core.errors import EXIT_OK, ConfigError, MirrorError, UsageError
from mirror.core.launchagent import (
    DAEMON_LABEL,
    install_hints,
    render_daemon_plist,
    render_schedule_plist,
    source_label,
)
from mirror.core.settings import load_settings
from mirror.core.source import Source
from mirror.server.daemon import serve


class _Parser(argparse.ArgumentParser):
    """argparse that writes to the context's streams and reports errors as UsageError."""

    def __init__(self, ctx: Context, prog: str) -> None:
        super().__init__(prog=prog, allow_abbrev=False)
        self._ctx = ctx

    def error(self, message: str) -> NoReturn:
        raise UsageError(f"{message}\n{self.format_usage().rstrip()}")

    def _print_message(self, message: str, file: Any = None) -> None:
        if message:
            self._ctx.stdout.write(message)


def _port(text: str) -> int:
    if text.isdecimal() and 1024 <= int(text) <= 65535:
        return int(text)
    raise argparse.ArgumentTypeError("expected an integer from 1024 to 65535")


def _parser(ctx: Context, prog: str) -> _Parser:
    parser = _Parser(ctx, prog)
    parser.add_argument("--port", type=_port, metavar="N")
    parser.add_argument("--config", action="append", default=[], metavar="SOURCE=PATH")
    return parser


def _source_configs(ctx: Context, values: Sequence[str]) -> dict[str, Path]:
    from mirror.cli import parse_source_configs

    # Absolute, because scheduled syncs and plists must name the file from anywhere.
    return {name: ctx.cwd / path for name, path in parse_source_configs(values).items()}


def serve_command(argv: Sequence[str], ctx: Context) -> int:
    parser = _parser(ctx, "mirror serve")
    parser.add_argument("--no-schedule", action="store_true")
    args = parser.parse_args(list(argv))
    configs = _source_configs(ctx, args.config)
    port = args.port if args.port is not None else load_settings(ctx).port
    return serve(ctx, port=port, configs=configs, schedule=not args.no_schedule)


def _executable(ctx: Context) -> Path:
    if ctx.executable is None:
        raise MirrorError("cannot determine the path of the mirror command")
    return ctx.executable


def _emit(ctx: Context, plist: str, hints: str) -> None:
    ctx.stdout.write(plist)
    ctx.stdout.flush()
    ctx.stderr.write(hints + "\n")
    ctx.stderr.flush()


def launchagent_command(argv: Sequence[str], ctx: Context) -> int:
    args = _parser(ctx, "mirror launchagent").parse_args(list(argv))
    explicit = _source_configs(ctx, args.config)
    if args.port is None:
        load_settings(ctx)  # a broken mirror.toml would stop the daemon at every start
    configs: dict[str, Path] = {}
    extra_env: dict[str, str] = {}
    for name, source in registry.all_sources().items():
        found = source.find_config(ctx, explicit.get(name))
        if found is None:
            continue
        path = ctx.cwd / found
        source.schedule(ctx, path)  # loads and validates the config (LA-6)
        configs[name] = path
        extra_env.update(source.launch_env(ctx, path))
    if not configs:
        raise ConfigError("no config file found for any source")
    plist = render_daemon_plist(
        executable=_executable(ctx),
        home=ctx.home,
        configs=configs,
        port=args.port,
        extra_env=extra_env,
    )
    hints = install_hints(label=DAEMON_LABEL, command="mirror launchagent", kickstart=False)
    _emit(ctx, plist, hints)
    return EXIT_OK


def source_launchagent_command(source: Source, config_path: Path | None, ctx: Context) -> int:
    found = source.find_config(ctx, config_path)
    if found is None:
        raise ConfigError(f"no config file found for {source.name}")
    path = ctx.cwd / found
    schedule = source.schedule(ctx, path)
    if not schedule:
        raise ConfigError("[mirror] schedule is empty; nothing to schedule")
    plist = render_schedule_plist(
        source=source.name,
        executable=_executable(ctx),
        home=ctx.home,
        program_args=source.sync_args(path),
        schedule=schedule,
        extra_env=source.launch_env(ctx, path),
    )
    hints = install_hints(
        label=source_label(source.name),
        command=f"mirror {source.name} launchagent",
        kickstart=True,
    )
    _emit(ctx, plist, hints)
    return EXIT_OK

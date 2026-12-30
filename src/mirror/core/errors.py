"""Exception types and exit codes."""

from __future__ import annotations

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CANNOT_RUN = 2


class MirrorError(Exception):
    """Base of all errors the CLI turns into `mirror: error: <message>` and exit code 2."""

    exit_code: int = EXIT_CANNOT_RUN


class ConfigError(MirrorError):
    """Bad or missing config file, override file or settings file."""


class ToolError(MirrorError):
    """gh or git is missing, or gh is not authenticated."""


class ManifestError(MirrorError):
    """The manifest cannot be read."""


class UsageError(MirrorError):
    """A bad option value found after argparse."""


class LockBusy(MirrorError):
    """Another run holds the lock."""

    def __init__(self, message: str, *, kind: str | None, pid: int | None) -> None:
        super().__init__(message)
        self.kind = kind
        self.pid = pid

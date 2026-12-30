"""The github source.

`SOURCE` is created on first access. Importing one module of this package (for example `config`)
therefore does not import the rest, and no import cycle can form through this file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mirror.sources.github.source import GitHubSource

    SOURCE: GitHubSource


def __getattr__(name: str) -> Any:
    if name == "SOURCE":
        from mirror.sources.github.source import GitHubSource

        return globals().setdefault("SOURCE", GitHubSource())
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

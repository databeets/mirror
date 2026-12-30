"""The registered sources. Source packages are imported only when asked for."""

from __future__ import annotations

from mirror.core.source import Source


def all_sources() -> dict[str, Source]:
    from mirror.sources.github import SOURCE as github  # one line per source

    return {source.name: source for source in sorted([github], key=lambda s: s.name)}


def get_source(name: str) -> Source | None:
    return all_sources().get(name)

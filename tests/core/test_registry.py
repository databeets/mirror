from __future__ import annotations

from types import SimpleNamespace

import mirror.sources.github
from mirror.core.registry import all_sources, get_source


def test_registry_finds_sources_by_name(monkeypatch):
    fake = SimpleNamespace(name="github")
    # Set directly: setattr would first read, and so create, the real source.
    monkeypatch.setitem(vars(mirror.sources.github), "SOURCE", fake)
    assert all_sources() == {"github": fake}
    assert get_source("github") is fake
    assert get_source("confluence") is None

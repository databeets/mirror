from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from mirror.sources.github.layout import README_TEXT, Layout
from mirror.sources.github.types import key_matches, split_key

WHEN = datetime(2026, 10, 25, 13, 15, tzinfo=timezone.utc)


def test_lay_1_paths():
    layout = Layout(Path("/r"))
    paths = {
        layout.clone_path("acme", "api"): "/r/acme/api",
        layout.org_dir("acme"): "/r/acme",
        layout.retired_dir: "/r/_retired",
        layout.readme_path: "/r/README.md",
        layout.manifest_path: "/r/.github/manifest.json",
        layout.runs_dir: "/r/.github/runs",
        layout.snapshot_path("acme", "a.b"): "/r/.github/metadata/acme/a.b.json",
        layout.index_path: "/r/.github/metadata/index.json",
        layout.lock_path: "/r/.github/sync.lock",
        layout.progress_path: "/r/.github/progress.json",
        layout.tmp_clone_path("acme", "api"): "/r/.github/tmp/acme/api",
    }
    assert {str(path): text for path, text in paths.items()} == {t: t for t in paths.values()}


def test_lay_4_readme_is_written_once(tmp_path):
    layout = Layout(tmp_path / "deep" / "root")
    layout.ensure()
    assert layout.state_dir.is_dir()
    assert layout.readme_path.read_text() == README_TEXT
    layout.readme_path.write_text("mine")
    layout.ensure()
    assert layout.readme_path.read_text() == "mine"


def test_lay_5_run_record_suffix(tmp_path):
    layout = Layout(tmp_path)
    layout.runs_dir.mkdir(parents=True)
    names = []
    for _ in range(3):
        path = layout.new_run_record_path(WHEN, kind="sync")
        path.touch()
        names.append(path.name)
    assert names == ["20261025T131500Z.json", "20261025T131500Z-2.json", "20261025T131500Z-3.json"]
    metadata = layout.new_run_record_path(WHEN, kind="metadata")
    assert metadata.name == "metadata-20261025T131500Z.json"


def test_cli_7_key_matches():
    assert key_matches("API", "acme/api")
    assert key_matches("Acme/Api", "acme/api")
    assert not key_matches("beets/api", "acme/api")
    assert not key_matches("acme", "acme/api")
    assert not key_matches("ap", "acme/api")


def test_split_key():
    assert split_key("acme/api") == ("acme", "api")
    for bad in ("acme", "/api", "acme/", "a/b/c"):
        with pytest.raises(ValueError):
            split_key(bad)


BAD_COMPONENTS = ["", ".", "..", "../x", "a/b", "/etc", "a\n", "a\0", "a b"]


@pytest.mark.parametrize("bad", BAD_COMPONENTS)
def test_lay_6_paths_are_refused_for_unsafe_components(bad):
    layout = Layout(Path("/r"))
    with pytest.raises(ValueError):
        layout.org_dir(bad)
    for build in (
        layout.clone_path,
        layout.tmp_clone_path,
        layout.retired_path,
        layout.snapshot_path,
    ):
        with pytest.raises(ValueError):
            build("acme", bad)
        with pytest.raises(ValueError):
            build(bad, "api")


def test_lay_6_the_tools_own_folders_are_not_aliases():
    for own in (".github", "_retired"):
        with pytest.raises(ValueError):
            Layout(Path("/r")).clone_path(own, "tmp")
    assert Layout(Path("/r")).clone_path("acme", ".github") == Path("/r/acme/.github")

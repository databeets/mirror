from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from mirror.core.errors import ManifestError
from mirror.sources.github.layout import Layout
from mirror.sources.github.manifest import Entry, Manifest, has_clone

WHEN = datetime(2026, 10, 25, 13, 17, 11, tzinfo=timezone.utc)

STORED = {
    "alias": "acme",
    "org": "acme",
    "name": "api",
    "ssh_url": "git@github.com:acme/api.git",
    "clone_url": "https://github.com/acme/api.git",
    "default_branch": "main",
    "github_pushed_at": "2026-10-24T22:03:51Z",
    "github_size_kb": 48211,
    "archived": False,
    "fork": False,
    "clone_mode": "blobless",
    "path": "acme/api",
    "cloned_at": "2026-10-01T13:15:02Z",
    "last_fetch": "2026-10-25T13:15:04Z",
    "last_status": "fetched",
    "last_error": "",
    "retired_at": None,
}


@pytest.fixture
def path(tmp_path):
    return tmp_path / ".github" / "manifest.json"


def write(path, data) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def test_man_1_round_trip(path):
    document = {
        "schema_version": 1,
        "updated_at": "2026-10-25T13:17:11Z",
        "repositories": {"acme/api": STORED},
    }
    write(path, document)
    Manifest.load(path).save(WHEN)
    assert json.loads(path.read_text()) == document


def test_entry_from_dict_ignores_unknown_and_defaults_missing():
    entry = Entry.from_dict({"alias": "a", "org": "o", "name": "n", "future": 1})
    assert entry == Entry("a", "o", "n")
    assert (entry.key, entry.retired) == ("a/n", False)


def test_man_3_missing_manifest_is_empty(path):
    manifest = Manifest.load(path)
    assert manifest.entries() == []
    assert not path.parent.exists()


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("{", "not valid JSON"),
        ([], "not a JSON object"),
        ({"schema_version": 2, "repositories": {}}, "schema_version is 2, expected 1"),
        ({"repositories": {}}, "schema_version is None"),
        ({"schema_version": 1}, "no repositories object"),
        ({"schema_version": 1, "repositories": {"a/b": 1}}, "a/b: not an object"),
        (
            {"schema_version": 1, "repositories": {"a/b": {"github_size_kb": "x"}}},
            "a/b: github_size_kb: expected int",
        ),
        ({"schema_version": 1, "repositories": {"a/b": {}, "a/B": {}}}, "a/B: listed twice"),
    ],
)
def test_man_3_unreadable(path, content, reason):
    write(path, content)
    with pytest.raises(ManifestError) as caught:
        Manifest.load(path)
    assert str(caught.value).startswith(f"unreadable manifest: {path}: {reason}")
    assert str(caught.value).count(str(path)) == 1


def test_man_4_keys_ignore_letter_case(path):
    manifest = Manifest(path, {"acme/API": Entry("acme", "acme", "API")})
    assert manifest.get("ACME/api").name == "API"
    manifest.put(Entry("acme", "acme", "api"))
    assert [entry.key for entry in manifest.entries()] == ["acme/api"]
    manifest.remove("Acme/Api")
    manifest.remove("acme/unknown")
    assert manifest.get("acme/api") is None


def test_entries_and_aliases(path):
    manifest = Manifest(path)
    for alias, name, status in [
        ("beets", "web", ""),
        ("acme", "Zed", "retired"),
        ("acme", "api", "failed"),
    ]:
        manifest.put(Entry(alias, alias, name, last_status=status))
    assert [e.key for e in manifest.entries()] == ["acme/api", "acme/Zed", "beets/web"]
    assert [e.key for e in manifest.entries(alias="ACME")] == ["acme/api", "acme/Zed"]
    assert [e.key for e in manifest.entries(include_retired=False)] == ["acme/api", "beets/web"]
    assert manifest.aliases() == ["acme", "beets"]


def test_plan_1_has_a_clone(tmp_path):
    layout = Layout(tmp_path)
    entry = Entry("acme", "acme", "api", cloned_at="2026-10-01T13:15:02Z", last_status="failed")
    assert not has_clone(None, layout)
    assert not has_clone(entry, layout)
    layout.clone_path("acme", "api").mkdir(parents=True)
    assert has_clone(entry, layout)
    entry.last_status = "retired"
    assert not has_clone(entry, layout)
    entry.last_status, entry.cloned_at = "failed", None
    assert not has_clone(entry, layout)


@pytest.mark.parametrize(
    "key", ["ab", "a/b/c", "acme/..", "../api", "acme/a b", ".github/tmp", "_retired/acme"]
)
def test_man_8_entry_with_a_bad_key_is_skipped_with_a_warning(path, key):
    write(path, {"schema_version": 1, "repositories": {key: STORED, "acme/api": STORED}})
    warnings = []
    manifest = Manifest.load(path, warn=warnings.append)
    assert [entry.key for entry in manifest.entries()] == ["acme/api"]
    assert warnings == [f'manifest entry skipped: not an <alias>/<name> key: "{key}"']
    assert len(Manifest.load(path).entries()) == 1

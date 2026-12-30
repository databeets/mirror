from __future__ import annotations

from pathlib import Path

import pytest

from mirror.core.errors import ConfigError
from mirror.sources.github.config import (
    OrgConfig,
    config_to_dict,
    find_config,
    load_config,
    search_paths,
)

EXAMPLE = Path(__file__).parents[2] / "mirror-github.example.toml"
MINIMAL = '[mirror]\nroot = "/data"\n[orgs.acme]\ngithub = "acme"\nmode = "explicit"\n'


@pytest.fixture
def load(ctx):
    def _load(text: str):
        path = ctx.cwd / "mirror-github.toml"
        path.write_text(text)
        return load_config(ctx)

    return _load


def error(load, text: str) -> str:
    with pytest.raises(ConfigError) as caught:
        load(text)
    return str(caught.value)


def org(body: str, alias: str = "acme") -> str:
    return f'[mirror]\nroot = "/data"\n[orgs.{alias}]\n{body}\n'


def test_ex_1_example_file_loads(ctx):
    ctx.environ = {"MIRROR_ROOT": "/data/mirror"}
    config = load_config(ctx, EXAMPLE)
    assert (config.root, config.root_from) == (Path("/data/mirror"), "environment")
    assert config.schedule == ("06:15", "18:15")
    assert list(config.orgs) == ["acme", "beets"]
    assert config.orgs["beets"] == OrgConfig(
        "beets", "databeets", "all-non-archived", (), (), (), True
    )
    assert (config.orgs["acme"].github, config.orgs["acme"].mode) == ("acme", "explicit")


def test_ex_1_example_file_is_the_one_in_the_requirements():
    document = (EXAMPLE.parent / "docs" / "requirements.md").read_text()
    shown = document.split("## 21.")[1].split("```toml\n")[1].split("  ```")[0]
    lines = [line.removeprefix("  ") for line in shown.splitlines()]
    assert lines == EXAMPLE.read_text().splitlines()


def test_cfg_12_file_with_every_key_but_transport_loads(ctx, load):
    ctx.environ = {"MIRROR_ROOT": "/data"}
    config = load(
        """
[mirror]
root = "$MIRROR_ROOT"
workers = 6
clone = "shallow"
size_cap_mb = 2048
schedule = "07:30"
rate_sleep_seconds = 0.5

[orgs.acme]
github = "acme-inc"
mode = "all-non-archived"
include = ["old"]
exclude = ["junk"]
allow_large = ["big-assets"]
include_forks = false

[roster]
path = ""

[metadata]
enabled = false
tier = "full"
max_age_days = 3
budget = 900
workers = 2
"""
    )
    assert config_to_dict(config) == {
        "source": "github",
        "config_path": str(ctx.cwd / "mirror-github.toml"),
        "files_read": [str(ctx.cwd / "mirror-github.toml")],
        "root": "/data",
        "root_from": "environment",
        "mirror": {
            "workers": 6,
            "clone": "shallow",
            "size_cap_mb": 2048,
            "schedule": ["07:30"],
            "rate_sleep_seconds": 0.5,
            "transport": "ssh",
        },
        "orgs": {
            "acme": {
                "github": "acme-inc",
                "mode": "all-non-archived",
                "include": ["old"],
                "exclude": ["junk"],
                "allow_large": ["big-assets"],
                "include_forks": False,
            }
        },
        "roster": {"path": ""},
        "metadata": {
            "enabled": False,
            "tier": "full",
            "max_age_days": 3,
            "budget": 900,
            "workers": 2,
        },
    }


def test_cfg_6_and_11_defaults(load):
    shown = config_to_dict(load(MINIMAL))
    assert shown["mirror"] == {
        "workers": 8,
        "clone": "blobless",
        "size_cap_mb": 1024,
        "schedule": ["06:15"],
        "rate_sleep_seconds": 0,
        "transport": "ssh",
    }
    assert shown["metadata"] == {
        "enabled": True,
        "tier": "core",
        "max_age_days": 7,
        "budget": 1500,
        "workers": 4,
    }
    assert shown["orgs"]["acme"]["include_forks"] is True


def test_cfg_2_search_order(ctx):
    local, shared = search_paths(ctx)
    assert find_config(ctx) is None
    with pytest.raises(ConfigError) as caught:
        load_config(ctx)
    assert str(caught.value) == f"no config file found; tried: {local}, {shared}"
    shared.parent.mkdir(parents=True)
    shared.write_text(MINIMAL)
    assert find_config(ctx) == shared
    local.write_text(MINIMAL)
    assert find_config(ctx) == local


def test_cfg_2_explicit_path_is_the_only_one_tried(ctx, load):
    load(MINIMAL)
    with pytest.raises(ConfigError) as caught:
        load_config(ctx, Path("other.toml"))
    assert str(caught.value) == f"no config file found; tried: {ctx.cwd / 'other.toml'}"
    (ctx.cwd / "other.toml").write_text(MINIMAL)
    assert load_config(ctx, Path("other.toml")).path == ctx.cwd / "other.toml"


def test_cfg_17_override_file_is_reported(ctx, load):
    env_file = ctx.config_dir() / "mirror.env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text("ROOT=/override\n")
    config = load(MINIMAL)
    assert (config.root, config.root_from) == (Path("/override"), "override file")
    assert config.files_read == (config.path, env_file)
    assert config.layout.manifest_path == Path("/override/.github/manifest.json")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[mirror]\nroot='/d'\ncolne=1\n" + MINIMAL.split("\n", 2)[2], "unknown key [mirror] colne"),
        (MINIMAL + "[extra]\n", "unknown section [extra]"),
        (MINIMAL + "typo = 1\n", "unknown key [orgs.acme] typo"),
        (MINIMAL + "[roster]\npath = 1\n", "[roster] path: expected a string, got an integer"),
        (MINIMAL + "[metadata]\nworkers = 17\n", "[metadata] workers: must be 1 to 16, got 17"),
        (MINIMAL + "[metadata]\nbudget = true\n", "[metadata] budget: expected an integer, got a boolean"),
        (MINIMAL.replace('"/data"', '"/data"\nschedule = ["6:15"]'), '[mirror] schedule: expected "HH:MM" from 00:00 to 23:59, got "6:15"'),
        ("[orgs.a]\n", "section [mirror] is required"),
        ('[mirror]\nroot = "/d"\n', "[orgs]: at least one org must be configured"),
        (org('mode = "explicit"'), "[orgs.acme] github: is required"),
        (org('github = "a"'), "[orgs.acme] mode: is required"),
        (org('github = " "\nmode = "explicit"'), "[orgs.acme] github: must not be empty"),
        (org('github = "a"\nmode = "all"'), '[orgs.acme] mode: expected one of explicit, all-non-archived; got "all"'),
        (org('github = "a"\nmode = "explicit"\ninclude = ["a/b"]'), '[orgs.acme] include: not a repository name: "a/b"'),
        (org('github = "a"\nmode = "explicit"\nallow_large = [""]'), '[orgs.acme] allow_large: not a repository name: ""'),
        (org('github = "a"\nmode = "explicit"\ninclude = ["X"]\nexclude = ["x"]'), "[orgs.acme] X is in both include and exclude"),
        (MINIMAL + '[orgs.ACME]\ngithub = "b"\nmode = "explicit"\n', "[orgs] acme and ACME differ only in letter case"),
        (MINIMAL + '[orgs.b]\ngithub = "ACME"\nmode = "explicit"\n', "[orgs.b] github: ACME is already mirrored as acme"),
        ("[", "not valid TOML"),
    ],
)  # fmt: skip
def test_cfg_3_and_8_errors(load, text, message):
    shown = error(load, text)
    assert shown.startswith("mirror-github.toml: ")
    assert message in shown


@pytest.mark.parametrize("alias", ['"_retired"', '".github"', '"a b"', '"readme.MD"', '"index.json"', '""'])
def test_cfg_8_and_lay_2_rejected_aliases(load, alias):
    text = org('github = "a"\nmode = "explicit"', alias)
    assert "cannot be used as an alias" in error(load, text)


def test_cfg_8_allowed_oddities(load):
    config = load(org('github = "a"\nmode = "explicit"\ninclude = []\nexclude = ["x", "x"]'))
    assert config.orgs["acme"].include == ()


def test_cfg_10_schedule_forms(load):
    def schedule(value: str):
        return load(MINIMAL.replace('"/data"', f'"/data"\nschedule = {value}')).schedule

    assert schedule('["18:15", "06:15", "18:15"]') == ("06:15", "18:15")
    assert schedule("[]") == ()


def test_cfg_18_loading_does_not_create_the_root(ctx, load):
    root = ctx.home / "mirror"
    assert load(MINIMAL.replace("/data", str(root))).root == root
    assert not root.exists()

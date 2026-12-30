from __future__ import annotations

from pathlib import Path

import pytest

from mirror.core.errors import ConfigError
from mirror.core.rootdir import read_env_file, resolve_root


@pytest.fixture
def env_file(ctx):
    path = ctx.config_dir() / "mirror.env"
    path.parent.mkdir(parents=True)
    return path


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("ROOT=/a", "/a"),
        ("MIRROR_ROOT = /a b ", "/a b"),
        ('ROOT="/a"', "/a"),
        ("ROOT='/a'", "/a"),
        ("ROOT=/a=b", "/a=b"),
        ("  # note\n\nROOT=/a", "/a"),
        ("ROOT=~/m", "/home/me/m"),
        ("ROOT=~", "/home/me"),
    ],
)
def test_cfg_20_env_file_format(env_file, line, value):
    env_file.write_text(line + "\n")
    assert read_env_file(env_file, Path("/home/me")) == {"ROOT": value}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# a\n\nFOO=1\n", "3: unknown key FOO"),
        ("ROOT\n", "1: expected KEY=VALUE"),
        ("ROOT=\n", "1: empty value for ROOT"),
        ('ROOT=""\n', "1: empty value for ROOT"),
        ("ROOT=/a\nMIRROR_ROOT=/b\n", "2: repeated key MIRROR_ROOT"),
        ("ROOT=a/b\n", "1: ROOT is not an absolute path: a/b"),
    ],
)
def test_cfg_21_env_file_errors(env_file, text, message):
    env_file.write_text(text)
    with pytest.raises(ConfigError) as caught:
        read_env_file(env_file, Path("/home/me"))
    assert str(caught.value) == f"{env_file}:{message}"


def test_missing_env_file(env_file):
    assert read_env_file(env_file, Path("/h")) == {}


def test_cfg_16_override_file_wins_over_config_and_environment(ctx, env_file):
    env_file.write_text("ROOT=/override\n")
    ctx.environ = {"MIRROR_ROOT": "/env"}
    for value in ("$MIRROR_ROOT", "/config", "$OTHER"):
        resolution = resolve_root(value, ctx)
        assert (resolution.root, resolution.origin) == (Path("/override"), "override file")
        assert resolution.files_read == (env_file,)


def test_cfg_16_empty_override_file_is_read_but_does_not_decide(ctx, env_file):
    env_file.write_text("# nothing\n")
    resolution = resolve_root("/config", ctx)
    assert (resolution.origin, resolution.files_read) == ("config", (env_file,))


@pytest.mark.parametrize(
    ("value", "root"),
    [("$MIRROR_ROOT", "/env"), ("${MIRROR_ROOT}/sub", "/env/sub"), ("$MIRROR_ROOT/x", "/env/x")],
)
def test_cfg_16_environment(ctx, value, root):
    ctx.environ = {"MIRROR_ROOT": "/env"}
    resolution = resolve_root(value, ctx)
    assert (resolution.root, resolution.origin) == (Path(root), "environment")
    assert resolution.files_read == ()


def test_cfg_16_home_is_expanded_also_from_the_environment(ctx):
    assert resolve_root("~/m", ctx).root == ctx.home / "m"
    assert resolve_root("~/m", ctx).origin == "config"
    ctx.environ = {"MIRROR_ROOT": "~/n"}
    assert resolve_root("$MIRROR_ROOT", ctx).root == ctx.home / "n"


@pytest.mark.parametrize("environ", [{}, {"MIRROR_ROOT": ""}])
def test_cfg_16_unset_variable(ctx, environ):
    ctx.environ = environ
    with pytest.raises(ConfigError) as caught:
        resolve_root("$MIRROR_ROOT", ctx)
    assert str(caught.value) == (
        "[mirror] root uses $MIRROR_ROOT, which is not set "
        "(set it in the environment or in ~/.config/databeets/mirror.env)"
    )


@pytest.mark.parametrize("value", ["$HOME/m", "/a/$MIRROR_ROOTS", "relative", "", "~other/m"])
def test_cfg_16_other_variables_and_relative_paths_are_errors(ctx, value):
    ctx.environ = {"MIRROR_ROOT": "/env", "HOME": "/h"}
    with pytest.raises(ConfigError, match=r"^\[mirror\] root"):
        resolve_root(value, ctx)


def test_cfg_18_resolving_creates_nothing(ctx):
    root = ctx.home / "new"
    resolve_root(str(root), ctx)
    assert not root.exists()

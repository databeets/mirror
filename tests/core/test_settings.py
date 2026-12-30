from __future__ import annotations

import pytest

from mirror.core.errors import ConfigError
from mirror.core.settings import Settings, load_settings


@pytest.fixture
def write(ctx):
    def _write(text: str):
        path = ctx.config_dir() / "mirror.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    return _write


def test_cfg_25_defaults(ctx, write):
    assert load_settings(ctx) == Settings(port=4280, path=None)
    path = write("")
    assert load_settings(ctx) == Settings(port=4280, path=path)


def test_cfg_25_port(ctx, write):
    path = write("[server]\nport = 5000\n")
    assert load_settings(ctx) == Settings(port=5000, path=path)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[server]\nport = 80\n", "must be 1024 to 65535"),
        ("[server]\nport = true\n", "expected an integer"),
        ("[server]\nhost = 'x'\n", r"unknown key \[server\] host"),
        ("[other]\n", r"unknown section \[other\]"),
    ],
)
def test_cfg_25_errors(ctx, write, text, message):
    write(text)
    with pytest.raises(ConfigError, match=message):
        load_settings(ctx)

from __future__ import annotations

from pathlib import Path

import pytest

from mirror.core.errors import ConfigError
from mirror.core.tomlconf import Table, load_toml


@pytest.fixture
def load(tmp_path):
    def _load(text: str) -> Table:
        path = tmp_path / "x.toml"
        path.write_text(text)
        return load_toml(path)

    return _load


def error(function, *args, **kwargs) -> str:
    with pytest.raises(ConfigError) as caught:
        function(*args, **kwargs)
    return str(caught.value)


def test_values_and_defaults(load):
    table = load('[a]\ns = "x"\ni = 2\nn = 1.5\nb = false\nl = ["p"]\none = "q"\n').table("a")
    assert table.string("s") == "x"
    assert table.string("s2", "d") == "d"
    assert table.integer("i", 1) == 2
    assert table.integer("i2", 7) == 7
    assert table.number("n", 0) == 1.5
    assert isinstance(table.number("i", 0), int)
    assert table.boolean("b", True) is False
    assert table.string_list("l") == ("p",)
    assert table.string_list("l2", ("z",)) == ("z",)
    assert table.string_or_list("one", ()) == ("q",)
    assert table.string_or_list("l", ()) == ("p",)
    assert table.has("s") and not table.has("zz")
    table.finish()


def test_cfg_3_unknown_keys_and_sections(load):
    document = load("[mirror]\ncolne = 1\n")
    document.table("mirror")
    assert error(document.finish) == "x.toml: unknown key [mirror] colne"
    assert error(load("[other]\n").finish) == "x.toml: unknown section [other]"
    assert error(load("top = 1\n").finish) == "x.toml: unknown key top"
    nested = load("[mirror.deep]\n")
    nested.table("mirror")
    assert error(nested.finish) == "x.toml: unknown section [mirror.deep]"


def test_cfg_3_wrong_types(load):
    table = load('[t]\ns = 1\ni = "x"\ni2 = 1.0\nl = [1]\nb = 0\n').table("t")
    assert error(table.string, "s") == "x.toml: [t] s: expected a string, got an integer"
    assert error(table.integer, "i", 1) == "x.toml: [t] i: expected an integer, got a string"
    assert "expected an integer, got a number" in error(table.integer, "i2", 1)
    assert "expected a list of strings" in error(table.string_list, "l")
    assert "expected a list of strings, got an integer" in error(table.string_list, "s")
    assert "expected a string or a list of strings" in error(table.string_or_list, "s", ())
    assert "expected a boolean" in error(table.boolean, "b", True)
    assert "expected a table" in error(load("t = 1\n").table, "t")


def test_cfg_3_a_boolean_is_not_a_number(load):
    table = load("[t]\nx = true\n").table("t")
    assert "expected an integer, got a boolean" in error(table.integer, "x", 1)
    assert "expected a number, got a boolean" in error(table.number, "x", 1)


def test_ranges_and_choices(load):
    table = load('[t]\ni = 40\nn = -1\ninf = inf\nc = "z"\n').table("t")
    assert error(table.integer, "i", 1, minimum=1, maximum=32).endswith("must be 1 to 32, got 40")
    assert error(table.number, "n", 1, minimum=0).endswith("must be 0 or more, got -1")
    assert "finite" in error(table.number, "inf", 1, minimum=0)
    assert error(table.string, "c", choices=("a", "b")).endswith('one of a, b; got "z"')


def test_required(load):
    document = load("")
    assert error(document.table, "m", required=True) == "x.toml: section [m] is required"
    assert error(document.table("m").string, "k", required=True) == "x.toml: [m] k: is required"
    assert error(document.table("m").string, "k") == "x.toml: [m] k: is required"


def test_tables(load):
    document = load("[orgs.a]\nk = 1\n[orgs.b]\n")
    tables = document.tables("orgs")
    assert [(name, table.name) for name, table in tables.items()] == [
        ("a", "orgs.a"),
        ("b", "orgs.b"),
    ]
    assert error(document.finish) == "x.toml: unknown key [orgs.a] k"
    assert error(load("[orgs]\na = 1\n").tables, "orgs") == (
        "x.toml: [orgs] a: expected a table, got an integer"
    )


def test_unreadable_files(load, tmp_path):
    assert "x.toml: not valid TOML" in error(load, "[")
    (tmp_path / "bad.toml").write_bytes(b"\xff")
    assert "bad.toml: not valid TOML" in error(load_toml, tmp_path / "bad.toml")
    assert "no such file" in error(load_toml, Path("/nonexistent/x.toml"))

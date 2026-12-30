"""Strict TOML reader: every key must be asked for, and every value has a checked type."""

from __future__ import annotations

import math
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from mirror.core.errors import ConfigError


class Table:
    """One TOML table with a record of which keys were consumed."""

    def __init__(self, data: Mapping[str, Any], *, file: Path, name: str) -> None:
        self.file = file
        self.name = name
        self._data = data
        self._used: set[str] = set()
        self._children: list[Table] = []

    def keys(self) -> list[str]:
        return list(self._data)

    def has(self, key: str) -> bool:
        return key in self._data

    def table(self, key: str, *, required: bool = False) -> Table:
        """The sub-table; an empty one when absent."""
        self._used.add(key)
        if key not in self._data:
            if required:
                raise ConfigError(f"{self.file.name}: section [{self._dotted(key)}] is required")
            value: Any = {}
        else:
            value = self._data[key]
            if not isinstance(value, dict):
                raise self._wrong_type(key, "a table", value)
        child = Table(value, file=self.file, name=self._dotted(key))
        self._children.append(child)
        return child

    def tables(self, key: str) -> dict[str, Table]:
        """A table that holds only tables, for example `orgs`."""
        parent = self.table(key)
        return {name: parent.table(name) for name in parent.keys()}

    def string(
        self,
        key: str,
        default: str | None = None,
        *,
        choices: Sequence[str] | None = None,
        required: bool = False,
    ) -> str:
        """An absent key without a default is an error, as with `required`."""
        self._used.add(key)
        if key not in self._data:
            if required or default is None:
                raise self._problem(key, "is required")
            return default
        value = self._data[key]
        if not isinstance(value, str):
            raise self._wrong_type(key, "a string", value)
        if choices is not None and value not in choices:
            raise self._problem(key, f'expected one of {", ".join(choices)}; got "{value}"')
        return value

    def integer(
        self,
        key: str,
        default: int,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int:
        self._used.add(key)
        value = self._data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise self._wrong_type(key, "an integer", value)
        self._check_range(key, value, minimum, maximum)
        return value

    def number(self, key: str, default: float, *, minimum: float | None = None) -> float:
        """An int when the TOML value is an integer."""
        self._used.add(key)
        value = self._data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise self._wrong_type(key, "a number", value)
        if not math.isfinite(value):
            raise self._problem(key, f"expected a finite number, got {value}")
        self._check_range(key, value, minimum, None)
        return value

    def boolean(self, key: str, default: bool) -> bool:
        self._used.add(key)
        value = self._data.get(key, default)
        if not isinstance(value, bool):
            raise self._wrong_type(key, "a boolean", value)
        return value

    def string_list(self, key: str, default: Sequence[str] = ()) -> tuple[str, ...]:
        self._used.add(key)
        value = self._data.get(key)
        if value is None:
            return tuple(default)
        return self._strings(key, value, "a list of strings")

    def string_or_list(self, key: str, default: Sequence[str]) -> tuple[str, ...]:
        self._used.add(key)
        value = self._data.get(key)
        if value is None:
            return tuple(default)
        if isinstance(value, str):
            return (value,)
        return self._strings(key, value, "a string or a list of strings")

    def finish(self) -> None:
        """Raise ConfigError for any key never asked for, here or in a sub-table handed out."""
        for key, value in self._data.items():
            if key in self._used:
                continue
            if isinstance(value, dict):
                raise ConfigError(f"{self.file.name}: unknown section [{self._dotted(key)}]")
            where = f"[{self.name}] {key}" if self.name else key
            raise ConfigError(f"{self.file.name}: unknown key {where}")
        for child in self._children:
            child.finish()

    def _dotted(self, key: str) -> str:
        return f"{self.name}.{key}" if self.name else key

    def _strings(self, key: str, value: Any, expected: str) -> tuple[str, ...]:
        if not isinstance(value, list):
            raise self._wrong_type(key, expected, value)
        for item in value:
            if not isinstance(item, str):
                raise self._problem(key, f"expected {expected}, got a list with {_kind(item)}")
        return tuple(value)

    def _check_range(
        self, key: str, value: float, minimum: float | None, maximum: float | None
    ) -> None:
        if (minimum is None or value >= minimum) and (maximum is None or value <= maximum):
            return
        if minimum is None:
            wanted = f"{maximum} or less"
        elif maximum is None:
            wanted = f"{minimum} or more"
        else:
            wanted = f"{minimum} to {maximum}"
        raise self._problem(key, f"must be {wanted}, got {value}")

    def _wrong_type(self, key: str, expected: str, value: Any) -> ConfigError:
        return self._problem(key, f"expected {expected}, got {_kind(value)}")

    def _problem(self, key: str, problem: str) -> ConfigError:
        where = f"[{self.name}] {key}" if self.name else key
        return ConfigError(f"{self.file.name}: {where}: {problem}")


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "a boolean"
    for kind, name in (
        (str, "a string"),
        (int, "an integer"),
        (float, "a number"),
        (list, "a list"),
        (dict, "a table"),
    ):
        if isinstance(value, kind):
            return name
    return "a date or time"


def load_toml(path: Path) -> Table:
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"no such file: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    except ValueError as exc:  # TOMLDecodeError and UnicodeDecodeError
        raise ConfigError(f"{path.name}: not valid TOML: {exc}") from exc
    return Table(data, file=path, name="")

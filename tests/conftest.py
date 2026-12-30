from __future__ import annotations

from pathlib import Path

import pytest

from mirror.core.context import Context
from mirror.core.testing import DEFAULT_START, FakeClock, FakeRunner, make_context


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(DEFAULT_START)


@pytest.fixture
def ctx(tmp_path: Path, runner: FakeRunner, clock: FakeClock) -> Context:
    return make_context(tmp_path, runner=runner, clock=clock)

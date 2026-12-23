from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "make_fixtures", REPO / "scripts/make_fixtures.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["make_fixtures"] = module
    spec.loader.exec_module(module)
    return module


fx = _load_generator()

from photoclean.config import AppPaths, Settings  # noqa: E402


@pytest.fixture(scope="session")
def fixture_master(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Built once; tests must not change it."""
    dest = tmp_path_factory.mktemp("fixtures") / "set"
    fx.build(dest)
    return dest


@pytest.fixture(scope="session")
def expected(fixture_master: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((fixture_master / "expected.json").read_text("utf-8"))
    return data


@pytest.fixture
def photos(fixture_master: Path, tmp_path: Path) -> Path:
    """A private copy of the fixture photos that a test may change."""
    dest = tmp_path / "photos"
    shutil.copytree(fixture_master / "photos", dest, symlinks=True)
    link = dest / "links" / "two.jpg"
    if link.exists():  # copytree turns hard links into separate files
        link.unlink()
        os.link(dest / "links" / "one.jpg", link)
    return dest


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppPaths:
    monkeypatch.setenv("PHOTOCLEAN_HOME", str(tmp_path / "home"))
    return AppPaths.default().ensure()


@pytest.fixture
def settings() -> Settings:
    return Settings(workers=2)


@pytest.fixture
def manager(paths: AppPaths):  # type: ignore[no-untyped-def]
    from helpers import make_manager

    m = make_manager(paths)
    yield m
    m.close()


@pytest.fixture(scope="module")
def scanned(fixture_master: Path, tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    """One scan of the fixtures, shared by the tests that only read results."""
    from helpers import make_manager, scan

    home = tmp_path_factory.mktemp("home")
    m = make_manager(AppPaths(home / "data", home / "cache", home / "logs"))
    yield scan(m, fixture_master / "photos")
    m.close()

"""The version has one value: pyproject's, the package's ``__version__``, and the .app's (gamgui.spec reads it)."""
from __future__ import annotations

import re
from pathlib import Path

import gamgui

ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_and_the_package_state_one_version():
    pyproject = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)[1]
    assert pyproject == gamgui.__version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", gamgui.__version__)


def test_the_app_bundle_takes_the_package_version():
    spec = (ROOT / "gamgui.spec").read_text()
    assert "version=VERSION" in spec and 'gamgui/__init__.py' in spec

"""Every module imports on this platform. On Windows CI this is what catches a POSIX-only import (fcntl, pwd)
before anything else runs."""

from __future__ import annotations

import importlib
import pkgutil

import pytest

import gamgui

MODULES = sorted(m.name for m in pkgutil.walk_packages(gamgui.__path__, "gamgui."))


@pytest.mark.parametrize("name", MODULES)
def test_the_module_imports(name):
    importlib.import_module(name)

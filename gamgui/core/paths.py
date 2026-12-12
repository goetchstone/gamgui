"""Per-OS location for GamGUI's local data.

Keeps the on-disk footprint portable so the app isn't macOS-bound: the audit log, onboarding
runbooks, calendar index, and the ephemeral GAM config all live under one app-data directory that
resolves to the right place per platform — macOS Application Support, Windows %LOCALAPPDATA%,
Linux $XDG_DATA_HOME (or ~/.local/share). (`keyring` already abstracts the secret store per-OS.)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

APP_NAME = "GamGUI"


def app_data_dir() -> Path:
    """The base directory for GamGUI's local data on this OS (not created here)."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:  # linux / other POSIX
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / APP_NAME


def write_private(path: Path, text: str) -> None:
    """Replace *path* with *text*, whole or not at all: a temp file in the same folder, made ``0600``, synced, then
    renamed over it. Writing in place truncates first, so a quit, crash or full disk mid-write left a cut-off file
    that the next load set aside, and the operator's saved templates and roles were gone from the screen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")   # 0600 from the start
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise

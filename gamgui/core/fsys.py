"""File calls that differ between macOS/Linux and Windows.

On macOS and Linux every function here is the plain POSIX call the stores used before: a folder is held
open as a descriptor and files are opened relative to it with O_NOFOLLOW, so a link swapped in can't
redirect a read, a write or a wipe.

Windows has no dir_fd, no O_NOFOLLOW and no owner uid. There a "folder" is its path, and every name is
checked with lstat first: a symlink or junction (any reparse point) is refused the way O_NOFOLLOW
refuses a link. That check and the open are two steps, so a link swapped in between them is followed.
On Windows that window is accepted (SECURITY.md); a process that can plant one runs as the operator.

Tests can force the Windows version on macOS (``emulate_windows``) so it runs in the normal suite.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
from pathlib import Path
from typing import List, Union

WINDOWS = sys.platform == "win32"
_emulate = False            # tests only: run the Windows code paths here

O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
O_BINARY = getattr(os, "O_BINARY", 0)    # Windows opens in text mode without it and rewrites newlines


def emulate_windows(on: bool) -> None:
    """Tests only: use the Windows code paths on this machine."""
    global _emulate
    _emulate = on


def windows() -> bool:
    return WINDOWS or _emulate


Dir = Union[int, "PathDir"]


class PathDir:
    """A folder on Windows: its path, checked not to be a link when it was opened."""

    def __init__(self, path: str) -> None:
        self.path = path

    def join(self, name: str) -> str:
        if not name or name in (".", "..") or os.sep in name or (os.altsep and os.altsep in name):
            raise OSError(errno.EINVAL, "not a plain file name", name)
        return os.path.join(self.path, name)


def _is_link(st: os.stat_result) -> bool:
    """A symlink, or on Windows any reparse point (a junction or mount point too)."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


is_link = _is_link


def _lstat_not_link(path: str) -> os.stat_result:
    st = os.lstat(path)
    if _is_link(st):
        raise OSError(errno.ELOOP, "is a link", path)
    return st


def open_dir(path: Union[str, Path]) -> Dir:
    """Hold the folder at *path*, refusing a link (OSError ELOOP or ENOTDIR)."""
    if not windows():
        return os.open(path, os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
    p = os.fspath(path)
    st = _lstat_not_link(p)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(errno.ENOTDIR, "not a folder", p)
    return PathDir(p)


def close_dir(d: Dir) -> None:
    if isinstance(d, int):
        os.close(d)


def dir_stat(d: Dir) -> os.stat_result:
    return os.fstat(d) if isinstance(d, int) else os.stat(d.path)


def open_in(d: Dir, name: str, flags: int, mode: int = 0o600) -> int:
    """Open *name* inside *d* without following a link. *flags* must not carry O_NOFOLLOW; it is added."""
    if isinstance(d, int):
        return os.open(name, flags | O_NOFOLLOW, mode, dir_fd=d)
    path = d.join(name)
    try:
        _lstat_not_link(path)
    except FileNotFoundError:
        if not flags & os.O_CREAT:
            raise
    return os.open(path, flags | O_BINARY, mode)


def stat_in(d: Dir, name: str) -> os.stat_result:
    """lstat of *name* inside *d*."""
    if isinstance(d, int):
        return os.stat(name, dir_fd=d, follow_symlinks=False)
    return os.lstat(d.join(name))


def list_in(d: Dir) -> List[str]:
    return os.listdir(d) if isinstance(d, int) else os.listdir(d.path)


def replace_in(d: Dir, src: str, dst: str) -> None:
    if isinstance(d, int):
        os.replace(src, dst, src_dir_fd=d, dst_dir_fd=d)
    else:
        os.replace(d.join(src), d.join(dst))


def rename_in(d: Dir, src: str, dst: str) -> None:
    """Rename that refuses to replace an existing *dst* on every platform (Windows' rename already does)."""
    if isinstance(d, int):
        os.rename(src, dst, src_dir_fd=d, dst_dir_fd=d)
    else:
        os.rename(d.join(src), d.join(dst))


def unlink_in(d: Dir, name: str) -> None:
    if isinstance(d, int):
        os.unlink(name, dir_fd=d)
    else:
        os.unlink(d.join(name))


def open_file(path: Union[str, Path], flags: int, mode: int = 0o600) -> int:
    """Open *path* without following a link at its last name."""
    if not windows():
        return os.open(path, flags | O_NOFOLLOW, mode)
    p = os.fspath(path)
    try:
        _lstat_not_link(p)
    except FileNotFoundError:
        if not flags & os.O_CREAT:
            raise
    return os.open(p, flags | O_BINARY, mode)


def make_private(fd: int, mode: int) -> None:
    """chmod through the descriptor. Windows has no mode bits to set: %LOCALAPPDATA% is the user's own."""
    if not windows():
        os.fchmod(fd, mode)


def mine(st: os.stat_result) -> bool:
    """Owned by this user. Windows reports no owner here; the user's profile folder is theirs."""
    if windows():
        return True
    return st.st_uid == os.getuid()


def pid_alive(pid: int) -> bool:
    """Whether process *pid* exists. Never os.kill(pid, 0) on Windows: there it ends the process."""
    if pid <= 0:
        return False
    if not WINDOWS:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True        # e.g. EPERM: it exists, it just isn't ours
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)          # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, pid)                 # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # type: ignore[attr-defined]  # ERROR_ACCESS_DENIED: it exists
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259                                      # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)

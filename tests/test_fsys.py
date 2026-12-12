"""core/fsys: the POSIX calls as they were, and the Windows path-based version, which runs here too (emulated)."""

from __future__ import annotations

import errno
import os
import sys

import pytest

from gamgui.core import fsys


@pytest.fixture(params=["posix", "windows"])
def mode(request, monkeypatch):
    if request.param == "posix" and sys.platform == "win32":
        pytest.skip("the POSIX calls don't exist on Windows")
    monkeypatch.setattr(fsys, "_emulate", request.param == "windows")
    return request.param


def test_a_folder_and_its_files_round_trip(tmp_path, mode):
    d = fsys.open_dir(tmp_path)
    try:
        fd = fsys.open_in(d, "a.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b"one\ntwo\n")
        os.close(fd)
        assert fsys.list_in(d) == ["a.txt"]
        fsys.replace_in(d, "a.txt", "b.txt")
        fd = fsys.open_in(d, "b.txt", os.O_RDONLY)
        assert os.read(fd, 100) == b"one\ntwo\n"          # bytes as written, no newline rewriting
        os.close(fd)
        assert fsys.stat_in(d, "b.txt").st_size == 8
        fsys.unlink_in(d, "b.txt")
        assert fsys.list_in(d) == []
    finally:
        fsys.close_dir(d)


def test_a_linked_folder_is_refused(tmp_path, mode):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(OSError) as exc:
        fsys.open_dir(tmp_path / "link")
    assert exc.value.errno in (errno.ELOOP, errno.ENOTDIR)


def test_a_linked_file_is_refused_for_reading_and_writing(tmp_path, mode):
    target = tmp_path / "target"
    target.write_text("keep")
    (tmp_path / "f").symlink_to(target)
    d = fsys.open_dir(tmp_path)
    try:
        for flags in (os.O_RDONLY, os.O_WRONLY):
            with pytest.raises(OSError):
                fsys.open_in(d, "f", flags)
    finally:
        fsys.close_dir(d)
    with pytest.raises(OSError):
        fsys.open_file(tmp_path / "f", os.O_WRONLY)
    assert target.read_text() == "keep"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "../x"])
def test_a_name_that_leaves_the_folder_is_refused(tmp_path, name, monkeypatch):
    monkeypatch.setattr(fsys, "_emulate", True)
    d = fsys.open_dir(tmp_path)
    with pytest.raises(OSError):
        fsys.open_in(d, name, os.O_RDONLY)


def test_pid_alive_knows_this_process_and_refuses_group_ids():
    assert fsys.pid_alive(os.getpid())
    assert not fsys.pid_alive(0) and not fsys.pid_alive(-1)


def test_a_finished_process_is_not_alive_and_asking_never_ends_one():
    # On Windows os.kill(pid, 0) ends the process; pid_alive must only look (OpenProcess there).
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert fsys.pid_alive(child.pid)
        assert fsys.pid_alive(child.pid) and child.poll() is None       # still running after being asked twice
    finally:
        child.kill()
        child.wait()
    assert not fsys.pid_alive(child.pid)

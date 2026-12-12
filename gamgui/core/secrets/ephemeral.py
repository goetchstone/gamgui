"""Ephemeral GAMCFGDIR materialization.

GAM needs its credential files present on disk. We don't keep them on disk — they live in the
Keychain. So for the duration of each authenticated ``gam`` call we:

1. create a private temp dir (``chmod 700``),
2. write the credentials from the vault into it (each file ``chmod 600``),
3. hand the dir path to the caller to use as ``GAMCFGDIR``,
4. on exit — even on error — write any refreshed ``oauth2.txt`` back to the vault, then wipe the dir.

The real protection is the short lifetime + restrictive perms + private location, not cryptographic
shredding (APFS/SSD make true secure-erase unreliable; we best-effort overwrite anyway).

``__exit__`` is the primary wipe, but it can be skipped entirely — the server runs in a daemon
thread that the interpreter kills mid-call at shutdown. Two backstops cover that: an ``atexit``
handler that wipes everything still registered in :data:`_LIVE`, and a sweep that removes dirs whose
owning process (recorded in a ``.pid`` file) is gone — or that have outlived any plausible call.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from types import TracebackType
from typing import Optional, Type

from .. import fsys
from ..paths import app_data_dir
from .vault import FILENAMES, SecretsVault

_REQUIRED = ("oauth2service", "oauth2")

# Name of the owner-PID marker written into every ephemeral dir. Dotted so it can't collide with a
# GAM config filename; GAM only reads the files it knows about, so the extra entry is inert.
_PID_FILENAME = ".gamgui.pid"

# How long a live-looking owner PID may protect a dir from the sweep. PIDs are recycled — and
# restart from low numbers after a reboot — so an orphan's number is eventually reused by an
# unrelated process (often one we can't signal, which `fsys.pid_alive` has to read as alive). Without a
# ceiling such a dir would keep its plaintext credentials forever. No real in-flight gam call lasts
# a day, so past this point "the owner is alive" stops being a credible claim.
_LIVE_PID_TRUST_SECONDS = 24 * 60 * 60

# Realpaths of the dirs materialized by this process that haven't been wiped yet.
_LIVE: set[str] = set()


def _key(path: Path) -> str:
    return os.path.realpath(path)


def app_runtime_dir() -> Path:
    """Private base directory for transient runtime files (created ``0700``)."""
    base = app_data_dir() / "run"
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    return base


# The overwrite goes in fixed-size chunks, and stops after _ZERO_MAX_BYTES. Every file we write here
# is a few KB (the credentials, the pid marker, GAM's refreshed oauth2.txt), so the cap never cuts
# one short. It exists for a file we did NOT write: zeroing a planted huge sparse file in one
# allocation (b"\x00" * st_size) crashed the startup sweep with MemoryError, or on macOS, which grants
# the allocation, memset the whole size; zeroing it all in chunks would instead fill the disk.
_ZERO_CHUNK = 1 << 16
_ZERO_MAX_BYTES = 1 << 20


def _zero_file(dir_fd: fsys.Dir, name: str) -> None:
    # open_in adds O_NOFOLLOW (on Windows, refuses a link first): a planted symlink can't aim the
    # zeroing at a file outside the dir. O_NONBLOCK: a FIFO fails fast (ENXIO) instead of blocking the
    # wipe until something opens its other end.
    fd = fsys.open_in(dir_fd, name, os.O_WRONLY | fsys.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode):
            size = min(st.st_size, _ZERO_MAX_BYTES)
            chunk = b"\x00" * min(_ZERO_CHUNK, size)
            written = 0
            while written < size:
                n = os.write(fd, chunk[:size - written])
                if n <= 0:
                    break           # no progress: stop; removal is what matters
                written += n
            os.fsync(fd)
    finally:
        os.close(fd)


def _shred_dir(path: Path) -> None:
    """Best-effort zero every regular file directly under *path*, then remove the tree. Never raises.

    Never follows a symlink. *path* is opened ``O_NOFOLLOW``, so a ``gamcfg-*`` link to another
    directory is left alone rather than having its target's files zeroed; each file is opened
    ``O_NOFOLLOW`` relative to that descriptor, so a link inside the dir is skipped; and ``rmtree``
    refuses a symlinked top level and unlinks (never descends) links below it.
    """
    try:
        dir_fd = fsys.open_dir(path)
    except OSError:
        return  # gone, not a directory, or a symlink: nothing here is ours to wipe
    try:
        for name in fsys.list_in(dir_fd):
            try:
                _zero_file(dir_fd, name)
            except OSError:
                pass  # best-effort overwrite; removal below is what matters
    except OSError:
        pass
    finally:
        fsys.close_dir(dir_fd)
    _remove_tree(path)


def _remove_tree(path: Path) -> None:
    """rmtree that never raises. On Windows a read-only file can't be deleted, so the read-only bit is cleared (on the
    file itself, never through a link) and the delete tried again; a credential file left behind there was the failure
    CI caught. Elsewhere this is the plain ``rmtree(ignore_errors=True)`` it always was."""
    if not fsys.WINDOWS:
        shutil.rmtree(path, ignore_errors=True)
        return

    def retry(func, p, _exc) -> None:
        try:
            if not fsys.is_link(os.lstat(p)):     # a symlink or a junction: its target is never touched
                os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=retry)
        else:
            shutil.rmtree(path, onerror=retry)
    except OSError:
        pass


def wipe_live_configs() -> None:
    """Wipe every dir this process materialized but never wiped.

    Registered with :mod:`atexit`, which runs on the main thread once ``main()`` returns — exactly
    the path that leaks today, since a ``gam`` call still in flight dies with the daemon server
    thread and its ``__exit__`` never runs. Also called explicitly at shutdown so the credentials
    are gone before the interpreter finishes tearing down.
    """
    for key in list(_LIVE):
        try:
            _shred_dir(Path(key))
        except Exception as exc:  # a failed cleanup must never mask the real exit, nor go unseen
            _report_unwiped(key, type(exc).__name__)
        else:
            if _survived(key):  # _shred_dir swallows a failed removal; this is where it shows
                _report_unwiped(key, "still on disk")
    _LIVE.clear()


def _survived(key: str) -> bool:
    """True when the credential dir at *key* is still there after a shred. A symlink in its place
    is not ours (``_shred_dir`` leaves it alone by design), so it isn't reported as a leak."""
    return os.path.lexists(key) and not os.path.islink(key)


def _report_unwiped(key: str, reason: str) -> None:
    """Tell stderr a credential dir may still hold plaintext: its path and *reason*, an exception's
    type name, never its message, which could echo file data. Never raises: it runs at exit."""
    stream = sys.stderr
    if stream is None:  # a windowed app can run without one
        return
    with contextlib.suppress(OSError, ValueError):  # a closed or broken stderr at interpreter exit
        stream.write(f"gamgui: could not wipe credential dir {key} ({reason})\n")
        stream.flush()


atexit.register(wipe_live_configs)


def _owner_pid(child: Path) -> Optional[int]:
    """PID recorded in *child*'s marker file, or None if absent/unreadable/nonsensical.

    Only a regular file counts: a symlinked marker is not followed, and a FIFO (``O_NONBLOCK``)
    can't hang the startup/shutdown sweep waiting for a writer.
    """
    try:
        fd = fsys.open_file(child / _PID_FILENAME, os.O_RDONLY | fsys.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        pid = int(os.read(fd, 64).decode("utf-8").strip())
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return pid if pid > 0 else None  # 0/negative mean "process group" to os.kill — never pass those


def sweep_stale_configs(base_dir: Optional[Path] = None, max_age_seconds: float = 600) -> int:
    """Remove orphaned ``gamcfg-*`` dirs left by a crash/force-kill before the wipe could run.

    Normal exits wipe their own dir; this is the safety net for SIGKILL. A dir whose recorded owner
    PID is dead is orphaned by definition and goes immediately, whatever its age — age alone is a
    bad proxy, because an orphaned ``gam`` child keeps touching the dir and pushes eligibility out.
    A live-looking owner buys the dir a reprieve, but only up to :data:`_LIVE_PID_TRUST_SECONDS`;
    that ceiling is deliberately independent of *max_age_seconds* so the shutdown sweep
    (``max_age_seconds=0``) still can't shred a second instance's dir mid-``gam``-call. Dirs with no
    usable marker fall back to the age rule. Dirs this process is still using are never touched.
    Returns the number of stale directories removed.
    """
    base = Path(base_dir) if base_dir else app_runtime_dir()
    removed = 0
    now = time.time()
    try:
        for child in base.glob("gamcfg-*"):
            try:
                # A symlink is never ours (mkdtemp makes real dirs): following one would shred
                # whatever directory it points at.
                if child.is_symlink() or not child.is_dir() or _key(child) in _LIVE:
                    continue
                pid = _owner_pid(child)
                age = now - child.lstat().st_mtime
                if pid is None:
                    stale = age > max_age_seconds
                elif not fsys.pid_alive(pid):  # never os.kill(pid, 0): on Windows that ends the process
                    stale = True
                else:
                    stale = age > _LIVE_PID_TRUST_SECONDS
                if stale:
                    _shred_dir(child)
                    removed += 1
            except OSError:
                pass
    except OSError:
        pass
    return removed


def _sha(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class EphemeralConfig:
    """Context manager yielding a ``GAMCFGDIR`` path populated from the vault.

    Parameters
    ----------
    vault: the secret store to read credentials from / write refreshed tokens back to.
    domain: the Workspace domain whose credentials to materialize.
    require: if True (default), raise if the credentials needed to act as the domain are missing.
    base_dir: parent dir for the temp dir (tests pass a tmp path); defaults to the app runtime dir.
    """

    def __init__(
        self,
        vault: SecretsVault,
        domain: str,
        require: bool = True,
        base_dir: Optional[Path] = None,
    ) -> None:
        self.vault = vault
        self.domain = domain
        self.require = require
        self.base_dir = Path(base_dir) if base_dir else app_runtime_dir()
        self.path: Optional[Path] = None
        self._oauth2_hash: Optional[str] = None

    def __enter__(self) -> Path:
        creds = self.vault.get_all(self.domain)
        if self.require:
            missing = [n for n in _REQUIRED if not creds.get(n)]
            if missing:
                raise PermissionError(
                    f"missing credentials for {self.domain}: {missing}. Complete setup first."
                )

        self.path = Path(tempfile.mkdtemp(prefix="gamcfg-", dir=str(self.base_dir)))
        # All-or-nothing from here: if setup dies partway, the caller never gets the path and so can
        # never run __exit__, which would strand a half-populated dir on disk (and in _LIVE) for the
        # rest of the process lifetime.
        try:
            os.chmod(self.path, 0o700)
            # Register before writing anything, so the atexit backstop can't miss a populated dir.
            _LIVE.add(_key(self.path))
            self._write_secret(self.path / _PID_FILENAME, str(os.getpid()))

            for name, value in creds.items():
                if value is None:
                    continue
                self._write_secret(self.path / FILENAMES[name], value)
                if name == "oauth2":
                    self._oauth2_hash = _sha(value)
        except BaseException:
            self._wipe()
            raise

        return self.path

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        try:
            self._write_back_refreshed_token()
        finally:
            self._wipe()

    # --- internals ---------------------------------------------------------------------
    @staticmethod
    def _write_secret(target: Path, value: str) -> None:
        # Open with 0600 from the start to avoid any world-readable window.
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | fsys.O_BINARY, 0o600)
        try:
            os.write(fd, value.encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(target, 0o600)

    def _write_back_refreshed_token(self) -> None:
        """GAM rewrites oauth2.txt when it refreshes the access token; persist the change, only while the
        vault still holds the token this call materialized. A re-import or a removal during the call stays:
        writing back would pair the old admin's token with the new key, or bring a removed one back."""
        if not self.path:
            return
        token_file = self.path / FILENAMES["oauth2"]
        if not token_file.exists():
            return
        try:
            new_value = token_file.read_text(encoding="utf-8")
        except OSError:
            return
        if new_value and _sha(new_value) != self._oauth2_hash:
            materialized = self._oauth2_hash
            if self.vault.replace_if_current(self.domain, "oauth2",
                                             lambda held: held is not None and _sha(held) == materialized, new_value):
                self._oauth2_hash = _sha(new_value)

    def _wipe(self) -> None:
        if not self.path:
            return
        key = _key(self.path)
        if self.path.exists():
            _shred_dir(self.path)
        if _survived(key):
            _report_unwiped(key, "still on disk")  # stays in _LIVE: the atexit wipe tries again
        else:
            _LIVE.discard(key)
        self.path = None

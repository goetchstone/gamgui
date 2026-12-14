"""The roster snapshot kept on this computer (plan 2026-11-11, C2.5).

A snapshot is student data: names and addresses of every teacher and student in a district, and who is in which class.
So it is kept the way this app keeps anything sensitive on disk (SECURITY.md):

- **One per domain**, a SQLite file in ``<app data>/roster/``: the folder `0700` and opened without following links, the
  file created `0600` under a temporary name and renamed into place, so a half-written snapshot never replaces a whole one.
- **For a stated number of days** (``KEEP_DAYS``). Past it, the next look deletes it. **Purge** deletes it at once.
- **Never the Directory.** The user cache stays in memory; this holds only what the SIS exported.

Nothing here talks to Google. The snapshot is what the planner (C3) compares with Classroom.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import sqlite3
import stat
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from . import fsys
from .paths import app_data_dir
from .roster import Class, Course, Enrollment, Issue, Person, School, Snapshot, Term

KEEP_DAYS = 14
_LOCK = threading.RLock()     # one save, read or purge at a time in this process; `_held` adds a flock for every process
_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE schools (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE terms (id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL);
CREATE TABLE courses (id TEXT PRIMARY KEY, title TEXT NOT NULL, code TEXT NOT NULL, school_id TEXT NOT NULL);
CREATE TABLE classes (id TEXT PRIMARY KEY, title TEXT NOT NULL, course_id TEXT NOT NULL, school_id TEXT NOT NULL,
                      term_ids TEXT NOT NULL, code TEXT NOT NULL, location TEXT NOT NULL);
CREATE TABLE people (id TEXT PRIMARY KEY, role TEXT NOT NULL, email TEXT NOT NULL, given TEXT NOT NULL, family TEXT NOT NULL);
CREATE TABLE enrollments (class_id TEXT NOT NULL, person_id TEXT NOT NULL, role TEXT NOT NULL, "primary" INTEGER NOT NULL);
CREATE TABLE issues (code TEXT NOT NULL, file TEXT NOT NULL, row INTEGER NOT NULL, source_id TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE issue_counts (code TEXT PRIMARY KEY, count INTEGER NOT NULL);
"""


class StoreError(Exception):
    """The snapshot couldn't be kept or read. ``str()`` says why, in words."""


def default_root() -> Path:
    return app_data_dir() / "roster"


# SQLite's primary result codes that say the file itself is bad: SQLITE_ERROR (a table or column missing), SQLITE_CORRUPT,
# SQLITE_MISMATCH, SQLITE_FORMAT, SQLITE_NOTADB. Every other code (SQLITE_IOERR, SQLITE_BUSY, SQLITE_CANTOPEN, SQLITE_NOMEM,
# SQLITE_INTERRUPT, SQLITE_FULL, …) is the disk or the moment failing a read, and says nothing about the roster.
_DAMAGED_CODES = frozenset({1, 11, 20, 24, 26})


def _damaged(exc: Exception) -> bool:
    """True when a failed read of the kept roster means its content is bad, so it is deleted; False when only the read
    failed (an I/O error, a busy or locked file), so it is kept and the next look tries again."""
    if not isinstance(exc, sqlite3.Error):
        return True                      # json.loads refused a stored value: the bytes are wrong
    code = getattr(exc, "sqlite_errorcode", None)        # Python 3.11+
    if code is not None:
        return (code & 0xFF) in _DAMAGED_CODES
    # Python 3.10 has no code: a DatabaseError that isn't an OperationalError is "not a database" or "malformed", and the
    # only OperationalError of content is a missing table or column.
    if isinstance(exc, sqlite3.OperationalError):
        return str(exc).startswith(("no such table", "no such column"))
    return isinstance(exc, sqlite3.DatabaseError)


def _lock(fd: int) -> None:
    """Wait for an exclusive lock on *fd*; closing it lets go. Windows has no flock: there it's msvcrt's byte lock, which
    gives up after ten one-second tries, so it is asked again until it holds."""
    if sys.platform == "win32":
        import msvcrt
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError as exc:
                if exc.errno != errno.EDEADLK:
                    raise
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)


def _utc(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RosterStore:
    """The roster snapshots kept in ``root``, one per domain."""

    def __init__(self, root: Optional[Path] = None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.root = Path(root) if root else default_root()
        self.now = now

    # --- the folder and the file --------------------------------------------------------------------------------------
    def _folder(self, make: bool) -> Optional[os.stat_result]:
        """What ``lstat`` says of the store's folder, refused if it's a link, not a folder or another user's. None when it
        doesn't exist and ``make`` is off."""
        try:
            info = os.lstat(self.root)
        except FileNotFoundError:
            if not make:
                return None
            self.root.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.mkdir(self.root, 0o700)
            except FileExistsError:
                pass
            info = os.lstat(self.root)
        if not stat.S_ISDIR(info.st_mode):
            raise StoreError(f"{self.root} isn't a folder (it may be a link), so no roster is kept there.")
        if not fsys.mine(info):
            raise StoreError(f"{self.root} belongs to another user, so no roster is kept there.")
        return info

    @contextlib.contextmanager
    def _held(self, make: bool) -> Iterator[Optional[Path]]:
        """The folder, `0700`, held for one save, read or purge: ``_LOCK`` for this process's threads, and an exclusive
        flock on the folder for every process sharing it (a dev run beside the installed app), so no sweep can delete a
        save another process is still writing. Windows can't lock a folder, so there the lock is a file beside it.
        None, unlocked, when there's no folder and ``make`` is off.

        The descriptor locked must be the folder ``lstat`` saw, and still be at ``root`` once the lock is had: a folder
        moved or swapped while a save waited is refused. Written into, the roster would land where no later look, expiry
        or Purge reaches, and two processes could lock two different folders. (A folder moved in the milliseconds of a save
        itself, after this check, makes that save fail and may leave its temp file in the moved folder: every file call
        goes by path, as ``sqlite3.connect`` takes only a path. Accepted: it takes the folder moved by hand mid-save, and that
        save says it failed.)"""
        with _LOCK:
            seen = self._folder(make)
            if seen is None:
                yield None
                return
            try:
                folder = fsys.open_dir(self.root)
            except OSError as exc:
                raise StoreError(f"Couldn't open the roster folder ({exc}).") from exc
            lock: Optional[int] = None
            try:
                held = fsys.dir_stat(folder)
                if (held.st_dev, held.st_ino) != (seen.st_dev, seen.st_ino):
                    raise StoreError(f"{self.root} changed as it was opened, so no roster is kept or read there.")
                if isinstance(folder, int):
                    fsys.make_private(folder, 0o700)     # the folder held, never one swapped in at its path
                    lock_fd = folder
                else:
                    # Windows can't hold a folder open to lock it: a lock file beside it (not in it, so the folder
                    # holds only rosters) stands in. It holds no data.
                    try:
                        lock = fsys.open_file(self._lock_path(), os.O_RDWR | os.O_CREAT | fsys.O_CLOEXEC, 0o600)
                    except OSError as exc:
                        raise StoreError(f"Couldn't open the roster's lock file {self._lock_path()} ({exc}).") from exc
                    lock_fd = lock
                _lock(lock_fd)
                try:
                    now = os.lstat(self.root)
                except OSError:
                    now = None
                if now is None or (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino):
                    raise StoreError(f"{self.root} was moved while the roster waited for it, so no roster is kept or "
                                     f"read there. Try again.")
                yield self.root
            finally:
                if lock is not None:
                    os.close(lock)
                fsys.close_dir(folder)       # closing the descriptor releases the lock

    def _lock_path(self) -> Path:
        """Where Windows takes the cross-process lock: a file beside the folder, named for it."""
        return self.root.parent / f".{self.root.name}.lock"

    def path(self, domain: str) -> Path:
        """The domain's snapshot file: named by a hash, so a domain's spelling never becomes a path."""
        key = hashlib.sha256(domain.strip().lower().encode()).hexdigest()[:24]
        return self.root / f"{key}.sqlite"

    def present(self, domain: str) -> bool:
        """Whether a file sits where the domain's roster is kept, read or not: after a read fails, the page shows Purge for
        it. Only for what to show; ``purge`` decides under the lock. False when the folder is one ``purge`` refuses (a link,
        not a folder, another user's), so a Purge that could never work isn't shown."""
        try:
            if self._folder(make=False) is None:
                return False
            os.lstat(self.path(domain))
        except (OSError, StoreError):
            return False
        return True

    def _unread(self, domain: str, message: str) -> StoreError:
        """A kept roster that couldn't be read, though its content isn't known to be bad. Kept, so a busy or failing disk
        never deletes a good roster; but never past ``KEEP_DAYS`` by the file's own age (the app never rewrites it in
        place, so its mtime is its save), since its stored dates can't be read: a stray journal SQLite can't roll back
        read only, or a file no one can open, would otherwise keep student data with no end. Returns the error to raise."""
        try:
            saved = datetime.fromtimestamp(os.lstat(self.path(domain)).st_mtime, timezone.utc)
        except OSError:
            return StoreError(message)
        now = self.now()
        if now < saved + timedelta(days=KEEP_DAYS) and saved <= now + timedelta(days=1):
            return StoreError(message)
        self._purge(domain)
        return StoreError("The kept roster couldn't be read and was past its days, so it was deleted. Upload the export "
                          "again.")

    # --- keep, read, purge --------------------------------------------------------------------------------------------
    def save(self, domain: str, snap: Snapshot, label: str, sha256: str) -> Dict[str, object]:
        """Keep ``snap`` as the domain's roster, replacing any earlier one. Returns its metadata. One save, read or purge
        at a time, across processes (``_held``): two saves of one domain once swept each other's temp file."""
        with self._held(make=True):
            return self._save(domain, snap, label, sha256)

    def _save(self, domain: str, snap: Snapshot, label: object, sha256: object) -> Dict[str, object]:
        final = self.path(domain)
        temp = final.with_name(f".saving-{os.getpid()}-{final.name}")
        try:
            self._sweep()                    # a save a quit cut off left its whole snapshot here: never kept
        except OSError as exc:
            raise StoreError(f"Couldn't keep the roster here ({exc}).") from exc
        now = self.now()
        meta = {"source": snap.source, "label": str(label or "")[:200], "sha256": str(sha256 or ""),
                "imported_at": _utc(now), "expires_at": _utc(now + timedelta(days=KEEP_DAYS)), "counts": snap.counts,
                "others": snap.others, "domain": domain.strip().lower()}
        try:
            fd = fsys.open_file(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | fsys.O_CLOEXEC, 0o600)
            os.close(fd)
            con = sqlite3.connect(temp)
            try:
                con.executescript(_SCHEMA)
                con.executemany("INSERT INTO meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
                con.executemany("INSERT INTO schools VALUES (?, ?)", [(s.id, s.name) for s in snap.schools.values()])
                con.executemany("INSERT INTO terms VALUES (?, ?, ?, ?, ?)",
                                [(t.id, t.title, t.kind, t.start, t.end) for t in snap.terms.values()])
                con.executemany("INSERT INTO courses VALUES (?, ?, ?, ?)",
                                [(c.id, c.title, c.code, c.school_id) for c in snap.courses.values()])
                con.executemany("INSERT INTO classes VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(c.id, c.title, c.course_id, c.school_id, json.dumps(list(c.term_ids)), c.code, c.location)
                                 for c in snap.classes.values()])
                con.executemany("INSERT INTO people VALUES (?, ?, ?, ?, ?)",
                                [(p.id, p.role, p.email, p.given, p.family) for p in snap.people.values()])
                con.executemany("INSERT INTO enrollments VALUES (?, ?, ?, ?)",
                                [(e.class_id, e.person_id, e.role, int(e.primary)) for e in snap.enrollments])
                con.executemany("INSERT INTO issues VALUES (?, ?, ?, ?, ?)",
                                [(i.code, i.file, i.row, i.source_id, i.detail) for i in snap.issue_sample])
                con.executemany("INSERT INTO issue_counts VALUES (?, ?)", list(snap.issue_counts.items()))
                con.commit()
            finally:
                con.close()
            os.chmod(temp, 0o600)
            os.replace(temp, final)
        except Exception as exc:  # noqa: BLE001 — OSError, sqlite3.Error, an unencodable string: the temp file never stays
            for leftover in (temp, Path(f"{temp}-journal")):
                try:
                    os.unlink(leftover)
                except OSError:
                    pass
            raise StoreError(f"Couldn't keep the roster here ({exc}).") from exc
        return meta

    def _sweep(self) -> None:
        """Delete every half-written save in the folder, of any domain and whichever process wrote it, and its journals.
        Called only under ``_held``, so none of them is still being written: each is a save a quit or crash cut off, and
        holds student data. A link is removed as a link, never followed; a folder by that name is left (it can't hold a
        save, and refusing on it once blocked a purge)."""
        for name in os.listdir(self.root):
            if name.startswith(".saving-") and name.endswith((".sqlite", ".sqlite-journal", ".sqlite-wal", ".sqlite-shm")):
                path = self.root / name
                if stat.S_ISDIR(os.lstat(path).st_mode):
                    continue
                os.unlink(path)

    def _open(self, domain: str) -> Optional[sqlite3.Connection]:
        path = self.path(domain)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise StoreError("The kept roster isn't a plain file, so it isn't read.")
        try:
            return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            raise self._unread(domain, f"Couldn't read the kept roster ({exc}).") from exc

    def meta(self, domain: str) -> Optional[Dict[str, object]]:
        """The kept roster's metadata, or None when there's none. One past its days is deleted here, and reads as none. One
        that can't be read is deleted too, and said: its days can't be told, and student data never stays unbounded. Every
        look sweeps half-written saves first: one a crash left would otherwise sit there with no Purge shown."""
        with self._held(make=False) as folder:
            return None if folder is None else self._meta(domain)

    def _meta(self, domain: str) -> Optional[Dict[str, object]]:
        try:
            self._sweep()
        except OSError as exc:
            raise StoreError(f"Couldn't delete a half-written copy of the kept roster ({exc}).") from exc
        con = self._open(domain)
        if con is None:
            return None
        try:
            meta = {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM meta")}
        except (sqlite3.Error, ValueError, TypeError) as exc:
            con.close()
            if not _damaged(exc):            # the disk failed the read, not the file: a good roster is never deleted for it
                raise self._unread(domain, "The kept roster couldn't be read just now. Try again; Purge still deletes it.") from exc
            self._purge(domain)
            raise StoreError(f"The kept roster couldn't be read ({exc}), so it was deleted. Upload the export again.") from exc
        finally:
            con.close()
        if self._expired(meta):
            self._purge(domain)
            return None
        return meta

    def _expired(self, meta: Dict[str, object]) -> bool:
        """Past its days, or its dates can't be read, or it says it was imported in the future: then it's deleted. Fails
        closed: the snapshot is student data, and a date it can't trust never keeps it. A stored expiry is never trusted
        past ``imported_at + KEEP_DAYS``."""
        try:
            imported = datetime.strptime(str(meta["imported_at"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            expires = datetime.strptime(str(meta["expires_at"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError, TypeError):
            return True
        now = self.now()
        return now >= min(expires, imported + timedelta(days=KEEP_DAYS)) or imported > now + timedelta(days=1)

    def load(self, domain: str) -> Optional[Snapshot]:
        """The kept roster, whole, or None when there's none (or it has expired)."""
        with self._held(make=False) as folder:
            return None if folder is None else self._load(domain)

    def _load(self, domain: str) -> Optional[Snapshot]:
        meta = self._meta(domain)
        if meta is None:
            return None
        con = self._open(domain)
        if con is None:
            return None
        try:
            others = meta.get("others", 0)
            snap = Snapshot(source=str(meta.get("source", "")), others=others if isinstance(others, int) else 0)
            snap.schools = {r[0]: School(*r) for r in con.execute("SELECT id, name FROM schools")}
            snap.terms = {r[0]: Term(*r) for r in con.execute('SELECT id, title, kind, start, "end" FROM terms')}
            snap.courses = {r[0]: Course(*r) for r in con.execute("SELECT id, title, code, school_id FROM courses")}
            snap.classes = {r[0]: Class(r[0], r[1], r[2], r[3], tuple(json.loads(r[4])), r[5], r[6]) for r in
                            con.execute("SELECT id, title, course_id, school_id, term_ids, code, location FROM classes")}
            snap.people = {r[0]: Person(*r) for r in con.execute("SELECT id, role, email, given, family FROM people")}
            snap.enrollments = [Enrollment(r[0], r[1], r[2], bool(r[3])) for r in
                                con.execute('SELECT class_id, person_id, role, "primary" FROM enrollments')]
            snap.issue_sample = [Issue(*r) for r in con.execute("SELECT code, file, row, source_id, detail FROM issues")]
            snap.issue_counts = dict(con.execute("SELECT code, count FROM issue_counts"))
            return snap
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise StoreError(f"Couldn't read the kept roster ({exc}).") from exc
        finally:
            con.close()

    def issues(self, domain: str) -> Optional[Tuple[Dict[str, int], List[Issue]]]:
        """The kept roster's issue counts and kept rows, without the rest of it: what the import page shows on every view
        (loading every person and enrolment to show them cost seconds on a district's roster). None when there's none."""
        with self._held(make=False) as folder:
            if folder is None or self._meta(domain) is None:
                return None
            con = self._open(domain)
            if con is None:
                return None
            try:
                counts = dict(con.execute("SELECT code, count FROM issue_counts"))
                rows = [Issue(*r) for r in con.execute("SELECT code, file, row, source_id, detail FROM issues")]
                return counts, rows
            except (sqlite3.Error, TypeError) as exc:
                raise StoreError(f"Couldn't read the kept roster ({exc}).") from exc
            finally:
                con.close()

    def purge(self, domain: str) -> bool:
        """Delete the domain's kept roster, and any half-written save of it. True when there was one."""
        with self._held(make=False) as folder:
            return False if folder is None else self._purge(domain)

    def _purge(self, domain: str) -> bool:
        path = self.path(domain)
        found = True
        try:
            os.unlink(path)                  # the snapshot first: nothing found after it may keep it
        except FileNotFoundError:
            found = False
        except OSError as exc:
            raise StoreError(f"Couldn't delete the kept roster ({exc}).") from exc
        for extra in ("-journal", "-wal", "-shm"):
            try:
                os.unlink(f"{path}{extra}")
            except OSError:
                pass
        try:
            self._sweep()                    # a half-written save holds the same student data
        except OSError as exc:
            raise StoreError(f"Deleted the kept roster, but not a half-written copy of it ({exc}).") from exc
        return found

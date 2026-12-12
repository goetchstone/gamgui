from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from gamgui.core import fsys
from gamgui.core.secrets import ephemeral
from gamgui.core.secrets.ephemeral import (
    _LIVE,
    _LIVE_PID_TRUST_SECONDS,
    _PID_FILENAME,
    EphemeralConfig,
    _shred_dir,
    sweep_stale_configs,
    wipe_live_configs,
)
from gamgui.core.secrets.vault import FILENAMES, InMemoryBackend, SecretsVault

REPO_ROOT = Path(__file__).resolve().parent.parent

_IS_ROOT = getattr(os, "geteuid", lambda: -1)() == 0      # os.geteuid doesn't exist on Windows


def _dead_pid() -> int:
    """A PID that is certainly not running (spawned, waited on, reaped)."""
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    return proc.pid


def _make_cfgdir(base: Path, name: str, pid: int | None = None) -> Path:
    d = base / name
    d.mkdir()
    if pid is not None:
        (d / _PID_FILENAME).write_text(str(pid), encoding="utf-8")
    return d


def _backdate(d: Path, seconds: float) -> None:
    when = os.stat(d).st_mtime - seconds
    os.utime(d, (when, when))


def test_materialize_writes_files_with_restrictive_perms(vault, domain, tmp_path):
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        if not fsys.windows():                     # Windows has no mode bits; the profile folder is private
            assert (os.stat(cfgdir).st_mode & 0o777) == 0o700
        for fname in FILENAMES.values():
            f = cfgdir / fname
            assert f.exists(), f"{fname} not materialized"
            if not fsys.windows():
                assert (os.stat(f).st_mode & 0o777) == 0o600
        saved = cfgdir
    # dir wiped after the block
    assert not saved.exists()


def test_owner_pid_marker_is_written_and_does_not_disturb_the_lifecycle(vault, domain, tmp_path):
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        marker = cfgdir / _PID_FILENAME
        assert marker.read_text(encoding="utf-8") == str(os.getpid())
        if not fsys.windows():                     # Windows has no mode bits
            assert (os.stat(marker).st_mode & 0o777) == 0o600
        assert os.path.realpath(cfgdir) in _LIVE
        saved = cfgdir
    assert not saved.exists()
    assert os.path.realpath(saved) not in _LIVE


def test_missing_required_credentials_raises(tmp_path):
    empty = SecretsVault(backend=InMemoryBackend())
    with pytest.raises(PermissionError):
        with EphemeralConfig(empty, "x.com", base_dir=tmp_path):
            pass


def test_a_refresh_does_not_undo_a_re_import(vault, domain, tmp_path):
    # A call's refreshed token used to replace whatever was stored, pairing the old admin's token with the new key.
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        vault.set(domain, "oauth2", "re-imported")
        (cfgdir / FILENAMES["oauth2"]).write_text("refreshed-value", encoding="utf-8")
    assert vault.get(domain, "oauth2") == "re-imported"


def test_a_refresh_does_not_bring_back_a_removed_token(vault, domain, tmp_path):
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        vault.delete(domain, "oauth2")
        (cfgdir / FILENAMES["oauth2"]).write_text("refreshed-value", encoding="utf-8")
    assert vault.get(domain, "oauth2") is None


def test_the_second_of_two_refreshes_leaves_the_first(vault, domain, tmp_path):
    # Reads run side by side, each with the same token. The first to finish is written back; the other leaves it.
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with EphemeralConfig(vault, domain, base_dir=tmp_path / "a") as first, \
         EphemeralConfig(vault, domain, base_dir=tmp_path / "b") as second:
        (first / FILENAMES["oauth2"]).write_text("refreshed-1", encoding="utf-8")
        (second / FILENAMES["oauth2"]).write_text("refreshed-2", encoding="utf-8")
    assert vault.get(domain, "oauth2") == "refreshed-2"      # the inner block ends first


def test_the_write_back_compares_the_store_not_a_stale_cache(domain, tmp_path):
    # The vault's cache can hold the old value while the Keychain has moved on (another process, a lock and re-read).
    from gamgui.core.secrets.vault import InMemoryBackend, SecretsVault

    backend = InMemoryBackend()
    v = SecretsVault(backend=backend, cache_ttl=3600)
    v.set_all(domain, {"oauth2": "old", "oauth2service": "{}"})
    with EphemeralConfig(v, domain, base_dir=tmp_path) as cfgdir:
        backend.set_password(f"gamgui:{domain}", "oauth2", "re-imported")
        (cfgdir / FILENAMES["oauth2"]).write_text("refreshed-value", encoding="utf-8")
    assert backend.get_password(f"gamgui:{domain}", "oauth2") == "re-imported"


def test_replace_if_current_is_one_step_under_writes(vault, domain):
    import threading

    vault.set(domain, "oauth2", "a")
    entered, release = threading.Event(), threading.Event()

    def slow(held):   # another write mid-look must wait for the lock
        entered.set()
        release.wait(1)
        return held == "a"

    worker = threading.Thread(target=lambda: vault.replace_if_current(domain, "oauth2", slow, "swapped"))
    worker.start()
    entered.wait(1)
    other = threading.Thread(target=lambda: vault.set(domain, "oauth2", "re-imported"))
    other.start()
    other.join(0.05)
    assert other.is_alive()            # the plain set waits
    release.set()
    worker.join(); other.join()
    assert vault.get(domain, "oauth2") == "re-imported"


def test_oauth2_token_write_back(vault, domain, tmp_path):
    # Simulate GAM refreshing the token by rewriting oauth2.txt inside the block.
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        (cfgdir / FILENAMES["oauth2"]).write_text("refreshed-value", encoding="utf-8")
    assert vault.get(domain, "oauth2") == "refreshed-value"


def test_sweep_stale_configs(tmp_path):
    old = _make_cfgdir(tmp_path, "gamcfg-old")
    fresh = _make_cfgdir(tmp_path, "gamcfg-fresh")
    other = tmp_path / "keep-me"
    other.mkdir()
    past = os.stat(old).st_atime - 3600
    os.utime(old, (past, past))  # backdate so it looks orphaned

    removed = sweep_stale_configs(base_dir=tmp_path, max_age_seconds=600)
    assert removed == 1
    assert not old.exists()      # orphaned -> swept
    assert fresh.exists()        # too recent, no owner recorded -> kept
    assert other.exists()        # not a gamcfg-* dir -> untouched


def test_sweep_removes_recent_dir_whose_owner_is_dead(tmp_path):
    dead = _make_cfgdir(tmp_path, "gamcfg-dead", pid=_dead_pid())
    (dead / FILENAMES["oauth2service"]).write_text("secret", encoding="utf-8")

    # Brand new (mtime = now), so only the PID check can catch it.
    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=600) == 1
    assert not dead.exists()


def test_sweep_removes_dir_with_dead_owner_however_generous_the_age_rule(tmp_path):
    dead = _make_cfgdir(tmp_path, "gamcfg-dead", pid=_dead_pid())

    # mtime = now and a year-long grace period: only the "owner is gone" rule can justify removal.
    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=365 * 86400) == 1
    assert not dead.exists()


def test_sweep_keeps_dir_owned_by_a_live_process(tmp_path):
    live = _make_cfgdir(tmp_path, "gamcfg-live", pid=os.getpid())
    past = os.stat(live).st_atime - 3600
    os.utime(live, (past, past))  # old, but still in use -> the PID wins over the age rule

    # max_age_seconds=0 is the shutdown sweep; it must not shred a concurrent instance's dir.
    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=0) == 0
    assert live.exists()


def test_sweep_removes_live_owner_dir_past_the_trust_ceiling(tmp_path):
    """PIDs get recycled, so a live-looking owner only protects a dir for a bounded window."""
    stale = _make_cfgdir(tmp_path, "gamcfg-recycled-pid", pid=os.getpid())
    _backdate(stale, _LIVE_PID_TRUST_SECONDS + 3600)

    # Generous age rule: the ceiling is what removes this, not max_age_seconds.
    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=365 * 86400) == 1
    assert not stale.exists()


def test_sweep_falls_back_to_the_age_rule_for_a_corrupt_marker(tmp_path):
    old = _make_cfgdir(tmp_path, "gamcfg-corrupt-old")
    (old / _PID_FILENAME).write_text("not-a-pid\n", encoding="utf-8")
    _backdate(old, 3600)
    fresh = _make_cfgdir(tmp_path, "gamcfg-corrupt-fresh")
    (fresh / _PID_FILENAME).write_text("", encoding="utf-8")

    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=600) == 1
    assert not old.exists()
    assert fresh.exists()


def test_sweep_never_touches_a_dir_this_process_is_using(vault, domain, tmp_path):
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=0) == 0
        assert (cfgdir / FILENAMES["oauth2"]).exists()


def test_wipe_live_configs_cleans_up_when_exit_never_ran(vault, domain, tmp_path):
    cfg = EphemeralConfig(vault, domain, base_dir=tmp_path)
    cfgdir = cfg.__enter__()  # deliberately no __exit__: the daemon-thread-killed case
    assert (cfgdir / FILENAMES["oauth2service"]).exists()

    wipe_live_configs()  # what atexit runs
    assert not cfgdir.exists()
    assert os.path.realpath(cfgdir) not in _LIVE
    wipe_live_configs()  # idempotent


def test_atexit_hook_wipes_dir_on_interpreter_exit(tmp_path):
    """End-to-end: the process exits mid-call and the credentials must not survive it."""
    script = textwrap.dedent(
        """
        import sys
        from gamgui.core.secrets.ephemeral import EphemeralConfig
        from gamgui.core.secrets.vault import InMemoryBackend, SecretsVault

        vault = SecretsVault(backend=InMemoryBackend())
        vault.set_all("example.com", {"oauth2": "tok", "oauth2service": "{}"})
        cfg = EphemeralConfig(vault, "example.com", base_dir=sys.argv[1])
        print(cfg.__enter__(), flush=True)  # never exited — atexit has to clean up
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    leaked = Path(proc.stdout.strip())
    assert leaked.name.startswith("gamcfg-")
    assert not leaked.exists(), "credentials survived interpreter exit"
    assert list(tmp_path.iterdir()) == []


def test_failed_enter_leaves_nothing_on_disk_or_registered(vault, domain, tmp_path, monkeypatch):
    """The caller never gets the path, so it can never call __exit__ — __enter__ must clean up."""
    real_write = EphemeralConfig._write_secret

    def exploding_write(target: Path, value: str) -> None:
        if target.name == FILENAMES["oauth2"]:
            raise KeyboardInterrupt("interrupted mid-materialization")
        real_write(target, value)

    monkeypatch.setattr(EphemeralConfig, "_write_secret", staticmethod(exploding_write))
    before = set(_LIVE)

    cfg = EphemeralConfig(vault, domain, base_dir=tmp_path)
    with pytest.raises(KeyboardInterrupt):
        cfg.__enter__()

    assert list(tmp_path.iterdir()) == []
    assert set(_LIVE) == before
    assert cfg.path is None


def test_dir_wiped_even_on_exception(vault, domain, tmp_path):
    captured = {}
    with pytest.raises(RuntimeError):
        with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
            captured["path"] = cfgdir
            assert cfgdir.exists()
            raise RuntimeError("boom")
    assert not captured["path"].exists()


# --- error paths: a cleanup step that fails must never stop the rest of the wipe ---------------------

@pytest.mark.skipif(_IS_ROOT, reason="root can open a read-only file for writing")
def test_shred_dir_still_removes_a_file_it_cannot_overwrite(tmp_path):
    d = _make_cfgdir(tmp_path, "gamcfg-ro")
    secret = d / FILENAMES["oauth2"]
    secret.write_text("secret", encoding="utf-8")
    secret.chmod(0o400)                      # the zero-overwrite fails; removal must still happen
    _shred_dir(d)
    assert not d.exists()


_PLANTED = 256 << 20   # a sparse file far larger than any credential (those are a few KB)


def test_zeroing_a_huge_sparse_file_is_bounded_in_memory_and_disk(tmp_path):
    # `_zero_file` allocated the whole file size at once (b"\x00" * st_size). A huge sparse file planted
    # in a gamcfg-* dir made the startup sweep allocate (and then write) that much: MemoryError where
    # the allocation is refused — the sweep catches only OSError, so startup crashed — and on macOS,
    # which grants it, a memset of the whole size. The overwrite is now chunked and capped.
    import tracemalloc

    d = _make_cfgdir(tmp_path, "gamcfg-sparse")
    big = d / "planted"
    with open(big, "wb") as fh:
        fh.write(b"secret")                         # a head that must still be overwritten
        fh.truncate(_PLANTED)
    dir_fd = fsys.open_dir(d)
    tracemalloc.start()
    try:
        ephemeral._zero_file(dir_fd, "planted")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        fsys.close_dir(dir_fd)
    assert peak < 1 << 20, peak                     # not the file's size
    with open(big, "rb") as fh:
        assert fh.read(6) == b"\0" * 6              # the head was overwritten
    if hasattr(os.stat(big), "st_blocks"):          # Windows reports no block count
        assert os.stat(big).st_blocks * 512 < 8 << 20   # and the disk was not filled with its zeros


def test_zeroing_covers_a_file_across_several_chunks(tmp_path):
    d = _make_cfgdir(tmp_path, "gamcfg-chunks")
    f = d / FILENAMES["oauth2service"]
    f.write_bytes(b"k" * (ephemeral._ZERO_CHUNK * 3 + 17))    # not a whole number of chunks
    dir_fd = fsys.open_dir(d)
    try:
        ephemeral._zero_file(dir_fd, f.name)
    finally:
        fsys.close_dir(dir_fd)
    assert f.read_bytes() == b"\0" * (ephemeral._ZERO_CHUNK * 3 + 17)   # every byte, not one past


def test_sweep_removes_a_dir_holding_a_huge_sparse_file(tmp_path):
    d = _make_cfgdir(tmp_path, "gamcfg-huge", pid=_dead_pid())
    (d / FILENAMES["oauth2"]).write_text("secret", encoding="utf-8")
    with open(d / "planted", "wb") as fh:
        fh.truncate(_PLANTED)
    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=0) == 1
    assert not d.exists()


def test_shred_dir_tolerates_a_dir_that_is_already_gone(tmp_path):
    _shred_dir(tmp_path / "gamcfg-gone")     # listing it raises; the wipe must not


def test_wipe_live_configs_keeps_going_past_a_failed_wipe(vault, domain, tmp_path, monkeypatch):
    first = EphemeralConfig(vault, domain, base_dir=tmp_path).__enter__()
    second = EphemeralConfig(vault, domain, base_dir=tmp_path).__enter__()
    real, seen = _shred_dir, []

    def flaky(path):
        seen.append(path)
        if len(seen) == 1:
            raise RuntimeError("disk error")
        real(path)

    monkeypatch.setattr(ephemeral, "_shred_dir", flaky)
    wipe_live_configs()                      # atexit runs this; it must not raise
    assert {os.path.realpath(p) for p in seen} >= {os.path.realpath(first), os.path.realpath(second)}
    assert sum(p.exists() for p in (first, second)) == 1   # the other dir was still wiped
    assert not (_LIVE & {os.path.realpath(first), os.path.realpath(second)})
    for p in (first, second):                # the failed one is left for a later launch's sweep
        real(p)


def test_wipe_live_configs_reports_a_failed_wipe_on_stderr(vault, domain, tmp_path, monkeypatch, capsys):
    cfgdir = EphemeralConfig(vault, domain, base_dir=tmp_path).__enter__()
    real = _shred_dir

    def failing(path):
        raise OSError(f"{path}/oauth2.txt: fake-oauth2-token")    # a message that could echo data

    monkeypatch.setattr(ephemeral, "_shred_dir", failing)
    wipe_live_configs()
    err = capsys.readouterr().err
    assert os.path.realpath(cfgdir) in err and "OSError" in err  # which dir, and what kind of failure
    assert "fake-oauth2-token" not in err                        # never the exception's message
    real(cfgdir)


def test_a_per_call_wipe_that_leaves_the_dir_reports_it_and_keeps_it_for_atexit(vault, domain, tmp_path,
                                                                                monkeypatch, capsys):
    # The common path: __exit__ wipes after each gam call. _shred_dir swallows a failed removal, and the
    # dir used to leave _LIVE first, so plaintext stayed on disk with no word and no atexit retry.
    real = _shred_dir
    monkeypatch.setattr(ephemeral, "_shred_dir", lambda path: None)     # a removal that silently failed
    with EphemeralConfig(vault, domain, base_dir=tmp_path) as cfgdir:
        key = os.path.realpath(cfgdir)
    assert key in capsys.readouterr().err
    assert key in ephemeral._LIVE                                       # the atexit wipe tries again
    monkeypatch.setattr(ephemeral, "_shred_dir", real)
    wipe_live_configs()
    assert not os.path.lexists(key) and key not in ephemeral._LIVE


def test_a_symlink_in_place_of_a_live_dir_is_not_reported(tmp_path, capsys):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "gamcfg-link"
    link.symlink_to(target)
    ephemeral._LIVE.add(str(link))
    wipe_live_configs()
    assert "could not wipe" not in capsys.readouterr().err and target.exists()


def test_wipe_live_configs_survives_having_no_stderr(vault, domain, tmp_path, monkeypatch):
    cfgdir = EphemeralConfig(vault, domain, base_dir=tmp_path).__enter__()
    real = _shred_dir

    def failing(path):
        raise OSError("disk error")

    monkeypatch.setattr(ephemeral, "_shred_dir", failing)
    monkeypatch.setattr(sys, "stderr", None)          # a windowed app can run without one
    wipe_live_configs()                               # atexit runs this; it must not raise
    assert os.path.realpath(cfgdir) not in _LIVE
    real(cfgdir)


@pytest.mark.skipif(_IS_ROOT, reason="root removes entries from a read-only dir")
@pytest.mark.skipif(fsys.windows(), reason="a 0o500 folder still lets Windows delete its files")
def test_atexit_wipe_reports_a_dir_it_could_not_remove(tmp_path):
    """The shred swallows a failed removal; at exit the operator must still learn plaintext was left."""
    script = textwrap.dedent(
        """
        import os, sys
        from gamgui.core.secrets.ephemeral import EphemeralConfig
        from gamgui.core.secrets.vault import InMemoryBackend, SecretsVault

        vault = SecretsVault(backend=InMemoryBackend())
        vault.set_all("example.com", {"oauth2": "SECRET-OAUTH2-VALUE", "oauth2service": "{}"})
        cfgdir = EphemeralConfig(vault, "example.com", base_dir=sys.argv[1]).__enter__()
        os.chmod(cfgdir, 0o500)       # its files can't be unlinked, so the removal fails
        print(cfgdir, flush=True)
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    left = Path(proc.stdout.strip())
    try:
        assert left.exists()
        assert os.path.realpath(left) in proc.stderr and "still on disk" in proc.stderr
        assert "SECRET" not in proc.stderr
    finally:
        os.chmod(left, 0o700)
        _shred_dir(left)


def test_sweep_continues_past_an_entry_that_vanishes_mid_sweep(tmp_path, monkeypatch):
    racing = _make_cfgdir(tmp_path, "gamcfg-racing", pid=_dead_pid())
    stale = _make_cfgdir(tmp_path, "gamcfg-stale", pid=_dead_pid())
    real = ephemeral._owner_pid

    def owner(child):
        if child.name == racing.name:
            _shred_dir(child)                # another instance's sweep got there first -> stat() fails
        return real(child)

    monkeypatch.setattr(ephemeral, "_owner_pid", owner)
    assert sweep_stale_configs(base_dir=tmp_path) == 1
    assert not stale.exists() and not racing.exists()


# --- symlinks: the sweep and the shred act only on what is really inside the runtime dir ----------

def _victim(factory) -> tuple[Path, Path]:
    """A directory outside the runtime dir holding a file the sweep must never touch."""
    victim = factory.mktemp("victim")
    sentinel = victim / "keep.txt"
    sentinel.write_text("precious", encoding="utf-8")
    return victim, sentinel


def test_shutdown_sweep_never_follows_a_symlinked_gamcfg_entry(tmp_path, tmp_path_factory):
    victim, sentinel = _victim(tmp_path_factory)
    link = tmp_path / "gamcfg-planted"
    link.symlink_to(victim, target_is_directory=True)

    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=0) == 0
    assert sentinel.read_text(encoding="utf-8") == "precious"    # not zeroed through the link
    assert victim.is_dir() and link.is_symlink()                  # the link is ignored, not traversed


def test_shred_dir_does_not_zero_a_symlinked_file_inside_the_dir(tmp_path, tmp_path_factory):
    _, sentinel = _victim(tmp_path_factory)
    d = _make_cfgdir(tmp_path, "gamcfg-mixed")
    (d / FILENAMES["oauth2"]).write_text("secret", encoding="utf-8")
    (d / FILENAMES["oauth2service"]).symlink_to(sentinel)

    _shred_dir(d)
    assert not d.exists()                                         # the dir itself still goes
    assert sentinel.read_text(encoding="utf-8") == "precious"


def test_shred_dir_leaves_a_symlink_given_as_the_dir_alone(tmp_path, tmp_path_factory):
    victim, sentinel = _victim(tmp_path_factory)
    link = tmp_path / "gamcfg-link"
    link.symlink_to(victim, target_is_directory=True)

    _shred_dir(link)
    assert sentinel.read_text(encoding="utf-8") == "precious" and victim.is_dir()


def test_sweep_does_not_follow_a_symlinked_pid_marker(tmp_path):
    # A marker that is a link to a file naming a live PID must not buy the dir a reprieve.
    elsewhere = tmp_path / "not-a-marker"
    elsewhere.write_text(str(os.getpid()), encoding="utf-8")
    d = _make_cfgdir(tmp_path, "gamcfg-linked-marker")
    (d / _PID_FILENAME).symlink_to(elsewhere)
    _backdate(d, 60)                                  # no usable marker -> the age rule decides

    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=0) == 1
    assert not d.exists() and elsewhere.read_text(encoding="utf-8") == str(os.getpid())


@pytest.mark.skipif(fsys.windows(), reason="Windows has no FIFOs")
@pytest.mark.timeout(10)    # a regression blocks in open(); the signal timeout turns that into a fail
def test_sweep_is_not_blocked_by_a_fifo_pid_marker(tmp_path):
    d = _make_cfgdir(tmp_path, "gamcfg-fifo-marker")
    os.mkfifo(d / _PID_FILENAME)
    _backdate(d, 60)
    assert sweep_stale_configs(base_dir=tmp_path, max_age_seconds=0) == 1
    assert not d.exists()


def test_sweep_never_raises_when_the_runtime_dir_cannot_be_listed(tmp_path, monkeypatch):
    # Runs at startup and at shutdown; an unreadable runtime dir must not crash either.
    def unreadable(self, pattern):
        raise PermissionError("denied")

    monkeypatch.setattr(ephemeral.Path, "glob", unreadable)
    assert sweep_stale_configs(base_dir=tmp_path) == 0

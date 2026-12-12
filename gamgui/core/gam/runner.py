"""The only place that spawns the ``gam`` binary.

Everything else goes through :class:`GAMRunner`, which handles binary location, the ephemeral
``GAMCFGDIR`` materialization, environment, timeouts, and error mapping. Output parsing lives in
``parser.py``; callers receive raw stdout and parse it.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from ..secrets.ephemeral import EphemeralConfig
from ..secrets.vault import SecretsVault
from .errors import GAMError, GAMErrorKind

# Env var that overrides binary discovery in a source checkout. The packaged .app ignores it: a
# same-user `launchctl setenv` would otherwise hand the plaintext credentials to any binary it names.
GAM_BINARY_ENV = "GAMGUI_GAM_BINARY"

# The only launch-environment variables `gam` inherits. It holds the plaintext credentials, so nothing
# else may steer it: no DYLD_*/PYTHON*, no parent PyInstaller _PYI_*/_MEIPASS2, no GAM_CSV_*/
# GAMCFGSECTION output switches. The proxy variables stay because GAM (httplib2) takes its proxy only
# from the environment; TLS is still verified against GAM's own cacerts.pem.
ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "USER",
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
})
# Windows also needs these to start a Python program at all (SYSTEMROOT for sockets and crypto, the profile
# folders for GAM's own paths). Windows names are case-insensitive; os.environ gives them upper case.
WINDOWS_ENV = frozenset({"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                         "USERNAME", "PATHEXT"})
WINDOWS = sys.platform == "win32"
# Read only by tests/fixtures/mock_gam.sh (real GAM ignores them), so passed only in a source checkout.
MOCK_ENV = frozenset({"GAM_MOCK_FIXTURES", "GAM_MOCK_REFRESH", "GAM_MOCK_ARGV_LOG", "GAM_MOCK_STATE"})

DEFAULT_TIMEOUT = 120.0
# One `all users …` call: GAM visits every user in turn (~0.5–1 s each, one process), so the default
# killed a sweep of a few hundred users partway. An hour covers several thousand; a caller passes it.
DOMAIN_WIDE_TIMEOUT = 3600.0


def _duration(seconds: float) -> str:
    return f"{seconds / 60:g} min" if seconds >= 60 else f"{seconds:g}s"


def strip_cfgdir_noise(stdout: str, cfgdir: Path) -> str:
    """Drop GAM's config-init banner from stdout.

    Because we hand GAM a brand-new ``GAMCFGDIR`` per call, it prints lines like
    ``Created: <dir>/gamcache`` and ``Config File: <dir>/gam.cfg, Initialized`` on stdout every time.
    Those reference our ephemeral dir and never appear in real data, so any line mentioning the dir
    is safe to remove — otherwise they leak into text parsers (e.g. the vacation message). Split on "\\n" only:
    str.splitlines() also breaks on U+2028, a form feed and more, which GAM leaves raw in a CSV cell.
    """
    needle = str(cfgdir)
    if not needle or needle not in stdout:
        return stdout
    return "\n".join(line for line in stdout.split("\n") if needle not in line)


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Kill ``gam`` and every process it started, then reap it. The kill is sent first and synchronously, so even if a
    second cancellation interrupts the wait, the processes holding the credentials are already dying.

    GAM's parallel loops (`csv`, `batch`, auto-batch) fork workers that each load the credentials. Killing the parent
    alone left them running with their tokens in memory while EphemeralConfig wiped the directory, and since they hold
    gam's pipes, the runner then waited them out: a "timed out" run went on to its end (failure-log 2026-11-28). gam
    runs in a session of its own (``_exec``), so its process group is gam and everything under it."""
    if WINDOWS:
        # Synchronous, like killpg: the kill is out before a cancellation can interrupt. taskkill /T finds the workers
        # through gam, so gam must still be alive for it; one that already died leaves its workers to the wipe (a Job
        # Object would close that, docs/domains/gam-runner.md).
        _kill_tree_windows(proc.pid)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # the group is gone: gam and its workers exited between the check and the signal
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass  # it exited between the check and the signal
    await proc.wait()


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


@dataclass
class RunResult:
    stdout: str
    stderr: str
    returncode: int


def _kill_tree_windows(pid: int) -> None:
    """Windows has no process groups to signal: taskkill /T ends gam and every worker it started. Named by its full
    path in System32, never looked up on PATH."""
    taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        subprocess.run([str(taskkill), "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass  # proc.kill() below still ends gam itself


def _session() -> dict:
    """gam and every worker it starts are one unit that _stop can end whole. POSIX: a session of its own, so one
    process group. Windows: a process group of its own (taskkill /T follows the tree) and no console window."""
    if WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


def locate_gam_binary() -> Path:
    """Resolve the bundled ``gam`` executable.

    Order: env override (source checkout only) → PyInstaller bundle (``sys._MEIPASS``) → repo source
    tree.
    """
    override = os.environ.get(GAM_BINARY_ENV)
    if override and not _frozen():
        return Path(override)

    name = "gam.exe" if WINDOWS else "gam"   # GAM for Windows is a folder: gam.exe and the libraries beside it
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:  # frozen app
        return Path(meipass) / "resources" / "gam7" / name

    # Source tree: gamgui/core/gam/runner.py -> gamgui/resources/gam7/gam
    return Path(__file__).resolve().parents[2] / "resources" / "gam7" / name


class GAMRunner:
    def __init__(
        self,
        vault: SecretsVault,
        gam_binary: Optional[Path] = None,
        base_dir: Optional[Path] = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.vault = vault
        self.gam_binary = Path(gam_binary) if gam_binary else locate_gam_binary()
        self.base_dir = base_dir
        self.timeout = timeout
        # Serializes mutating calls so two writes can't race the same ephemeral GAMCFGDIR.
        self._write_lock = asyncio.Lock()

    def binary_exists(self) -> bool:
        return self.gam_binary.exists()

    def _require_binary(self) -> None:
        if not self.binary_exists():
            raise RuntimeError(
                f"GAM binary not found at {self.gam_binary}. Run scripts/fetch_gam.sh to vendor it."
            )
        # Windows runs a .bat or .cmd through cmd.exe, which re-parses the arguments, so an operator's value could
        # become a second command (invariant 1). Only a real program is run there.
        if WINDOWS and self.gam_binary.suffix.lower() != ".exe":
            raise RuntimeError(f"GAM must be an .exe on Windows, not {self.gam_binary.name}.")

    def _build_env(self, cfgdir: Path) -> dict:
        passthrough = ENV_ALLOWLIST if _frozen() else ENV_ALLOWLIST | MOCK_ENV
        if WINDOWS:
            passthrough = passthrough | WINDOWS_ENV
        env = {k: v for k, v in os.environ.items() if k in passthrough}
        env["GAMCFGDIR"] = str(cfgdir)
        # Keep GAM quiet/non-interactive where possible.
        env["GAM_NO_UPDATE_CHECK"] = "1"
        return env

    async def _exec(self, argv: Sequence[str], cfgdir: Path, timeout: float, stdin: Optional[str] = None) -> RunResult:
        """``stdin``, when given, is written to GAM's standard input (UTF-8) and closed: what a `-` file argument reads
        (roadmap 5.4's `csv -` and `file -`), so the data never lands in a file."""
        self._require_binary()
        proc = await asyncio.create_subprocess_exec(
            str(self.gam_binary),
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._build_env(cfgdir),
            **_session(),   # gam and every worker it starts are one unit, which _stop kills whole
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(None if stdin is None else stdin.encode("utf-8")),
                                              timeout=timeout)
        except asyncio.TimeoutError:
            await _stop(proc)
            # Killed mid-run: say so, since a multi-entity command may have done part of its work.
            raise GAMError(GAMErrorKind.TIMEOUT, exit_code=None, argv=list(argv),
                           stderr=f"timed out after {_duration(timeout)} and was stopped; "
                                  "it may have done part of its work") from None
        except BaseException:
            # Cancelled — the app quitting cancels in-flight jobs (server._lifespan). CancelledError
            # is a BaseException, so without this gam kept running on the credentials it had loaded
            # while the caller's `with EphemeralConfig` wiped the dir under it. Stop it, then let the
            # cancellation propagate: the connector audits the interrupted write.
            await _stop(proc)
            raise
        return RunResult(
            stdout=(out or b"").decode("utf-8", "replace"),
            stderr=(err or b"").decode("utf-8", "replace"),
            returncode=proc.returncode if proc.returncode is not None else -1,
        )

    async def run_authenticated(
        self,
        domain: str,
        argv: Sequence[str],
        timeout: Optional[float] = None,
        serialize: bool = False,
        stdin: Optional[str] = None,
    ) -> str:
        """Run a gam command as ``domain`` (credentials materialized from the vault).

        Returns stdout on success; raises :class:`GAMError` on failure, carrying GAM's stdout too (a
        failed `check serviceaccount` prints its answer there). Set ``serialize=True`` for mutating
        commands.
        """
        argv = list(argv)
        timeout = timeout or self.timeout

        async def _do() -> str:
            with EphemeralConfig(self.vault, domain, base_dir=self.base_dir) as cfgdir:
                res = await self._exec(argv, cfgdir, timeout, stdin)
            stdout = strip_cfgdir_noise(res.stdout, cfgdir)
            if res.returncode != 0:
                raise GAMError.from_run(res.returncode, res.stderr, argv, stdout=stdout)
            return stdout

        if serialize:
            async with self._write_lock:
                return await _do()
        return await _do()

    async def run_any_exit(self, domain: str, argv: Sequence[str], timeout: Optional[float] = None,
                           stdin: Optional[str] = None) -> RunResult:
        """A reviewed read whose exit code isn't its answer: an ``all users`` run's is the last user's, so never 0 across a real
        domain, and its result is on stderr. Credentials as ``run_authenticated``. Never for a write: those go through _run_write."""
        argv = list(argv)
        with EphemeralConfig(self.vault, domain, base_dir=self.base_dir) as cfgdir:
            res = await self._exec(argv, cfgdir, timeout or self.timeout, stdin)
        return RunResult(stdout=strip_cfgdir_noise(res.stdout, cfgdir), stderr=res.stderr, returncode=res.returncode)

    async def version(self) -> str:
        """Return GAM's reported version (no credentials needed)."""
        from ..secrets.ephemeral import app_runtime_dir
        from .commands import GAMCommands

        cfgdir = self.base_dir or app_runtime_dir()
        res = await self._exec(GAMCommands.version(), Path(cfgdir), self.timeout)
        return strip_cfgdir_noise(res.stdout, Path(cfgdir)).strip()

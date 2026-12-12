#!/usr/bin/env python3
"""Smoke-check the built Windows folder (dist/GamGUI). build_windows.py runs it with the build venv's Python.

Checks the executable, the modules frozen into it (the Windows window and secrets code included), the data files where
the frozen app looks for them, that the bundled gam.exe starts (`gam version` in a throwaway profile), and that
GamGUI.exe starts and is still running after a few seconds. There is no code signature to check: the zip is unsigned.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_app import NOT_FROZEN, ROOT, frozen_modules, pinned_gam_version, source_modules  # noqa: E402

DYNAMIC = (
    "uvicorn.loops.auto", "uvicorn.protocols.http.auto", "uvicorn.lifespan.on", "python_multipart",
    "webview.platforms.edgechromium", "webview.platforms.winforms", "clr", "fastapi", "starlette", "jinja2",
)


def check(folder: Path) -> list:
    problems = []
    pin = pinned_gam_version()
    exe = folder / "GamGUI.exe"
    if not exe.is_file():
        return [f"no {exe}"]
    scripts, modules = frozen_modules(exe)
    if "main" not in scripts:
        problems.append(f"entry script 'main' not in the archive (scripts: {sorted(scripts)})")
    missing = sorted(((source_modules() - NOT_FROZEN) | set(DYNAMIC)) - modules)
    if missing:
        problems.append("modules missing from the frozen archive: " + ", ".join(missing))

    meipass = folder / "_internal"        # sys._MEIPASS of a PyInstaller 6 one-folder build
    for rel in ("gamgui/web/templates", "gamgui/web/static"):
        for src in sorted((ROOT / rel).rglob("*")):
            if src.is_file() and not (meipass / src.relative_to(ROOT)).is_file():
                problems.append(f"data file missing from the bundle: {src.relative_to(ROOT)}")
    gam7 = meipass / "resources" / "gam7"
    catalog = gam7 / "command_catalog.json"
    if not catalog.is_file() or json.loads(catalog.read_text(encoding="utf-8")).get("version") != pin:
        problems.append(f"resources/gam7/command_catalog.json missing or not stamped {pin}")

    gam = gam7 / "gam.exe"
    if not gam.is_file():
        return problems + [f"no gam.exe at {gam}"]
    home = Path(tempfile.mkdtemp(prefix="gamgui-check-"))
    try:
        cfg = home / "gamcfg"
        cfg.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")}
        env.update({"USERPROFILE": str(home), "HOME": str(home), "GAMCFGDIR": str(cfg)})
        run = subprocess.run([str(gam), "version"], env=env, cwd=home, capture_output=True, text=True, timeout=120)
        if run.returncode or f"GAM {pin}" not in run.stdout:
            problems.append(f"bundled `gam version` (exit {run.returncode}) did not report GAM {pin}:\n"
                            + (run.stdout + run.stderr).strip()[-2000:])
        app = subprocess.Popen([str(exe)], env={**env, "LOCALAPPDATA": str(home)}, cwd=home,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(15)
        if app.poll() is not None:
            out = app.stdout.read().decode("utf-8", "replace") if app.stdout else ""
            problems.append(f"GamGUI.exe exited at startup (code {app.returncode}):\n{out[-2000:]}")
        else:
            app.kill()
            app.wait()
    finally:
        shutil.rmtree(home, ignore_errors=True)
    return problems


def main(argv: list) -> int:
    if len(argv) != 2:
        print("usage: check_windows.py <dist/GamGUI>", file=sys.stderr)
        return 2
    problems = check(Path(argv[1]).resolve())
    for p in problems:
        print("FAIL:", p, file=sys.stderr)
    if not problems:
        print(f"ok: {argv[1]}: executable, frozen modules, data files, bundled gam.exe, starts")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

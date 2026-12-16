#!/usr/bin/env python3
"""Build the experimental, unsigned Windows zip: dist/GamGUI-<version>-windows-x86_64.zip and its .sha256.

Run on Windows (CI's windows-build job does): python scripts/build_windows.py
It vendors the pinned GAM for Windows, installs the hash-locked app dependencies into a fresh venv, freezes the app with
PyInstaller (gamgui.spec), checks the result (scripts/check_windows.py) and zips the GamGUI folder. The committed app.css
is used as is; the Tailwind build is the macOS script's.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / "build" / "venv-windows"


def run(*cmd: str) -> None:
    print("==>", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)


def main() -> int:
    if sys.platform != "win32":
        raise SystemExit("build_windows.py builds on Windows; on macOS use scripts/build_app.sh")
    version = re.search(r'^__version__ = "([^"]+)"', (ROOT / "gamgui" / "__init__.py").read_text(encoding="utf-8"), re.M)[1]
    run(sys.executable, "scripts/fetch_gam_windows.py")
    shutil.rmtree(VENV, ignore_errors=True)
    run(sys.executable, "-m", "venv", str(VENV))
    py = str(VENV / "Scripts" / "python.exe")
    run(py, "-m", "pip", "install", "-q", "--require-hashes", "-r", "requirements/pip.txt")
    run(py, "-m", "pip", "install", "-q", "--require-hashes", "--build-constraint", "requirements/app.txt",
        "-r", "requirements/app.txt")
    run(py, "-m", "PyInstaller", "--noconfirm", "--clean", "gamgui.spec")
    run(py, "scripts/check_windows.py", "dist/GamGUI")

    zip_path = ROOT / "dist" / f"GamGUI-{version}-windows-x86_64.zip"
    zip_path.unlink(missing_ok=True)
    folder = ROOT / "dist" / "GamGUI"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                z.write(f, Path("GamGUI") / f.relative_to(folder))
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    # LF, as the Mac zip's: shasum -c reads a CRLF line's file name with the \r on it and finds no such file.
    Path(f"{zip_path}.sha256").write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8", newline="\n")
    print(f"==> {zip_path.name}\n{digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

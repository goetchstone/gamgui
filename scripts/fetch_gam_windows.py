#!/usr/bin/env python3
"""Vendor GAM for Windows (experimental): the pinned gam-<version>-windows-x86_64.zip into gamgui/resources/gam7.

The Windows build's counterpart of fetch_gam.sh, in Python so it runs on a Windows runner. The version is fetch_gam.sh's
TAG and the pin is scripts/gam_checksums.txt: an asset with no pin, or one whose SHA-256 differs, is refused (CLAUDE.md
invariant 7). The zip holds a gam7/ folder: gam.exe and the libraries it loads from beside it.

Usage: python scripts/fetch_gam_windows.py
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "gamgui" / "resources" / "gam7"
KEEP = ("command_catalog.json", "LICENSE")       # tracked files the vendored folder doesn't bring


def tag() -> str:
    m = re.search(r'^TAG="(v[0-9.]+)"', (ROOT / "scripts" / "fetch_gam.sh").read_text(encoding="utf-8"), re.MULTILINE)
    if not m:
        raise SystemExit("no TAG in scripts/fetch_gam.sh")
    return m.group(1)


def pinned(asset: str) -> str:
    for line in (ROOT / "scripts" / "gam_checksums.txt").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2 and not line.startswith("#") and parts[1] == asset:
            return parts[0]
    raise SystemExit(f"{asset} has no pin in scripts/gam_checksums.txt: refusing to install it.")


def safe_members(z: zipfile.ZipFile) -> None:
    for name in z.namelist():
        parts = Path(name).parts
        if not parts or parts[0] != "gam7" or ".." in parts or Path(name).is_absolute() or ":" in name:
            raise SystemExit(f"unexpected path in the GAM zip: {name!r}")


def main() -> int:
    version = tag()
    asset = f"gam-{version[1:]}-windows-x86_64.zip"
    want = pinned(asset)
    url = f"https://github.com/GAM-team/GAM/releases/download/{version}/{asset}"
    with tempfile.TemporaryDirectory() as td:
        blob = Path(td) / asset
        print(f"==> downloading {asset}")
        urllib.request.urlretrieve(url, blob)  # noqa: S310 — a fixed GitHub release URL
        got = hashlib.sha256(blob.read_bytes()).hexdigest()
        if got != want:
            raise SystemExit(f"{asset}: SHA-256 {got} doesn't match the pin {want}: refusing to install it.")
        print("==> checksum matches the pin")
        with zipfile.ZipFile(blob) as z:
            safe_members(z)
            z.extractall(td)
        gam_dir = Path(td) / "gam7"
        if not (gam_dir / "gam.exe").is_file():
            raise SystemExit("the GAM zip has no gam7/gam.exe")
        kept = {name: (DEST / name).read_bytes() for name in KEEP if (DEST / name).is_file()}
        shutil.rmtree(DEST, ignore_errors=True)
        shutil.copytree(gam_dir, DEST)
        for name, data in kept.items():
            (DEST / name).write_bytes(data)
        (DEST / "VERSION").write_text(version + "\n", encoding="utf-8")
        (DEST / "SHA256").write_text(f"{got}  {asset}\n", encoding="utf-8")
    print(f"==> vendored GAM {version} for Windows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

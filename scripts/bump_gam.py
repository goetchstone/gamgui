#!/usr/bin/env python3
"""Bump the vendored GAM to a target version — the whole "Updating GAM" runbook as one command.

The mechanical steps a maintainer used to do by hand, in order:

  1. download the release asset and **verify GitHub's build attestation** for it
     (`gh attestation verify`, signed by GAM-team/GAM's release workflow on its main branch) — this
     is the trust anchor that lets the pin be written automatically without becoming
     trust-on-first-use: we are not trusting "whatever we downloaded", we are trusting a
     Sigstore-signed provenance statement that GAM-team's release build produced it;
  2. write that asset's SHA-256 into `scripts/gam_checksums.txt`;
  3. re-vendor through `scripts/fetch_gam.sh`, which now verifies the download against that pin;
  4. bump `EXPECTED_GAM_VERSION` and `TAG`;
  5. point the test mock's `gam version` at the new number (the mock must match the real GAM);
  6. regenerate the browse catalog;
  7. refresh the command counts stated in `CLAUDE.md`, `README.md` and `ROADMAP.md` (a test guards
     them).

What is deliberately NOT here — because it needs judgment or a real tenant, not mechanism:
  - reading `GamUpdate.txt` for breaking changes (the contract test catches a renamed/removed command
    we use, and turns it into a red suite rather than a silent break);
  - `scripts/acceptance.py` against a live tenant (the only true output-shape check).

So: run this, run `pytest`, then a human reviews and does the live pass before shipping. In CI this
runs on a schedule and opens a PR; locally a maintainer runs `python scripts/bump_gam.py vX.Y.Z`.

Usage:  python scripts/bump_gam.py vX.Y.Z  [--allow-unattested]
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "GAM-team/GAM"
# The one workflow, ref and runner kind that sign GAM's release assets (checked on 7.47.00, 7.48.00,
# 7.48.11 and 7.48.12). `--repo` alone accepts an attestation from *any* workflow in the repo — a test
# or PR workflow, or one run from a branch — so pin all three; if GAM-team moves its build, the bump
# fails closed and a human looks.
SIGNER_WORKFLOW = f"{REPO}/.github/workflows/build.yml"
SOURCE_REF = "refs/heads/main"
# The newest macOS major whose GAM build we take. A build's libpython won't load on an older macOS
# than its asset name says, so this follows CI's macos-latest (26.7 when GAM first shipped a macos27
# build): raise it, here and in fetch_gam.sh, once that image runs the next major.
MACOS_MAX = 26
CHECKSUMS = ROOT / "scripts" / "gam_checksums.txt"
FETCH = ROOT / "scripts" / "fetch_gam.sh"
COMMANDS_PY = ROOT / "gamgui" / "core" / "gam" / "commands.py"
MOCK = ROOT / "tests" / "fixtures" / "mock_gam.sh"
CLAUDE_MD = ROOT / "CLAUDE.md"
README = ROOT / "README.md"
ROADMAP = ROOT / "ROADMAP.md"


# --- pure text transforms (unit-tested; no network) ----------------------------------------------

def select_asset(release: dict, arch: str) -> "tuple[str, str]":
    """`(asset_name, download_url)` for the macOS asset, mirroring fetch_gam.sh: the highest
    ``macosNN.N`` build whose major is at most ``MACOS_MAX``.

    A release ships several ``macosNN.N`` builds; both this and fetch_gam.sh pick the same one, so the
    pin is deterministic per release rather than per whichever runner or Mac did the bump.
    """
    cands = []
    for a in release.get("assets", []):
        name = a["name"]
        m = re.search(r"macos(\d+)(?:\.(\d+))?", name)
        if m and arch in name and name.endswith(".tar.xz") and int(m[1]) <= MACOS_MAX:
            cands.append(((int(m[1]), int(m[2] or 0)), name, a["browser_download_url"]))
    if not cands:
        raise SystemExit(f"no macOS {MACOS_MAX} or older/{arch} .tar.xz asset in the release")
    cands.sort()
    _, name, url = cands[-1]
    return name, url


def attest_argv(blob: "Path | str") -> list:
    """The `gh attestation verify` call that gates the pin."""
    return ["gh", "attestation", "verify", str(blob), "--repo", REPO,
            "--signer-workflow", SIGNER_WORKFLOW, "--source-ref", SOURCE_REF, "--deny-self-hosted-runners"]


def bump_version_strings(version: str) -> None:
    """Set EXPECTED_GAM_VERSION (bare) in commands.py and TAG (``v``-prefixed) in fetch_gam.sh."""
    v = version.lstrip("v")
    _sub(COMMANDS_PY, r'EXPECTED_GAM_VERSION = "[0-9.]+"', f'EXPECTED_GAM_VERSION = "{v}"')
    _sub(FETCH, r'^TAG="v[0-9.]+"', f'TAG="v{v}"', flags=re.MULTILINE)


def bump_mock_version(version: str) -> None:
    """The mock's `gam version` must report the vendored version, or the drift guards fail — by design."""
    v = version.lstrip("v")
    _sub(MOCK, r'echo "GAM [0-9.]+ - mock"', f'echo "GAM {v} - mock"')


def _wrapped(pattern: str) -> str:
    """A doc sentence gets re-wrapped: let each space in ``pattern`` match any run of whitespace."""
    return pattern.replace(" ", r"\s+")


# The count sentences in README/ROADMAP; each group is one number, rewritten in place.
# tests/test_bump_gam.py asserts every pattern still matches its file.
README_COUNTS = _wrapped(r"catalog \(([\d,]+) commands, ([\d,]+) of them runnable: ([\d,]+) hand-curated,"
                         r" the only ones that can change anything, plus ([\d,]+) read-only")
ROADMAP_COUNTS = _wrapped(r"Of ([\d,]+) catalog entries, ([\d,]+) can run today: ([\d,]+) hand-curated commands"
                          r" \(the only ones that can \*change\* anything\) plus ([\d,]+) grammar-derived commands"
                          r" auto-promoted because they are confidently read-only\. The other ([\d,]+) —")
ROADMAP_READS = _wrapped(r"\*Reads are already open\*: ([\d,]+) grammar-derived")


def refresh_doc_counts(total: int, buildable: int, curated: int, promoted: int, version: str) -> None:
    """Rewrite the catalog counts (and CLAUDE.md's pinned version) the docs state, so the guard test
    (tests/test_polish.py) stays green."""
    v = version.lstrip("v")
    _sub(CLAUDE_MD,
         r"Of \d+ catalog entries, \d+ run:\n   \d+ hand-curated \(the only ones that can change an existing object\) plus \d+ grammar-derived commands",
         (f"Of {total} catalog entries, {buildable} run:\n"
          f"   {curated} hand-curated (the only ones that can change an existing object) plus {promoted} "
          "grammar-derived commands"))
    _sub(CLAUDE_MD, r"\(currently [0-9.]+\)", f"(currently {v})")
    _sub_numbers(README, README_COUNTS, (total, buildable, curated, promoted))
    _sub_numbers(ROADMAP, ROADMAP_COUNTS, (total, buildable, curated, promoted, total - buildable))
    _sub_numbers(ROADMAP, ROADMAP_READS, (promoted,))


def catalog_counts() -> "tuple[int, int, int, int]":
    """`(total, buildable, curated, promoted)` from the live in-memory catalog."""
    sys.path.insert(0, str(ROOT))
    from gamgui.core.catalog.catalog import load_catalog

    cmds = list(load_catalog().commands)
    buildable = [c for c in cmds if getattr(c, "buildable", False)]
    curated = [c for c in buildable if not str(getattr(c, "id", "")).startswith("raw.")]
    return len(cmds), len(buildable), len(curated), len(buildable) - len(curated)


def _sub_numbers(path: Path, pattern: str, values) -> None:
    """Replace each capture group of ``pattern``'s match with the next of ``values`` (as ``1,075``)."""
    def repl(m: "re.Match") -> str:
        out, cur = [], m.start()
        for i, value in enumerate(values, 1):
            out += [m.string[cur:m.start(i)], f"{value:,}"]
            cur = m.end(i)
        return "".join(out) + m.string[cur:m.end()]

    text = path.read_text()
    new, n = re.subn(pattern, repl, text)
    if n == 0:
        raise SystemExit(f"{path.name}: pattern not found, refusing to guess: {pattern!r}")
    path.write_text(new)


def _sub(path: Path, pattern: str, repl: str, flags: int = 0) -> None:
    text = path.read_text()
    new, n = re.subn(pattern, repl, text, flags=flags)
    if n == 0:
        raise SystemExit(f"{path.name}: pattern not found, refusing to guess: {pattern!r}")
    path.write_text(new)


# --- orchestration (network + subprocess; not unit-tested) ---------------------------------------

def _arch() -> str:
    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x86_64"


def main() -> int:
    ap = argparse.ArgumentParser(description="Bump the vendored GAM to a target version.")
    ap.add_argument("version", help="e.g. v7.47.02")
    ap.add_argument("--allow-unattested", action="store_true",
                    help="skip the GitHub build-attestation check (NOT for a real build — see the pin invariant)")
    args = ap.parse_args()
    version = args.version if args.version.startswith("v") else f"v{args.version}"

    rel = json.loads(_run(["gh", "api", f"repos/{REPO}/releases/tags/{version}"]))
    # The macOS asset this Mac vendors, and the Windows zip the experimental Windows build vendors.
    wanted = [select_asset(rel, _arch()), select_windows_asset(rel)]
    pins = {}
    for asset, url in wanted:
        print(f"==> {asset}")
        pins[asset] = _attested_sha(asset, url, args.allow_unattested)

    _write_pins(pins)
    for asset, sha in pins.items():
        print(f"==> pinned {sha}  {asset}")

    # Re-vendor through the normal path, which re-verifies the download against the pin just written.
    _run(["bash", str(FETCH), "--tag", version], cwd=ROOT, stream=True)

    bump_version_strings(version)
    bump_mock_version(version)
    _run([sys.executable, str(ROOT / "scripts" / "build_command_catalog.py")], cwd=ROOT, stream=True)
    refresh_doc_counts(*catalog_counts(), version=version)

    print(f"\n==> bumped to {version}. Now run:  .venv/bin/python -m pytest -q")
    print("    then skim gamgui/resources/gam7/GamUpdate.txt and run scripts/acceptance.py on a tenant.")
    return 0


def _attested_sha(asset: str, url: str, unattested: bool) -> str:
    with tempfile.TemporaryDirectory() as td:
        blob = Path(td) / asset
        print("==> downloading…")
        urllib.request.urlretrieve(url, blob)  # noqa: S310 — GitHub release URL from the API above
        if unattested:
            print("!! WARNING: skipping attestation — the pin will be trust-on-first-use.")
        else:
            print("==> verifying GitHub build attestation…")
            # Fail closed: no verified provenance -> no pin, no PR. This is what makes writing the pin
            # automatically safe. `gh attestation verify` exits non-zero if the bundle is missing or
            # was not signed by GAM-team's release workflow on main, on a GitHub-hosted runner.
            _run(attest_argv(blob))
            print("    attestation OK.")
        return _sha256(blob)


def select_windows_asset(release: dict) -> "tuple[str, str]":
    """`(asset_name, download_url)` for the Windows x86_64 zip (a gam7/ folder: gam.exe and its libraries)."""
    for a in release.get("assets", []):
        name = a["name"]
        if name.startswith("gam-") and name.endswith("-windows-x86_64.zip"):
            return name, a["browser_download_url"]
    raise SystemExit("no Windows x86_64 .zip asset in the release")


def _write_pins(pins: "dict[str, str]") -> None:
    """Replace every GAM pin with ``pins`` (asset -> sha256); other lines stay."""
    lines = [ln for ln in CHECKSUMS.read_text().splitlines()
             if ln.startswith("#") or (ln.strip() and not ln.split()[1].startswith("gam-"))]
    lines += [f"{sha}  {asset}" for asset, sha in pins.items()]
    CHECKSUMS.write_text("\n".join(lines) + "\n")


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(cmd: list, cwd: "Path | None" = None, stream: bool = False) -> str:
    if stream:
        subprocess.run(cmd, cwd=cwd, check=True)
        return ""
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


if __name__ == "__main__":
    raise SystemExit(main())

"""The GAM-bump automation is only safe if its edits actually land. These guard the pure logic and,
crucially, that every pattern `scripts/bump_gam.py` rewrites still matches the file it targets — so a
future rename turns a real bump red here instead of silently no-op'ing in CI."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("bump_gam", ROOT / "scripts" / "bump_gam.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bump = _load()


def test_select_asset_picks_the_highest_macos_build():
    release = {"assets": [
        {"name": "gam-7.47.02-macos14.8-arm64.tar.xz", "browser_download_url": "u14"},
        {"name": "gam-7.47.02-macos26.5-arm64.tar.xz", "browser_download_url": "u26"},
        {"name": "gam-7.47.02-macos15.7-arm64.tar.xz", "browser_download_url": "u15"},
        {"name": "gam-7.47.02-linux-x86_64.tar.xz", "browser_download_url": "ulinux"},
    ]}
    name, url = bump.select_asset(release, "arm64")
    assert name == "gam-7.47.02-macos26.5-arm64.tar.xz" and url == "u26"


def test_select_asset_skips_a_build_for_a_newer_macos_than_the_cap():
    # 7.51.00's arm64 builds: macos27.0 won't start on CI's macOS 26 runners, so 26.7 is the pick.
    release = {"assets": [
        {"name": f"gam-7.51.00-macos{v}-arm64.tar.xz", "browser_download_url": v}
        for v in ("15.8", "26.7", "27.0")
    ]}
    assert bump.MACOS_MAX == 26
    assert bump.select_asset(release, "arm64") == ("gam-7.51.00-macos26.7-arm64.tar.xz", "26.7")
    with pytest.raises(SystemExit, match="macOS 26 or older"):
        bump.select_asset({"assets": release["assets"][2:]}, "arm64")


def test_fetch_gam_caps_at_the_same_macos():
    m = re.search(r"^GAM_MACOS_MAX=(\d+)$", (ROOT / "scripts" / "fetch_gam.sh").read_text(), re.M)
    assert m and int(m[1]) == bump.MACOS_MAX


def test_select_asset_is_arch_specific():
    release = {"assets": [
        {"name": "gam-7.47.02-macos26.5-arm64.tar.xz", "browser_download_url": "arm"},
        {"name": "gam-7.47.02-macos26.5-x86_64.tar.xz", "browser_download_url": "intel"},
    ]}
    assert bump.select_asset(release, "x86_64")[1] == "intel"


def test_attestation_trusts_only_gam_teams_release_workflow():
    # `--repo` alone accepts an attestation signed by any workflow in GAM-team/GAM, from any ref.
    argv = bump.attest_argv("/tmp/gam.tar.xz")
    assert argv[:4] == ["gh", "attestation", "verify", "/tmp/gam.tar.xz"]
    assert argv[-1] == "--deny-self-hosted-runners"
    opts = dict(zip(argv[4:-1:2], argv[5:-1:2], strict=True))
    assert opts == {"--repo": "GAM-team/GAM",
                    "--signer-workflow": "GAM-team/GAM/.github/workflows/build.yml",
                    "--source-ref": "refs/heads/main"}
    src = (ROOT / "scripts" / "bump_gam.py").read_text()
    assert src.count('"attestation", "verify"') == 1 and "_run(attest_argv(blob))" in src


def test_select_asset_raises_when_nothing_matches():
    with pytest.raises(SystemExit):
        bump.select_asset({"assets": [{"name": "gam-linux.tar.xz", "browser_download_url": "u"}]}, "arm64")


# Each tuple is (file, the exact regex bump_gam.py rewrites there). If GAM's version format or one of
# these files changes shape, the bump would SystemExit("pattern not found") in CI — so assert here.
_PATTERNS = [
    ("gamgui/core/gam/commands.py", r'EXPECTED_GAM_VERSION = "[0-9.]+"'),
    ("scripts/fetch_gam.sh", r'^TAG="v[0-9.]+"'),
    ("tests/fixtures/mock_gam.sh", r'echo "GAM [0-9.]+ - mock"'),
    ("CLAUDE.md", r"Of \d+ catalog entries, \d+ run:\n   \d+ hand-curated \(the only ones that can change an existing object\) plus \d+ grammar-derived commands"),
    ("CLAUDE.md", r"\(currently [0-9.]+\)"),
    ("README.md", bump.README_COUNTS),
    ("ROADMAP.md", bump.ROADMAP_COUNTS),
    ("ROADMAP.md", bump.ROADMAP_READS),
]


@pytest.mark.parametrize("relpath,pattern", _PATTERNS)
def test_bump_patterns_still_match_their_files(relpath, pattern):
    text = (ROOT / relpath).read_text()
    assert re.search(pattern, text, re.MULTILINE), f"{relpath}: bump_gam.py can no longer find {pattern!r}"


def test_refresh_doc_counts_rewrites_every_stated_count(tmp_path, monkeypatch):
    for name in ("CLAUDE_MD", "README", "ROADMAP"):
        src = getattr(bump, name)
        (tmp_path / src.name).write_text(src.read_text())
        monkeypatch.setattr(bump, name, tmp_path / src.name)
    bump.refresh_doc_counts(2000, 1100, 26, 1074, "v9.1.1")   # its own comma'd output must re-match
    bump.refresh_doc_counts(2000, 777, 26, 751, "v9.1.2")
    readme, roadmap = (tmp_path / "README.md").read_text(), (tmp_path / "ROADMAP.md").read_text()
    assert "(2,000 commands, 777 of them" in readme and "plus 751 read-only" in readme
    assert "Of 2,000 catalog entries, 777 can" in roadmap and "The other 1,223 —" in roadmap
    assert "open*: 751 grammar-derived" in roadmap
    assert "(currently 9.1.2)" in (tmp_path / "CLAUDE.md").read_text()


def test_write_pins_replaces_every_gam_line_and_keeps_the_header(tmp_path, monkeypatch):
    ck = tmp_path / "gam_checksums.txt"
    ck.write_text("# header comment\n"
                  "0000000000000000000000000000000000000000000000000000000000000000  gam-7.46.11-macosX-arm64.tar.xz\n"
                  "1111111111111111111111111111111111111111111111111111111111111111  gam-7.46.11-windows-x86_64.zip\n")
    monkeypatch.setattr(bump, "CHECKSUMS", ck)
    bump._write_pins({"gam-7.47.02-macos26.5-arm64.tar.xz": "a" * 64, "gam-7.47.02-windows-x86_64.zip": "b" * 64})
    lines = ck.read_text().splitlines()
    assert lines[0] == "# header comment"                       # header survives
    assert lines[-2:] == [f"{'a' * 64}  gam-7.47.02-macos26.5-arm64.tar.xz", f"{'b' * 64}  gam-7.47.02-windows-x86_64.zip"]
    assert not any("7.46.11" in ln for ln in lines)             # old pins gone, not appended-to
    assert sum(1 for ln in lines if ln and not ln.startswith("#")) == 2  # one macOS pin, one Windows pin


def test_the_windows_asset_is_the_x86_64_zip():
    rel = {"assets": [{"name": n, "browser_download_url": f"u/{n}"} for n in
                      ("gam-7.56.00-windows-arm64.zip", "gam-7.56.00-windows-x86_64.exe", "gam-7.56.00-windows-x86_64.zip")]}
    assert bump.select_windows_asset(rel) == ("gam-7.56.00-windows-x86_64.zip", "u/gam-7.56.00-windows-x86_64.zip")

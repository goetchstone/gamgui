"""The .app is signed with the hardened runtime, and its entitlements can't reopen env-var injection.

Static checks (no build, no signing). The hardened runtime is what makes dyld ignore a same-user
``launchctl setenv DYLD_INSERT_LIBRARIES=…`` aimed at the app the Keychain trusts, or at the ``gam``
that holds the plaintext credentials.
"""

from __future__ import annotations

import importlib.util
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
VENDORED_GAM = ROOT / "gamgui" / "resources" / "gam7" / "gam"

DLV = "com.apple.security.cs.disable-library-validation"
# Any of these would hand back what the hardened runtime takes away.
REOPENERS = {
    "com.apple.security.cs.allow-dyld-environment-variables",  # DYLD_INSERT_LIBRARIES works again
    "com.apple.security.get-task-allow",                       # any same-user process may attach
    "com.apple.security.cs.debugger",
    "com.apple.security.cs.disable-executable-page-protection",
}


def _entitlements(name: str) -> dict:
    return plistlib.loads((SCRIPTS / name).read_bytes())


def test_every_codesign_uses_the_hardened_runtime():
    sign = (SCRIPTS / "sign_app.sh").read_text()
    assert re.search(r'^sign\(\) \{ codesign --force --options runtime "\$TS" --sign ', sign, re.M)
    raw = [ln for ln in sign.splitlines() if re.match(r"\s*codesign\b", ln) and "--verify" not in ln]
    assert raw == []  # every signing call goes through sign()
    # The deep sign re-signs gam with the app's options, so gam must be signed after it, then resealed.
    order = [m.group(1) for m in re.finditer(r"^sign (.*)$", sign, re.M)]
    assert order == [
        '--deep --entitlements "$HERE/app.entitlements" "$APP"',
        '--entitlements "$HERE/gam.entitlements" "$GAM_BIN"',
        '--entitlements "$HERE/app.entitlements" "$APP"',
    ]
    build = (SCRIPTS / "build_app.sh").read_text()
    assert "./scripts/sign_app.sh" in build
    assert not re.search(r"^\s*codesign .*--sign", build, re.M)  # no signing path that skips it


def test_app_entitlements_are_library_validation_only():
    # A self-signed/ad-hoc signature has no Team ID, so without this every bundled dylib is refused.
    # Nothing else was needed (sign_app.sh records what was checked) — widen only with a reason.
    assert _entitlements("app.entitlements") == {DLV: True}


def _check_app():
    spec = importlib.util.spec_from_file_location("check_app", SCRIPTS / "check_app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_app_smoke_check_tracks_the_source():
    # scripts/check_app.py (CI's app job) expects every source module frozen bar NOT_FROZEN, and gam to
    # report the pin: neither list nor the pin regex may go stale silently.
    check = _check_app()
    from gamgui.core.gam.commands import EXPECTED_GAM_VERSION

    assert check.pinned_gam_version() == EXPECTED_GAM_VERSION
    mods = check.source_modules()
    assert {"gamgui.app", "gamgui.web.server", "gamgui.core.gam.runner"} <= mods
    assert check.NOT_FROZEN <= mods


def test_no_entitlements_reopen_injection_or_debugging():
    for name in ("app.entitlements", "gam.entitlements"):
        assert not REOPENERS & set(_entitlements(name)), name


@pytest.mark.skipif(
    sys.platform != "darwin" or not VENDORED_GAM.exists() or not shutil.which("codesign"),
    reason="needs macOS and the vendored gam",
)
def test_gam_entitlements_match_the_vendored_upstream_binary():
    # We re-sign gam, replacing upstream's signature, so we carry upstream's entitlements. A GAM bump
    # that changes them fails here: review the difference, then update scripts/gam.entitlements.
    out = subprocess.run(
        ["codesign", "-d", "--entitlements", "-", "--xml", str(VENDORED_GAM)],
        capture_output=True, check=True,
    ).stdout
    assert _entitlements("gam.entitlements") == plistlib.loads(out)


def test_only_a_developer_id_signature_is_timestamped():
    # Notarization needs Apple's secure timestamp; a local or ad-hoc build signs offline.
    sign = (SCRIPTS / "sign_app.sh").read_text()
    assert 'TS="--timestamp=none"' in sign
    assert re.search(r'case "\$ID" in "Developer ID Application: "\*\) TS="--timestamp" ;; esac', sign)


def test_release_signs_only_through_the_build_and_checks_what_it_ships():
    rel = (SCRIPTS / "release_app.sh").read_text()
    assert not re.search(r"^\s*codesign .*--sign", rel, re.M)  # signing stays in sign_app.sh
    assert 'CODESIGN_IDENTITY="$ID" ./scripts/build_app.sh' in rel
    for step in ("scripts/check_app.py", "notarytool submit", "--wait", "stapler staple",
                 "stapler validate", "source=Notarized Developer ID", "shasum -a 256"):
        assert step in rel, step
    # The download is the tag's code: a clean tree, the tag present, the app's inputs unchanged since.
    assert "git status --porcelain" in rel and 'refs/tags/$TAG' in rel
    assert 'git diff --quiet "$TAG" HEAD -- "${INPUTS[@]}"' in rel
    inputs = set(re.search(r"INPUTS=\(([^)]*)\)", rel).group(1).split())
    # What decides the bundle's content can't be newer than the tag: code, pins, and the entitlements
    # signed into it. Only the procedure (build_app.sh, sign_app.sh, release_app.sh, check_app.py) may be.
    assert {"gamgui", "gamgui.spec", "main.py", "requirements", "scripts/app.entitlements",
            "scripts/gam.entitlements", "scripts/fetch_gam.sh", "scripts/gam_checksums.txt",
            "scripts/build_css.sh", "scripts/tailwind_checksums.txt"} <= inputs
    # The gitignored GAM is refetched against its pin, ignored bundled files are refused, and the build
    # must leave the tree clean (it rewrites app.css and VERSION).
    assert re.search(r"^\./scripts/fetch_gam\.sh$", rel, re.M)
    assert "--ignored -- gamgui/web/templates gamgui/web/static" in rel
    assert rel.index("./scripts/fetch_gam.sh") < rel.index("./scripts/build_app.sh")
    assert rel.count("git status --porcelain)") == 2
    # Under pipefail an early-exiting `grep -q` fails a good spctl assessment (SIGPIPE on its writer).
    assert not re.search(r"spctl[^\n]*[^|]\|[^|]", rel)


def _run_release_with_identities(tmp_path, listing: str):
    shim = tmp_path / "bin"
    shim.mkdir()
    sec = shim / "security"
    sec.write_text("#!/bin/sh\ncat <<'X'\n" + listing + "X\n")
    sec.chmod(0o755)
    env = {"PATH": f"{shim}:/usr/bin:/bin", "HOME": str(tmp_path)}
    return subprocess.run(["bash", str(SCRIPTS / "release_app.sh")], capture_output=True, text=True,
                          env=env, cwd=tmp_path)


@pytest.mark.skipif(sys.platform != "darwin", reason="the release script runs on macOS")
@pytest.mark.parametrize(
    ("listing", "said"),
    [
        ('  1) ABC "Apple Development: dev@example.com (AAAAAAAAAA)"\n', "No Developer ID Application identity"),
        ('  1) ABC "Developer ID Application: One (AAAAAAAAAA)"\n'
         '  2) DEF "Developer ID Application: Two (BBBBBBBBBB)"\n', "More than one"),
    ],
)
def test_release_refuses_before_building_without_one_developer_id(tmp_path, listing, said):
    # A shimmed `security`, so the check reads no real keychain; it stops before any build or notary call.
    r = _run_release_with_identities(tmp_path, listing)
    assert r.returncode == 1
    assert said in r.stderr
    assert "Building" not in r.stdout

#!/usr/bin/env bash
# Build GamGUI.app for a GitHub release: signed with your Developer ID, notarized by Apple, stapled, zipped.
# Usage: scripts/release_app.sh   (make release)
#
# Once, before the first release (both are yours to do; nothing here creates or reads a secret):
#   1. Xcode > Settings > Accounts > your team > Manage Certificates > + > Developer ID Application.
#   2. xcrun notarytool store-credentials gamgui-notary --apple-id <you> --team-id <TEAMID>
#      (it asks for an app-specific password and keeps it in your login keychain).
# DEVELOPER_ID picks the identity when the keychain holds more than one; NOTARY_PROFILE renames the profile.
#
# The release is the tagged version's code: the tree must be clean, the tag v<version> must exist, nothing
# the .app is built from may differ from it (the entitlements and pins in scripts/ included; only the build
# and signing procedure may be newer), the bundled GAM is fetched afresh against its pin, and the build
# must leave the tree as clean as it found it. Upload the zip and its .sha256 yourself
# (gh release upload v<version> dist/GamGUI-<version>-<arch>.zip dist/GamGUI-<version>-<arch>.zip.sha256).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
die() { echo "release_app.sh: $*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || die "a release is built on macOS."

# The signing identity, first: nothing is built or checked out until it exists.
ID="${DEVELOPER_ID:-}"
if [ -z "$ID" ]; then
  IDS="$(security find-identity -v -p codesigning | sed -n 's/^.*"\(Developer ID Application: .*\)"$/\1/p')"
  case "$(printf '%s' "$IDS" | grep -c .)" in
    0) die "No Developer ID Application identity in the keychain. Create one in Xcode (Settings > Accounts > Manage Certificates)." ;;
    1) ID="$IDS" ;;
    *) die "More than one Developer ID Application identity; set DEVELOPER_ID to one of:
$IDS" ;;
  esac
fi
case "$ID" in "Developer ID Application: "*) ;; *) die "DEVELOPER_ID must be a Developer ID Application identity, not: $ID" ;; esac
TEAM="$(printf '%s' "$ID" | sed -n 's/^.*(\([A-Z0-9]\{10\}\))$/\1/p')"
[ -n "$TEAM" ] || die "can't read the Team ID from: $ID"

PROFILE="${NOTARY_PROFILE:-gamgui-notary}"
xcrun notarytool history --keychain-profile "$PROFILE" >/dev/null 2>&1 \
  || die "No working notarytool profile '$PROFILE'. Run: xcrun notarytool store-credentials $PROFILE --apple-id <you> --team-id $TEAM"

VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' gamgui/__init__.py)"
TAG="v$VERSION"
[ -z "$(git status --porcelain)" ] || die "the working tree isn't clean: commit or stash first."
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null || die "no tag $TAG: tag the release first."
# Everything the bundle is built from, and what decides its content: the entitlements signed into it, the
# GAM and Tailwind pins and fetchers, the CSS build. Only the procedure (build_app.sh, sign_app.sh, this
# script, check_app.py) may be newer than the tag; check_app.py and the per-binary check below hold it.
INPUTS=(gamgui gamgui.spec main.py pyproject.toml requirements tailwind.config.js
        scripts/app.entitlements scripts/gam.entitlements scripts/fetch_gam.sh scripts/gam_checksums.txt
        scripts/build_css.sh scripts/tailwind_checksums.txt scripts/vendor_assets.sh)
git diff --quiet "$TAG" HEAD -- "${INPUTS[@]}" \
  || die "what the app is built from differs from $TAG: release from the tag, or tag a new version."
# Ignored files under the bundled templates and static files would ship without git seeing them.
STRAY="$(git status --porcelain --ignored -- gamgui/web/templates gamgui/web/static | grep '^!!' || true)"
[ -z "$STRAY" ] || die "ignored files would be bundled; remove them:
$STRAY"

# The vendored GAM is gitignored, so git can't vouch for it: replace it with a fresh copy checked against
# the committed pin (fetch_gam.sh refuses anything else).
./scripts/fetch_gam.sh

echo "==> Building $TAG, signed by: $ID"
CODESIGN_IDENTITY="$ID" ./scripts/build_app.sh
APP="dist/GamGUI.app"
build/venv/bin/python scripts/check_app.py "$APP"
# The build rewrites app.css and the GAM fetch the tracked VERSION: either differing from the commit means
# the bundle isn't the tag's.
[ -z "$(git status --porcelain)" ] || die "the build changed tracked files (git status): the bundle isn't $TAG's."

SHORT="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")"
[ "$SHORT" = "$VERSION" ] || die "the bundle says $SHORT, the release is $VERSION."

# Notarization refuses any Mach-O that isn't ours, hardened and timestamped: check every one first, so
# a miss is named here rather than in Apple's log ten minutes later.
echo "==> Checking every binary's signature..."
BAD=0
while IFS= read -r -d '' f; do
  file -b "$f" | grep -q '^Mach-O' || continue
  info="$(codesign -dvv "$f" 2>&1 || true)"
  if ! printf '%s' "$info" | grep -q "^TeamIdentifier=$TEAM$" \
     || ! printf '%s' "$info" | grep -q '^CodeDirectory .*(runtime)' \
     || ! printf '%s' "$info" | grep -q '^Timestamp='; then
    echo "    not signed for release: ${f#"$APP"/}" >&2
    BAD=1
  fi
done < <(find "$APP" -type f -print0)
[ "$BAD" = 0 ] || die "some binaries aren't Developer ID signed, hardened and timestamped."

ARCH="$(uname -m)"
ZIP="dist/GamGUI-$VERSION-$ARCH.zip"
SUBMIT="dist/GamGUI-notarize.zip"
rm -f "$ZIP" "$ZIP.sha256" "$SUBMIT"
ditto -c -k --keepParent "$APP" "$SUBMIT"

echo "==> Notarizing (this waits for Apple; usually a few minutes)..."
xcrun notarytool submit "$SUBMIT" --keychain-profile "$PROFILE" --wait --output-format json > dist/notary.json || true
STATUS="$(plutil -extract status raw -o - dist/notary.json 2>/dev/null || echo unknown)"
if [ "$STATUS" != "Accepted" ]; then
  SUB_ID="$(plutil -extract id raw -o - dist/notary.json 2>/dev/null || true)"
  [ -n "$SUB_ID" ] && xcrun notarytool log "$SUB_ID" --keychain-profile "$PROFILE" >&2 || cat dist/notary.json >&2
  die "notarization status: $STATUS"
fi
rm -f "$SUBMIT"

xcrun stapler staple "$APP"
xcrun stapler validate "$APP"
# Captured, not piped into grep -q: under pipefail an early-exiting grep would fail a good assessment.
GK="$(spctl --assess --type execute -vv "$APP" 2>&1 || true)"
printf '%s\n' "$GK"
case "$GK" in *"source=Notarized Developer ID"*) ;; *) die "Gatekeeper doesn't accept the stapled app as notarized." ;; esac

ditto -c -k --keepParent "$APP" "$ZIP"
(cd dist && shasum -a 256 "$(basename "$ZIP")" > "$(basename "$ZIP").sha256")
echo "==> Done: $ZIP"
cat "$ZIP.sha256"

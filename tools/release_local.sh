#!/usr/bin/env bash
# Build, sign and publish a Syncslop release from a local checkout.
#
#   tools/release_local.sh build     # build + verify every asset into dist/release-<version>/github
#   tools/release_local.sh publish   # upload that folder as a draft, publish it, check releases/latest
#
# It reproduces the manual 0.4.6.10/0.4.6.11 release flow (no GitHub Actions).
# Signing inputs live outside the checkout, in $SYNCSLOP_SIGNING_DIR
# (default ~/.local/share/syncslop-release, mode 0700):
#   agent.pem          peer/update signing key (private)
#   peer-public.json   its public half, embedded in the peer bundle and update helper
#   agent-public.json  legacy agent public key embedded in the APK
#   reporter.p12       APK keystore (alias "syncslop")
#   password           APK keystore password file
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here"

keys=${SYNCSLOP_SIGNING_DIR:-$HOME/.local/share/syncslop-release}
sdk=${ANDROID_HOME:-$HOME/Android/Sdk}
desktop_cache=${SYNCSLOP_DESKTOP_CACHE:-$HOME/.cache/syncslop-desktop-build}
# The established APK signer (CN=Syncslop private reporter). Installed apps only accept this one.
expected_cert=${SYNCSLOP_APK_CERT_SHA256:-d72bfe565d273712e4dc32e0828ac0599850687a618c5955698ed4255ea929fe}
export JAVA_HOME=${JAVA_HOME_17:-/usr/lib/jvm/java-17-openjdk}
export PATH="$JAVA_HOME/bin:$HOME/.local/bin:$PATH"
repo=${SYNCSLOP_REPO:-eldiegoveliz/syncslop}

version=$(python3 -c 'import json; print(json.load(open("release.json"))["version"])')
tag="v$version"
out="dist/release-$version"
github="$out/github"

die() { echo "error: $*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*"; }

preflight() {
    [[ -z $(git status --porcelain --untracked-files=no) ]] || die "working tree has uncommitted changes"
    git rev-parse -q --verify "refs/tags/$tag" >/dev/null || die "tag $tag does not exist; create it on the release commit first"
    [[ $(git rev-parse HEAD) == $(git rev-parse "$tag^{commit}") ]] || die "HEAD is not $tag; check out the tag (or move the tag) before building"
    [[ -d $keys ]] || die "signing folder $keys is missing"
    for f in agent.pem peer-public.json agent-public.json reporter.p12 password; do
        [[ -f $keys/$f ]] || die "missing $keys/$f"
    done
    [[ $(stat -c %a "$keys") == 700 ]] || die "$keys must be mode 0700"
    command -v javac >/dev/null || die "javac not found; set JAVA_HOME_17"
    [[ -x $sdk/build-tools/35.0.0/apksigner ]] || die "Android build-tools 35.0.0 not found under $sdk"
}

build() {
    preflight
    step "Release $tag from $(git rev-parse --short HEAD)"
    rm -rf "$out"
    mkdir -p "$github"

    step "Metadata, licences and quick checks"
    python3 tools/release_manifest.py --tag "$tag"
    python3 tools/check_android_policy.py
    if [[ ${SKIP_TESTS:-0} != 1 ]]; then
        python3 -m unittest discover -q
    fi

    step "Android UI and worker handoff tests"
    bash tools/android_ui_tests.sh --max-workers=2

    step "Signed portable peer bundle"
    python3 tools/build_peer_release.py --signing-key "$keys/agent.pem" --public-key "$keys/peer-public.json" \
        --output "$out/syncslop-peer.zip" \
        --bundle-url "https://github.com/$repo/releases/download/$tag/syncslop-peer.zip"

    step "Signed server kit"
    python3 - "$github/syncslop-server.zip" "$keys/agent.pem" "$keys/peer-public.json" <<'PYTHON'
from pathlib import Path
import sys
import server_update
server_update.package(Path.cwd(), *map(Path, sys.argv[1:]))
PYTHON

    step "Signed Android APK"
    python3 tools/build_reporter_apk.py --sdk "$sdk" --public-key "$keys/agent-public.json" \
        --peer-bundle "$out/syncslop-peer.zip" --peer-metadata "$out/syncslop-peer.json" \
        --peer-public-key "$keys/peer-public.json" \
        --keystore "$keys/reporter.p12" --password-file "$keys/password" --alias syncslop \
        --expected-cert-sha256 "$expected_cert" --output "$out/syncslop-reporter.apk"
    cmp <(unzip -p "$out/syncslop-reporter.apk" assets/peer_bundle.zip) "$out/syncslop-peer.zip" \
        || die "APK does not embed the peer bundle that was just built"
    cmp <(unzip -p "$out/syncslop-reporter.apk" assets/worker_agent.zip) worker/release/syncslop-agent.zip \
        || die "APK does not embed the signed private-server worker"

    step "Desktop kits (Windows x64, Arch Linux)"
    python3 tools/build_desktop_release.py --output "$out" --label "$version" \
        --update-key "$keys/peer-public.json" --dependency-cache "$desktop_cache" --download-dependencies >/dev/null

    python3 tools/verify_desktop_release.py --directory "$out" --label "$version" --update-key "$keys/peer-public.json"

    step "Linux update helper"
    python3 tools/build_linux_update_helper.py "$out" --public-key "$keys/peer-public.json"

    step "Source archive"
    git archive --format=tar.gz --prefix="syncslop-$version/" --output="$out/syncslop-source.tar.gz" "$tag"

    step "Assemble GitHub assets"
    cp "$out/syncslop-reporter.apk" "$github/syncslop-android.apk"
    cp "$out/syncslop-reporter.json" "$github/syncslop-android.json"
    cp "$out/syncslop-peer.zip" "$out/syncslop-peer.json" "$out/syncslop-update.pyz" \
       "$out/syncslop-source.tar.gz" "$out/syncslop-$version-arch-linux.tar.gz" "$github/"
    cp "$out/syncslop-$version-windows-x64.zip" "$github/syncslop-windows.zip"
    (cd "$github" && sha256sum -- * | grep -v ' SHA256SUMS$' > SHA256SUMS)

    step "Verify"
    cert=$("$sdk/build-tools/35.0.0/apksigner" verify --print-certs "$github/syncslop-android.apk" \
        | sed -n 's/^Signer #1 certificate SHA-256 digest: //p')
    [[ $cert == "$expected_cert" ]] || die "APK signer $cert is not the established certificate"
    python3 - "$github" "$keys/peer-public.json" "$version" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, '.')
import peer_installer
d, key, version = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
release = peer_installer.verify_metadata(d / 'syncslop-peer.json', key)
peer_installer._bundle(d / 'syncslop-peer.zip', release, key)
app = json.loads((d / 'syncslop-android.json').read_text())
assert app['signed'] and app['version_name'] == version, app
print('peer signature ok, android metadata ok')
PY
    # The repo's verifier opens the bundle and scans its contents; a plain `gitleaks dir`
    # only sees the archives and flags the base64 signature in syncslop-peer.json.
    if command -v gitleaks >/dev/null; then
        python3 tools/verify_peer_release.py --bundle "$github/syncslop-peer.zip" \
            --metadata "$github/syncslop-peer.json" --public-key "$keys/peer-public.json" \
            --gitleaks "$(command -v gitleaks)"
    else
        echo "warning: gitleaks not installed; skipped the secret scan" >&2
    fi
    (cd "$github" && sha256sum --check --quiet SHA256SUMS)

    step "Ready: $github"
    ls -l "$github"
}

publish() {
    [[ -f $github/SHA256SUMS ]] || die "nothing built in $github; run: $0 build"
    (cd "$github" && sha256sum --check --quiet SHA256SUMS)
    git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null || die "push the tag first: git push origin main $tag"
    notes=${NOTES:-docs/release-notes.md}
    [[ -f $notes ]] || die "release notes file $notes not found"
    title=${TITLE:-"Syncslop $version"}
    if [[ $version == *-* ]]; then channel=(--prerelease --latest=false); else channel=(--latest); fi

    if draft=$(gh release view "$tag" -R "$repo" --json isDraft --jq .isDraft 2>/dev/null); then
        [[ $draft == true ]] || die "$tag is already published; refusing to replace its assets"
        gh release upload "$tag" -R "$repo" "$github"/* --clobber
    else
        gh release create "$tag" -R "$repo" --draft --verify-tag --title "$title" --notes-file "$notes" "$github"/*
    fi
    gh release edit "$tag" -R "$repo" --draft=false "${channel[@]}"
    if [[ $version != *-* ]]; then
        latest=$(gh api "repos/$repo/releases/latest" --jq .tag_name)
        [[ $latest == "$tag" ]] || die "releases/latest is $latest, expected $tag"
    fi
    echo "Published $tag: https://github.com/$repo/releases/tag/$tag"
}

case ${1:-} in
    build) build ;;
    publish) publish ;;
    *) echo "usage: $0 build|publish" >&2; exit 2 ;;
esac

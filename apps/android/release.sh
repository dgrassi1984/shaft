#!/bin/bash
# Builds SHAFT Desk, the Android desk app, as a signed release APK: build/release/SHAFT-Desk-<version>.apk and
# build/release/android.json (what the app reads to offer an update). It never uploads anything: the release ritual
# copies both into shaft-app/ of the Pages site checkout, as it does the Mac DMG and appcast.
#
#   apps/android/release.sh [--init-key] [--allow-untagged]
#
# --init-key makes the release keystore once, at ~/.config/shaft/android/ (never in the repository). Every later
# release must be signed with the same key, or the phone refuses the update: back that folder up.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
keydir="$HOME/.config/shaft/android"
props="$keydir/signing.properties"
base="https://dgrassi1984.github.io/shaft-app"
allow_untagged=0
init=0
for a in "$@"; do
  case "$a" in
    --init-key) init=1 ;;
    --allow-untagged) allow_untagged=1 ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done

export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
[ -x "$JAVA_HOME/bin/java" ] || { echo "No JDK 17 at $JAVA_HOME: brew install openjdk@17" >&2; exit 1; }
[ -d "$ANDROID_HOME/platforms" ] || { echo "No Android SDK at $ANDROID_HOME (see apps/android/README.md)" >&2; exit 1; }

if [ "$init" = 1 ]; then
  [ -f "$props" ] && { echo "$props already exists: keep that key." >&2; exit 1; }
  mkdir -p "$keydir"; chmod 700 "$keydir"
  pass=$(openssl rand -base64 30 | tr -d '/+=')
  "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$keydir/desk-release.jks" -storetype PKCS12 -alias desk \
    -keyalg EC -groupname secp256r1 -validity 36500 -storepass "$pass" -keypass "$pass" \
    -dname "CN=SHAFT Desk" >/dev/null
  umask 077
  printf 'storeFile=%s\nstorePassword=%s\nkeyAlias=desk\nkeyPassword=%s\n' "$keydir/desk-release.jks" "$pass" "$pass" > "$props"
  echo "Release key made at $keydir. Back it up: losing it means reinstalling the app by hand."
  exit 0
fi
[ -f "$props" ] || { echo "No release key: run apps/android/release.sh --init-key once." >&2; exit 1; }

tag=$(git -C "$here" describe --exact-match --tags --match 'v[0-9]*' HEAD 2>/dev/null || true)
if [ -z "$tag" ] && [ "$allow_untagged" = 0 ]; then
  echo "HEAD is not a release tag (pass --allow-untagged for a trial build)." >&2; exit 1
fi

cd "$here"
./gradlew -q --no-configuration-cache -Psigning="$props" -Pfixture=false clean testDebugUnitTest assembleRelease
apk=app/build/outputs/apk/release/app-release.apk
[ -f "$apk" ] || { echo "no signed APK at $apk (is the key readable?)" >&2; exit 1; }
apksigner="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)/apksigner"
"$apksigner" verify "$apk"
version=$(sed -n 's/.*versionName="\([^"]*\)".*/\1/p' app/build/intermediates/merged_manifests/release/*/AndroidManifest.xml 2>/dev/null | head -1)
[ -n "$version" ] || version=$(git describe --tags --abbrev=0 --match 'v*' | sed 's/^v//')
build=$(git rev-list --count HEAD)
out="$here/build/release"; mkdir -p "$out"
name="SHAFT-Desk-$version.apk"
cp "$apk" "$out/$name"
sha=$(shasum -a 256 "$out/$name" | cut -d' ' -f1)
printf '{"version": "%s", "build": %s, "url": "%s/%s", "sha256": "%s"}\n' "$version" "$build" "$base" "$name" "$sha" \
  > "$out/android.json"
echo "$out/$name"
echo "$out/android.json"

#!/bin/bash
# Build the signed Android app: packaging/build-android.sh VERSION [BRAND_DIR [OUT_DIR]]
# Needs the Android SDK, and android/keystore.properties (git-ignored) pointing at the release key.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"; version="$1"; brand="${2:-$root/android/brand}"; out="${3:-$root/dist}"
[ -z "${JAVA_HOME:-}" ] && export JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
get() { sed -n "s/^$1=//p" "$brand/brand.properties"; }
cd "$root/android"; test -f keystore.properties || { echo "android/keystore.properties is missing" >&2; exit 1; }
# A fresh process each time: the JDK 17 bundled with Android Studio can crash in a reused Gradle daemon.
./gradlew -q --no-daemon :app:assembleRelease "-PversionName=$version" "-PbrandDir=$brand"
mkdir -p "$out"; file="$out/$(get appName | tr ' ' '-')-$version-android.apk"
cp "build/$(get applicationId)/outputs/apk/release/app-release.apk" "$file"; echo "$file"

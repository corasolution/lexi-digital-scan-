#!/usr/bin/env bash
# Signed release of BOTH editions + update manifests, uploaded to Cloudflare R2 (updates.lexicoretech.com).
#   TAURI_SIGNING_PRIVATE_KEY_PATH=~/.tauri/lexi-digital-scan-update.key TAURI_SIGNING_PRIVATE_KEY_PASSWORD=… \
#   LEXI_LICENCE_PUBKEY=… R2_ACCOUNT_ID=… R2_ACCESS_KEY_ID=… R2_SECRET_ACCESS_KEY=… ./scripts/release.sh
# Windows Authenticode / macOS notarization come from the platform env (see docs/RELEASE.md).
# Apps: lexi-digital-scan (core) and lexi-digital-scan-3d. Without the R2_* variables it only builds.
set -euo pipefail
# Desktop installers: Windows and macOS only for now (Bora, 24 Nov 2026). Linux stays for development,
# tests and the Lexi Hub server (engine only); a Linux desktop release needs LEXI_ALLOW_LINUX_DESKTOP=1.
if [[ "$(uname -s)" == Linux && "${LEXI_ALLOW_LINUX_DESKTOP:-}" != 1 ]]; then
  echo "desktop releases are Windows and macOS only for now — run this on the Windows PC or the Mac" >&2; exit 1
fi
BASE="${1:-https://updates.lexicoretech.com}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${TAURI_SIGNING_PRIVATE_KEY_PATH:=}"
if [[ -n "$TAURI_SIGNING_PRIVATE_KEY_PATH" ]]; then export TAURI_SIGNING_PRIVATE_KEY="$(cat "$TAURI_SIGNING_PRIVATE_KEY_PATH")"; fi
: "${TAURI_SIGNING_PRIVATE_KEY:?set TAURI_SIGNING_PRIVATE_KEY(_PATH) — see scripts/make-update-keys.sh}"
grep -q REPLACE_WITH_LEXI_UPDATE_PUBLIC_KEY "$ROOT/app/src-tauri/tauri.conf.json" && {
  echo "set plugins.updater.pubkey in tauri.conf.json first (scripts/make-update-keys.sh)" >&2; exit 1; }
VERSION="$(node -p "require('$ROOT/app/package.json').version")"
OVR='{"bundle":{"createUpdaterArtifacts":true}}'
# PRONOM format identification ships with every installer (v1.25); a release without it is refused
SFX=sf; [[ "${OS:-}" == Windows_NT ]] && SFX=sf.exe
[[ -x "$ROOT/app/src-tauri/resources/siegfried/$SFX" && -f "$ROOT/app/src-tauri/resources/siegfried/home/default.sig" ]] \
  || "$ROOT/scripts/fetch-siegfried.sh"
for ED in core 3d; do
  LEXI_RELEASE=1 "$ROOT/scripts/build-engine.sh" "$ED"
  ( cd "$ROOT/app" && if [[ $ED == 3d ]]; then npx tauri build --config src-tauri/tauri.3d.conf.json --config "$OVR"; else npx tauri build --config "$OVR"; fi )
  APP="lexi-digital-scan"; [[ $ED == 3d ]] && APP="lexi-digital-scan-3d"
  node "$ROOT/scripts/update-manifest.mjs" "$ROOT/app/src-tauri/target/release/bundle" "$ROOT/dist-release" "$BASE" "$APP" "$VERSION"
done
if [[ -n "${R2_ACCOUNT_ID:-}" ]]; then
  python3 "$ROOT/scripts/upload-release.py" "$ROOT/dist-release" lexi-digital-scan lexi-digital-scan-3d
else
  echo "built into dist-release/ — set R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY to upload"
fi

#!/usr/bin/env bash
# Stage Siegfried (PRONOM format identification) into app/src-tauri/resources/siegfried for the installer.
#   ./scripts/fetch-siegfried.sh                 # this machine's OS/CPU
#   ./scripts/fetch-siegfried.sh windows/amd64   # cross-build (Go needs no C compiler: CGO off)
#   SF_VERSION=v1.11.9 ./scripts/fetch-siegfried.sh
# Needs git + Go (any recent Go: GOTOOLCHAIN=auto fetches the version Siegfried asks for) and internet.
# Builds from the tagged source, so no release-asset names to guess, and copies the tag's own
# PRONOM signature file (cmd/roy/data/default.sig) — the same one `sf -update` would install.
# Siegfried: Apache-2.0 (Richard Lehane). PRONOM data: The National Archives (UK) — see THIRD_PARTY_LICENSES.md.
set -euo pipefail
SF_VERSION="${SF_VERSION:-v1.11.9}"
TARGET="${1:-$(go env GOOS)/$(go env GOARCH)}"
GOOS="${TARGET%/*}"; GOARCH="${TARGET#*/}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/app/src-tauri/resources/siegfried"
SRC="$(mktemp -d)"; trap 'rm -rf "$SRC"' EXIT

git clone -q --depth 1 --branch "$SF_VERSION" https://github.com/richardlehane/siegfried "$SRC/siegfried"
EXE=sf; [[ "$GOOS" == windows ]] && EXE=sf.exe
( cd "$SRC/siegfried" && CGO_ENABLED=0 GOOS="$GOOS" GOARCH="$GOARCH" GOTOOLCHAIN=auto \
    go build -trimpath -ldflags "-s -w" -o "$SRC/$EXE" ./cmd/sf )

rm -f "$OUT/sf" "$OUT/sf.exe"; rm -rf "$OUT/home"; mkdir -p "$OUT/home"
cp "$SRC/$EXE" "$OUT/$EXE"; chmod 755 "$OUT/$EXE"
cp "$SRC/siegfried/cmd/roy/data/default.sig" "$OUT/home/default.sig"
cp "$SRC/siegfried/LICENSE.txt" "$OUT/LICENSE-siegfried.txt"
printf '%s %s/%s (built from source, %s)\n' "$SF_VERSION" "$GOOS" "$GOARCH" "$(date -u +%Y-%m-%d)" > "$OUT/VERSION"
shasum -a 256 "$OUT/$EXE" "$OUT/home/default.sig" 2>/dev/null || sha256sum "$OUT/$EXE" "$OUT/home/default.sig"

if [[ "$GOOS" == "$(go env GOHOSTOS)" && "$GOARCH" == "$(go env GOHOSTARCH)" ]]; then
  "$OUT/$EXE" -home "$OUT/home" -version
  printf 'test' > "$SRC/t.txt"; "$OUT/$EXE" -home "$OUT/home" -json "$SRC/t.txt" >/dev/null && echo "sf runs"
fi
echo "Staged Siegfried $SF_VERSION ($TARGET) -> $OUT"

#!/usr/bin/env bash
# macOS (Apple Silicon): build the Object Capture helper and place it as a Tauri sidecar.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/native/objcap"
swift build -c release
TRIPLE="$(rustc -vV | sed -n 's/host: //p')"
cp .build/release/lexi-objcap "$ROOT/app/src-tauri/binaries/lexi-objcap-$TRIPLE"
echo "sidecar -> app/src-tauri/binaries/lexi-objcap-$TRIPLE"

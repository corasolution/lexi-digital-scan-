#!/usr/bin/env bash
# Once, on Lexi Core's release machine (NOT in the repo, NOT on scan stations):
# make the key pair that signs app updates. The PUBLIC key goes into tauri.conf.json
# (plugins.updater.pubkey); the PRIVATE key + password go into the release machine's secret
# store / CI secrets as TAURI_SIGNING_PRIVATE_KEY(_PATH) and TAURI_SIGNING_PRIVATE_KEY_PASSWORD.
# Losing the private key means installed apps can never be updated again — back it up offline.
set -euo pipefail
KEY="${1:-$HOME/.tauri/lexi-digital-scan-update.key}"
mkdir -p "$(dirname "$KEY")"
cd "$(dirname "$0")/../app"
npx tauri signer generate -w "$KEY"
echo
echo "Public key (paste into app/src-tauri/tauri.conf.json → plugins.updater.pubkey):"
cat "$KEY.pub"

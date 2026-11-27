# Releasing Lexi Digital Scan (signed builds + automatic updates)

Nothing here was run in the build workspace: it needs Lexi Core's certificates and keys.
Each step says what to verify on the real machine.

## 1. Update signing key (once)

```bash
./scripts/make-update-keys.sh            # → ~/.tauri/lexi-digital-scan-update.key (+ .pub)
```
Paste the public key into `app/src-tauri/tauri.conf.json` → `plugins.updater.pubkey` and commit it.
Store the private key and its password in the release machine's secret store / CI secrets
(`TAURI_SIGNING_PRIVATE_KEY` or `_PATH`, `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`). Back it up offline:
**if it is lost, installed stations can never be updated again** (they reject any other key).

## 2. Update server: Cloudflare R2 (shared by every Lexi app, docs/LEXI_PLATFORM.md §4)

Bucket `lexi-updates` with the custom domain `updates.lexicoretech.com`:
```
https://updates.lexicoretech.com/lexi-digital-scan/latest.json      ← "Lexi Digital Scan"
https://updates.lexicoretech.com/lexi-digital-scan-3d/latest.json   ← "Lexi Digital Scan 3D"
<app>/<version>/<os-cpu>/<installer + .sig>
```
The two editions are separate app ids in the update layout, so a 3D station never "updates" to the core
edition. Create an R2 API token (Object Read & Write on `lexi-updates`) for the release machine.

## 2b. Licence key (once, for ALL Lexi apps)

`scripts/issue-licence.py --new-key ~/.lexi/licence.key` prints the public key. Keep the private key offline
with a backup: it signs every customer licence. Release builds take the public key from `LEXI_LICENCE_PUBKEY`
(`release.sh` sets `LEXI_RELEASE=1`, which refuses a missing key or the test key). The same public key goes
into the AI Worker (`platform/lexi-ai-worker/wrangler.toml`).

## 3. Build + sign + upload on each OS

```bash
./scripts/build-heif-decoder.sh                     # once per clean venv (no GPL x265)
TAURI_SIGNING_PRIVATE_KEY_PATH=… TAURI_SIGNING_PRIVATE_KEY_PASSWORD=… LEXI_LICENCE_PUBKEY=… \
R2_ACCOUNT_ID=… R2_ACCESS_KEY_ID=… R2_SECRET_ACCESS_KEY=… ./scripts/release.sh
```
`release.sh` builds both editions, `scripts/update-manifest.mjs` writes `dist-release/<app>/<version>/<os-cpu>/`
and merges `dist-release/<app>/latest.json`, and `scripts/upload-release.py` uploads installers first and
each `latest.json` last (no-cache), keeping the newest 3 versions. Run it on Windows, macOS and Linux (or in
CI); each run adds its platform to the published manifest (same version = merged), so run them one after another, not at the same moment.

## 4. On a station

Settings → Updates & crash reports → **Check for updates** → **Install and restart**. An update whose
signature does not match the public key is refused. Until the public key is set, the button says
"Updates are not set up for this build yet".

## 5. Crash reports

Off by default. When an admin switches them on, reports (version, OS, error type, scrubbed message,
Lexi source lines — never item data, paths, metadata or credentials) are POSTed as JSON to
`https://ai.lexicoretech.com/v1/crash-reports/lexi-digital-scan` (since v1.30; override: `LEXI_CRASH_URL` or
`crash.settings url=`). The Lexi platform Worker receives them (`platform/lexi-ai-worker/src/crash.js`,
LEXI_PLATFORM.md §9): it answers 202 when stored, so the app deletes its copy; unsent reports wait in the
per-user `crash-reports/` folder (max 200). Read them at `account.lexicoretech.com/admin/crashes`.
Deploying: `wrangler d1 execute lexi-ai --file schema.sql` adds the two crash tables, then `wrangler deploy`.

## Windows installer without a Windows PC (GitHub Actions)

`.github/workflows/windows-installer.yml` builds the NSIS installer on a GitHub-hosted Windows runner:
Actions → windows-installer → Run workflow (edition core / 3d / both, Tesseract models, decode-only HEIC on/off).
It stages Tesseract (Chocolatey UB Mannheim + models) and Siegfried, runs the app checks, builds the sidecar
with `scripts/build-engine.ps1`, smoke-tests it (`engine.info`), bundles with `tauri build --bundles nsis` and
uploads `dist-release/<edition>/*.exe` as the run's artifact. Without the `LEXI_LICENCE_PUBKEY` secret it is a
**test build** (TEST licence key); without decode-only HEIC it carries the PyPI pillow-heif wheel (GPL x265) —
do not distribute either. Unsigned (no Authenticode): Windows SmartScreen warns on first start.

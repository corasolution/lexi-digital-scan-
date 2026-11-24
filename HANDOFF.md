# HANDOFF.md — continuing Lexi Digital Scan in Claude Code

Read this first, then `CLAUDE.md` (the full spec: architecture, rules, RPC table, gotchas, §10 "Next").
State at hand-off: **v1.31.0, 24 Nov 2026.** Every test passes (numbers below). Nothing is half-built.

## 1. Set up a new machine (once)

```bash
git init && git add -A && git commit -m "Lexi Digital Scan v1.31.0 (hand-off)"   # the zip has no git history

# Engine (Python 3.11+, Tesseract 5 with khm + eng on PATH)
cd engine && python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,hub]"            # hub = psycopg, only for the PostgreSQL tests / Lexi Hub
python -m pytest tests/ -q              # makes its fixtures in /tmp/lexi-fixtures on first run (LEXI_FIXTURES to move them)

# App (Node 20+, Rust stable; Linux also libwebkit2gtk-4.1-dev)
cd ../app && npm install && npm run check:i18n && npm run test:messages && npx tsc --noEmit -p .
cd src-tauri && cargo test --lib

# Platform (Cloudflare Worker: AI service + account service + portal + crash reports); wrangler is a dev-only dependency
cd ../../platform/lexi-ai-worker && npm install && npm test && npm run test:workerd   # Node suite, then Cloudflare's runtime
```
UI in a browser against the real engine: `python -m lexi_engine.devbridge --root ~/LexiScanArchive` (in `engine/`) + `npm run dev` (in `app/`), open http://localhost:1420.

## 2. The release routine (do this for every feature)

1. Build and test the feature; extend `engine/tests/test_e2e.py` (through the real JSON-RPC process).
2. Khmer: every UI string through `tr()` with its Khmer in `app/src/i18n/km.ts`; every new engine message gets a template in `messages.ts`, its Khmer, and a line in `app/scripts/engine-messages.json`.
3. Bump the version in 6 places: `app/package.json`, `app/package-lock.json` (top), `app/src-tauri/tauri.conf.json`, `app/src-tauri/Cargo.toml`, `app/src-tauri/Cargo.lock` (the `lexi-digital-scan` entry), `engine/pyproject.toml`, `engine/lexi_engine/__init__.py`.
4. Engine tests on both databases: `PG_URL=postgresql://user@localhost:5432/lexi_test scripts/test-matrix.sh` — a THROWAWAY test server, never a production hub.
5. Frozen editions, built with the TEST licence key in a CLEAN venv (`scripts/build-heif-decoder.sh` once per venv):
   ```bash
   KEY=$(python3 -c "import sys;sys.path.insert(0,'engine/tests');from licence_test_key import TEST_PUBLIC;print(TEST_PUBLIC)")
   cd engine && LEXI_LICENCE_PUBKEY=$KEY ../scripts/build-engine.sh core
   LEXI_SLOW=1 LEXI_ENGINE_BIN=dist/lexi-engine python -m pytest tests/ -q
   LEXI_LICENCE_PUBKEY=$KEY ../scripts/build-engine.sh 3d
   LEXI_SLOW=1 LEXI_ENGINE_BIN=dist/lexi-engine python -m pytest tests/ -q
   ```
   Real releases use the REAL public key (`scripts/release.sh`, `docs/RELEASE.md`).
6. `npm test` and `npm run test:workerd` (platform), `npm run check:i18n` + `npm run test:messages` + `npx tsc --noEmit -p .` (app), `cargo test --lib` (src-tauri).
7. Docs: `CLAUDE.md` (status line, verified-vs-untested table, repo layout, RPC table, §9 gotchas, §10 "vX done"), `README.md` ("New in"), `THIRD_PARTY_LICENSES.md` (every new dependency or bundled file), and `docs/LEXI_PLATFORM.md` / `docs/MULTI_STATION.md` when touched.
8. Screenshots of new screens in `docs/screenshots/` (next number: 115), English and Khmer.

Expected results at v1.31: engine 55 passed + 1 skipped on SQLite and on PostgreSQL; frozen core 53 + 3 skipped, frozen 3D 55 + 1 skipped; Rust 5; platform 19 + workerd 1; i18n 0 problems; messages 63/63.

## 3. Decisions and rules that must hold

- **Desktop installers: Windows and macOS only for now (Bora, 24 Nov 2026).** No Linux desktop build or Linux desktop testing; `scripts/release.sh` refuses on Linux. Linux is still used for development, the test suite and the Lexi Hub server (engine only).
- **ABA PayWay is ON HOLD (Bora, 23 Nov 2026)**: no ABA work of any kind and do not propose it, until Bora asks. The ABA code already built stays as it is.
- No Pro trial: the Free plan is the way to try the app.
- The licence ROOT private key stays offline and never goes on a server; the online signer key is certified by it for licences of ≤ 40 days, certificates of ~120 days.
- Gemini only, paid tier only (the free tier trains on data). Closed or restricted items are never sent to AI. AI credits = Gemini cost + 50 %.
- Only token/password hashes are stored; passwords are never stored on PCs. Credentials never go in `archive.json`.
- v1 originals are immutable; every change is a new version; PREMIS is append-only (CLAUDE.md §4).
- The engine is the authority for roles and Pro features (`auth.check`, `licence.PRO`); new Pro methods go in `licence.PRO`, new item writes in hub `WRITES`, new path-taking methods in the hub path tables.
- No GPL code in either edition (the build scripts check for libx265); AGPL Ghostscript is never bundled.
- Bora's style: concise, plain language, a direct recommendation for what to build next.

## 4. Where things stand

**Done (v1.0 – v1.27)**: see CLAUDE.md §10. The latest: v1.24 statistics screen, v1.25 bundled Siegfried (PRONOM IDs), v1.26 monthly report (PDF/CSV, English/Khmer), v1.27 searchable report PDF, v1.28 the report saved automatically each month, v1.29 EAD3 + ALTO checked against the official schemas, v1.30 the crash-report endpoint in the Worker, v1.31 the Worker tested in Cloudflare's runtime (workerd).

**Bora's build list is finished.** Next build items that need nothing from outside, in the recommended order:
1. The importer's Laravel layer with Orchestra Testbench — needs Packagist (blocked in the old sandbox; fine on a normal PC).
2. Anything Bora asks for next.
- First Worker deploy (needs Bora's Cloudflare login): `scripts/deploy-platform.sh` → `--remote` → `--go`, steps in docs/LEXI_PLATFORM.md §3. The offline checks pass today; only the D1 id, the licence public key and the two secrets are missing.
- Rule: `platform/lexi-ai-worker/src/index.js` exports only the Worker; shared code goes in `src/lib.js` (workerd refuses other named exports).

On a PC with loc.gov access, also run the suite with `LEXI_XSD_LOC` (see `.github/workflows/engine.yml`) to check MARC21slim, METS and PREMIS.

**Waiting for people, hardware or accounts** (CLAUDE.md §10, items 1–6), for example:
- Khmer terminology review by Ministry of Transport staff: sheet https://claude.ai/artifact/VfjG1KcKFb9UmxCM2BdssP (145 terms; private to Bora until he shares it). Agreed changes go into `km.ts`, `messages.ts` AND `engine/lexi_engine/statsreport.py`'s `KM` table.
- Siegfried on the release PC (`scripts/fetch-siegfried.sh` / `.ps1` needs Go + internet; it was only tested with the stand-in `engine/tests/fake_sf/sf`), plus `go-licenses report ./cmd/sf` and the PRONOM data terms with The National Archives.
- Real keys (licence root, update signing), `wrangler deploy` with a paid Gemini key, Cloudflare Email Service onboarding, Windows/macOS installers and signing, real cameras/phones, the MoT hub pilot, eLibrary repo access (`corasolution/elibrary`).

## 5. Notes from the build environment

- The previous sessions ran in a sandbox without some network hosts (proxy.golang.org, loc.gov schemas): those parts are written and tested with stand-ins, marked in CLAUDE.md's "verified vs. untested" table.
- `docs/screenshots/` were made with Playwright against the devbridge; demo data with back-dated PREMIS events came from throwaway archives (never a real one).
- Not in the zip (rebuilt by the scripts or `npm install`): `node_modules`, `target`, `engine/dist`, `engine/build`, `app/dist`, `app/src-tauri/binaries`, test fixtures, and Siegfried (`scripts/fetch-siegfried.*`). The staged Tesseract under `app/src-tauri/resources/tesseract/` IS in the zip but gitignored (re-stage with `scripts/fetch-tesseract.*` on each build PC).

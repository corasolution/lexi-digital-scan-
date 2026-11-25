# Third-party components — Lexi Digital Scan v1.31

Generated from the clean build environment (`pip-licenses`) plus the non-Python parts.
**Not legal advice; have counsel confirm before selling closed-source.**

## Action items
- **v1.31 adds a development-only tool**: wrangler 4.167 (MIT OR Apache-2.0, Cloudflare) with workerd (Apache-2.0) in `platform/lexi-ai-worker` devDependencies, to test the Worker in Cloudflare's runtime. Nothing of it is in the app or the deployed Worker.
- **v1.30 adds no dependencies** (the crash-report endpoint is plain Worker code with Web Crypto SHA-256).
- **v1.29 adds no shipped dependencies**: the tests carry the official EAD3 1.1.1 schema (SAA, CC0 1.0) and ALTO 4.4 schema (ALTO Board) in `engine/tests/schemas/`; they are never bundled in the app.
- **v1.28 adds no dependencies** (the automatic monthly report reuses the v1.26 report code).
- **v1.27 adds no dependencies**: the report's text layer uses pikepdf (already bundled) and Tesseract's 572-byte GlyphLessFont `pdf.ttf` (Apache-2.0, part of Tesseract, already listed), copied into the engine as `lexi_engine/fonts/glyphless.ttf`.
- **v1.26 adds no dependencies** (the monthly report uses Pillow, img2pdf and the bundled Noto Sans Khmer, as the QR labels do; the CSV uses the standard library).
- **v1.25 bundles Siegfried (Apache-2.0)** in the installer as a separate program (`resources/siegfried/sf`, run as a subprocess, never linked), built from the pinned source tag by `scripts/fetch-siegfried.*`. Its Go modules: richardlehane/characterize, match, mscfb, msoleps, webarchive, xmldetect and ross-spencer/wikiprov, spargo (Apache-2.0 / BSD-style, per their repos), golang.org/x/image, sys, text (BSD-3-Clause), plus the Go standard library (BSD-3-Clause). **Confirm on the release PC with `go-licenses report ./cmd/sf`** (not runnable here: the module proxy was blocked). `LICENSE-siegfried.txt` ships next to the binary. The signature file `default.sig` is compiled from **PRONOM data (The National Archives, UK)**, which TNA publishes for reuse and which Siegfried, DROID and the preservation systems built on them redistribute. **Confirm the exact terms with TNA before selling** (UK government data is usually under the Open Government Licence; not verified here) and credit "Contains PRONOM data © The National Archives" in the installer's notices.
- **v1.24 adds no dependencies** (statistics use the standard library; the chart is plain SVG in React).
- **v1.23 adds no dependencies** (the line re-layout uses the standard library's difflib and ElementTree).
- **v1.22 adds no dependencies** (prorating PC changes is Worker code only).
- **v1.21 adds no dependencies** (overnight metadata and summaries reuse the existing AI client and the same paid Gemini API).
- **v1.20 adds no dependencies** (previews use Pillow / rawpy, already bundled; the station cache uses the existing Rust crates).
- **v1.19 adds no dependencies** (capture-only mode and the duplicate check use the standard library, OpenCV and the existing Rust crates).
- **v1.18 adds no dependencies**: account email uses the Cloudflare Email Service binding (a Cloudflare service under Lexi Core's Cloudflare account, not a software licence).
- **v1.17 adds no dependencies** (overnight AI uses the standard library and plain Worker code; Gemini Batch is the same paid Google API).
- **v1.16 adds no new dependencies**: the hub mirror uses the standard library; the station uses the `url` crate (MIT / Apache-2.0, already in the tree through Tauri) directly.
- **Pro by subscription (v1.15) adds no dependencies**: the engine uses `cryptography` (already listed) and `urllib`; the Worker signs with Web Crypto Ed25519. ABA PayWay Credentials on File is part of Lexi Core's merchant agreement with ABA Bank, not a software licence.
- **Customer portal (platform) adds no dependencies**: plain Worker code (Web Crypto for PBKDF2 and HMAC); tests use Node's built-in `node:sqlite`. ABA PayWay is a bank payment service under Lexi Core's merchant agreement, not a software licence.
- **v1.14 adds no dependencies** (author sync uses the standard library; the importer additions use Laravel, already required).
- **v1.13 adds no dependencies.** Licences use `cryptography` (already bundled) for Ed25519; the AI client and R2 upload use the standard library; the AI Worker (`platform/lexi-ai-worker`, runs on Cloudflare, not shipped to customers) has no npm dependencies. Gemini is a paid Google API used by Lexi Core's service (Google's API terms apply to Lexi Core, not to the station).
- **v1.12 adds no dependencies** (item leases are plain Python + React). v1.11 added none either.
- **v1.10 (Lexi Hub)** adds no Python dependency. The desktop app adds Rust crates for the hub client, all MIT / Apache-2.0: reqwest (already in the tree via the updater), rustls with the ring provider (ring: ISC/MIT-style and Apache-2.0), tokio-util, futures-util, sha2, hex and percent-encoding.
- **psycopg 3 (v1.9, Lexi Hub only) — LGPL-3.0.** The PostgreSQL driver is in the optional `hub` extra, NOT in either station sidecar. It is imported dynamically and unmodified, like img2pdf, so the same LGPL obligations apply wherever the hub is distributed. `psycopg[binary]` bundles libpq (PostgreSQL Licence, permissive) and OpenSSL (Apache-2.0). PostgreSQL itself (PostgreSQL Licence) runs as a separate server.
- **v1.8 adds no dependencies.** IIIF tiles use Pillow (already bundled), S3 multipart uses the existing stdlib SigV4 client, and LoC sync uses urllib. IIIF Image API and id.loc.gov data are open specifications/data: LC authority data is public domain (US government work).
- **pymeshlab (GPL-3.0) was removed in v1.6.** Mesh clean-up now uses trimesh (MIT), fast_simplification (MIT), scikit-image (BSD-3) and rtree (MIT). Neither edition ships GPL code (verified: no libx265 in either frozen engine).
- **pillow-heif: resolved in v1.6.1.** The PyPI wheels link **libx265 (GPL-2.0+, HEVC encoder)** as a hard dependency (checked: `libheif_info()` lists the x265 encoder, `readelf` shows `NEEDED libx265`), and it was inside both frozen engines. Release builds now use `scripts/build-heif-decoder.sh|.ps1`: libheif 1.23.6 + libde265 1.1.3 built **decode-only** (every encoder and plugin loading off), pillow-heif 1.8.1 built from source against them. libheif and libde265 are **LGPL-3.0**, shipped as separate, replaceable shared libraries, unmodified. `build-engine.sh|.ps1` refuse to build if pillow-heif reports any encoder, or if `libx265` is found in the binary (`LEXI_ALLOW_GPL_HEIF=1` for local dev only).
- **LibRaw (via rawpy, v1.7)** is dual-licensed LGPL-2.1 / CDDL-1.0; we use it under LGPL-2.1 as the shared library shipped inside the rawpy wheel (unmodified, replaceable). rawpy itself is MIT. LibRaw's optional GPL demosaic packs are NOT included in the rawpy wheels — keep it that way (do not build rawpy against a LibRaw with the GPL2/GPL3 packs).
- **GNU FriBiDi (macOS sidecar only, 25 Nov 2026) — LGPL-2.1+.** Pillow's Khmer shaping (libraqm, bundled in the Pillow wheel) needs FriBiDi at run time; on Linux it is the system library, on macOS `scripts/build-engine.sh` bundles an unmodified `libfribidi` (only its install name set to `libfribidi.dylib` and re-signed ad hoc so Pillow's dlopen finds it) as a separate shared library, loaded by `lexi_engine/__init__.py`. Replaceable like the others.
- **LGPL obligations (img2pdf, libheif, libde265, LibRaw, FriBiDi):** keep them dynamically loaded and replaceable, include their licence texts and a written offer / link to their sources in the installer's notices, and do not forbid reverse engineering for debugging those libraries in the EULA. **Counsel still to sign off** on the EULA wording before closed-source sale.
- **Ghostscript (PDF/A)** is AGPL. It is **not bundled**; the app uses an existing install (`LEXI_GS`). Keep it that way or buy an Artifex licence.
- **PyMuPDF (AGPL)** was removed in v1.0 and replaced by pypdfium2 (BSD/Apache).
- **img2pdf — LGPL-3.0**: used as an unmodified, dynamically imported Python library. Keep it replaceable (it is).

## Python engine (bundled in the sidecar)
| Name                   | Version      | License                                            |
|------------------------|--------------|----------------------------------------------------|
| opencv-contrib-python-headless | 5.1.0.95 | Apache Software License (contrib adds the mcc colour-chart detector; no non-free modules) |
| onnx                   | 1.23.2       | Apache-2.0                                         |
| pycolmap               | 4.2.1        | BSD License                                        |
| scipy                  | 1.18.1       | BSD License                                        |
| qrcode                 | 8.2          | BSD License; Other/Proprietary License             |
| networkx               | 3.7          | BSD-3-Clause                                       |
| pillow_heif            | 1.8.1        | BSD-3-Clause (built from source, decode-only)      |
| libheif                | 1.23.6       | LGPL-3.0 (shared library, no encoders)             |
| libde265               | 1.1.3        | LGPL-3.0 (shared library, decoder only)            |
| GNU FriBiDi (macOS)    | 1.0.x        | LGPL-2.1-or-later (shared library, unmodified)     |
| numpy                  | 2.5.5        | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| pypdfium2              | 5.15.2       | BSD-3-Clause, Apache-2.0, dependency licenses      |
| img2pdf                | 0.6.3        | GNU Lesser General Public License v3 (LGPLv3)      |
| scikit-image           | 0.26.0       | BSD-3-Clause (3D edition only)                     |
| rtree                  | 1.4.1        | MIT (3D edition only; bundles libspatialindex, MIT) |
| fast_simplification    | 0.2.0        | MIT                                                |
| onnxruntime            | 1.32.0       | MIT License                                        |
| trimesh                | 5.2.1        | MIT License                                        |
| pillow                 | 13.0.0       | MIT-CMU                                            |
| pikepdf                | 10.18.2      | MPL-2.0                                            |
| cryptography           | 50.0.2       | Apache-2.0 OR BSD-3-Clause (station CA for the phone's HTTPS live camera; bundles OpenSSL 3, Apache-2.0) |
| rawpy                  | 0.28.0       | MIT (bundles LibRaw 0.22, LGPL-2.1 / CDDL-1.0)     |

| pymarc | 5.x | BSD-2-Clause |
| rdflib | 7.x | BSD-3-Clause |

Hub only (optional `hub` extra, never in the station sidecar): psycopg 3.3 (LGPL-3.0) + psycopg-binary (libpq: PostgreSQL Licence).

Development / test only (never bundled): wrangler + workerd (platform tests, MIT OR Apache-2.0 / Apache-2.0), EAD3 1.1.1 XSD (CC0 1.0) and ALTO 4.4 XSD (`engine/tests/schemas/`), lxml (BSD-3), moto (Apache-2.0, S3 test server), tifffile (BSD-3, DNG test fixture), pytest (MIT), PyInstaller (GPL-2.0 with bootloader exception — the exception allows distributing the frozen app under any licence).

## Native / data / models
| Component | Licence | Bundled? |
|---|---|---|
| Tesseract OCR 5 | Apache-2.0 | yes (resources/tesseract, Windows/macOS); its GlyphLessFont `pdf.ttf` also in the engine (`fonts/glyphless.ttf`) |
| Noto Sans Khmer font (labels, monthly report) | SIL OFL 1.1 (`engine/lexi_engine/fonts/OFL.txt`) | yes (engine) |
| tessdata / tessdata_best (khm, eng, osd) | Apache-2.0 | yes |
| Real-ESRGAN `realesr-general-x4v3` weights | BSD-3-Clause (xinntao/Real-ESRGAN) | downloaded on demand |
| COLMAP | BSD-3-Clause | no (optional, user-installed with CUDA) |
| Apple RealityKit Object Capture | Apple SDK (system framework) | no (macOS system) |
| Ghostscript | AGPL-3.0 | **no** |
| Siegfried (format ID, PRONOM) | Apache-2.0 | **yes since v1.25** (`resources/siegfried/`, a separate program; `LEXI_SF` / PATH still honoured) |
| PRONOM signature data (`default.sig`) | The National Archives (UK), published for reuse — exact terms to confirm | yes, with Siegfried (attribution in the notices) |
| gphoto2 / libgphoto2 (tethered capture) | GPL-2.0 / LGPL-2.1 | **no** — user-installed, run as a separate program (`LEXI_GPHOTO2`), never linked |
| JHOVE (TIFF/JPEG validation) | LGPL-2.1 | no (optional, `LEXI_JHOVE` / PATH) |
| veraPDF (PDF/A validation) | GPL-3.0 / MPL-2.0 dual | no (optional, `LEXI_VERAPDF` / PATH; run as a separate process) |

## Desktop app (Tauri + web)
| Component | Licence |
|---|---|
| Tauri v2, tauri-plugin-dialog / opener / updater / process | MIT / Apache-2.0 |
| minisign-verify (update signatures, via the updater) | MIT |
| keyring (Rust) | MIT / Apache-2.0 |
| reqwest, rustls (+ ring), tokio-util, futures-util, sha2, hex, percent-encoding — Lexi Hub client | MIT / Apache-2.0 (ring: ISC-style + Apache-2.0) |
| React 19, Vite, Tailwind CSS v4 | MIT |
| @google/model-viewer (includes three.js) | Apache-2.0 (three.js MIT) |
| Inter, Kantumruy Pro fonts (bundled via @fontsource, MIT packaging) | SIL OFL 1.1 |

## Importer (elibrary-import)
No runtime dependencies beyond PHP ext-zip/json; Laravel (MIT) in the host app.

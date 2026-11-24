#!/usr/bin/env bash
# Build the lexi-engine sidecar for the current OS and drop it where Tauri expects it:
#   app/src-tauri/binaries/lexi-engine-<target-triple>[.exe]
#
#   ./scripts/build-engine.sh core   photos, books, maps, PDFs (~190 MB)
#   ./scripts/build-engine.sh 3d     + 3D objects / photogrammetry (~370 MB)   [default]
# Use a CLEAN virtualenv: PyInstaller bundles whatever is importable.
set -euo pipefail
EDITION="${1:-3d}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/engine"
python3 -m pip install -q -r requirements.txt pyinstaller
# Licence guard: the PyPI pillow-heif wheels link libx265 (GPL). Release builds need the
# decode-only build from scripts/build-heif-decoder.sh. LEXI_ALLOW_GPL_HEIF=1 = local dev only.
if [[ "${LEXI_ALLOW_GPL_HEIF:-0}" != "1" ]]; then
  python3 -c "import pillow_heif,sys; e={k for k in pillow_heif.libheif_info().get('encoders',{}) if k!='mask'}; sys.exit('pillow-heif links encoders %s (x265 is GPL): run scripts/build-heif-decoder.sh first' % sorted(e) if e else 0)"
fi
# Licence key built into the sidecar (a frozen build never reads it from the environment):
#   LEXI_LICENCE_PUBKEY=<Lexi Core public key, scripts/issue-licence.py --new-key>. Unset = Free only.
#   LEXI_RELEASE=1 refuses the TEST key from engine/tests/licence_test_key.py.
TEST_PUB="$(python3 -c "import sys; sys.path.insert(0,'tests'); from licence_test_key import TEST_PUBLIC; print(TEST_PUBLIC)")"
if [[ "${LEXI_RELEASE:-0}" == "1" && ( -z "${LEXI_LICENCE_PUBKEY:-}" || "${LEXI_LICENCE_PUBKEY:-}" == "$TEST_PUB" ) ]]; then
  echo "FAIL: release build needs Lexi Core's licence public key in LEXI_LICENCE_PUBKEY (not the test key)" >&2; exit 1
fi
[[ -z "${LEXI_LICENCE_PUBKEY:-}" ]] && echo "note: no LEXI_LICENCE_PUBKEY — this sidecar runs Free only" >&2
printf '# written by scripts/build-engine.sh — do not edit\nPUBKEY = "%s"\n' "${LEXI_LICENCE_PUBKEY:-}" > lexi_engine/_licence_key.py
trap 'rm -f "$ROOT/engine/lexi_engine/_licence_key.py"' EXIT
ARGS=(--noconfirm --clean --onefile --name lexi-engine --collect-all pypdfium2 --collect-submodules qrcode
      --collect-all pillow_heif --collect-all rawpy --collect-all onnxruntime --collect-all rdflib --copy-metadata rdflib --collect-submodules pymarc --hidden-import pikepdf._core --collect-submodules lexi_engine --add-data lexi_engine/fonts:lexi_engine/fonts --exclude-module tkinter --paths .)
if [[ "$EDITION" == "core" ]]; then
  ARGS+=(--exclude-module trimesh --exclude-module skimage --exclude-module pycolmap
         --exclude-module fast_simplification --exclude-module networkx --exclude-module scipy)
else
  ARGS+=(--collect-submodules skimage.measure --collect-all pycolmap --collect-all trimesh)
fi
python3 -m PyInstaller "${ARGS[@]}" entry.py
if [[ "${LEXI_ALLOW_GPL_HEIF:-0}" != "1" ]] && strings "dist/lexi-engine" 2>/dev/null | grep -q "libx265"; then
  echo "FAIL: libx265 (GPL) is inside dist/lexi-engine" >&2; exit 1
fi
TRIPLE="$(rustc -vV | sed -n 's/host: //p')"
EXT=""; [[ "$TRIPLE" == *windows* ]] && EXT=".exe"
mkdir -p "$ROOT/app/src-tauri/binaries"
cp "dist/lexi-engine$EXT" "$ROOT/app/src-tauri/binaries/lexi-engine-$TRIPLE$EXT"
echo "$EDITION sidecar -> app/src-tauri/binaries/lexi-engine-$TRIPLE$EXT ($(du -h "dist/lexi-engine$EXT" | cut -f1))"

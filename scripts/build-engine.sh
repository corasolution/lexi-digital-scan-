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
# macOS: Pillow's Khmer shaping (raqm) needs FriBiDi at run time and the Pillow wheel does not ship it.
# Bundle a copy renamed to the install name Pillow dlopen()s ("libfribidi.dylib", re-signed ad hoc);
# lexi_engine/__init__.py loads it before Pillow does. Without it labels + reports draw broken Khmer.
EXTRA=()
if [[ "$(uname)" == "Darwin" ]]; then
  FB=""
  for c in "${LEXI_FRIBIDI:-}" "$(brew --prefix fribidi 2>/dev/null)/lib/libfribidi.0.dylib" \
           "$HOME/.local/share/lexi-tesseract/lib/libfribidi.0.dylib" /opt/homebrew/lib/libfribidi.0.dylib /usr/local/lib/libfribidi.0.dylib; do
    [[ -n "$c" && -f "$c" ]] && { FB="$c"; break; }
  done
  if [[ -n "$FB" ]]; then
    mkdir -p build-extra && cp "$FB" build-extra/libfribidi.dylib && chmod u+w build-extra/libfribidi.dylib
    install_name_tool -id libfribidi.dylib build-extra/libfribidi.dylib 2>/dev/null
    codesign -f -s - build-extra/libfribidi.dylib >/dev/null 2>&1 || true
    EXTRA+=(--add-binary build-extra/libfribidi.dylib:.)
    echo "FriBiDi for Khmer shaping: $FB" >&2
  elif [[ "${LEXI_RELEASE:-0}" == "1" ]]; then
    echo "FAIL: no libfribidi found (brew install fribidi, or LEXI_FRIBIDI=<path>) — Khmer would render broken" >&2; exit 1
  else
    echo "warning: no libfribidi — this sidecar draws Khmer labels/reports unshaped" >&2
  fi
fi
ARGS=(--noconfirm --clean --onefile --name lexi-engine --collect-all pypdfium2 --collect-submodules qrcode
      --collect-all pillow_heif --collect-all rawpy --collect-all onnxruntime --collect-all rdflib --copy-metadata rdflib --collect-submodules pymarc --hidden-import pikepdf._core --collect-submodules lexi_engine --add-data lexi_engine/fonts:lexi_engine/fonts --exclude-module tkinter --paths .)
if [[ "$EDITION" == "core" ]]; then
  ARGS+=(--exclude-module trimesh --exclude-module skimage --exclude-module pycolmap
         --exclude-module fast_simplification --exclude-module networkx --exclude-module scipy)
else
  ARGS+=(--collect-submodules skimage.measure --collect-all pycolmap --collect-all trimesh)
fi
python3 -m PyInstaller "${ARGS[@]}" "${EXTRA[@]+"${EXTRA[@]}"}" entry.py
# the frozen engine must report Khmer shaping on macOS when FriBiDi was bundled
if [[ "$(uname)" == "Darwin" && ${#EXTRA[@]} -gt 0 ]]; then
  echo '{"id":1,"method":"engine.info","params":{}}' | LEXI_SECRETS_DIR="$(mktemp -d)" "dist/lexi-engine" serve 2>/dev/null | grep -q '"khmer_shaping": true' \
    || { echo "FAIL: the frozen engine has no Khmer shaping (FriBiDi not loaded)" >&2; exit 1; }
fi
if [[ "${LEXI_ALLOW_GPL_HEIF:-0}" != "1" ]] && strings "dist/lexi-engine" 2>/dev/null | grep -q "libx265"; then
  echo "FAIL: libx265 (GPL) is inside dist/lexi-engine" >&2; exit 1
fi
TRIPLE="$(rustc -vV | sed -n 's/host: //p')"
EXT=""; [[ "$TRIPLE" == *windows* ]] && EXT=".exe"
mkdir -p "$ROOT/app/src-tauri/binaries"
cp "dist/lexi-engine$EXT" "$ROOT/app/src-tauri/binaries/lexi-engine-$TRIPLE$EXT"
echo "$EDITION sidecar -> app/src-tauri/binaries/lexi-engine-$TRIPLE$EXT ($(du -h "dist/lexi-engine$EXT" | cut -f1))"

#!/usr/bin/env bash
# Dev on a Mac without Homebrew: run the desktop app (default) or the engine tests from source.
#   ./scripts/dev-mac.sh            # desktop app (tauri dev), engine from engine/.venv
#   ./scripts/dev-mac.sh test [...] # engine test suite (extra args go to pytest)
# Expects: engine/.venv (Python 3.11+, `uv pip install -e "engine[dev]"`) and Tesseract + FriBiDi
# from conda-forge in ~/.local/share/lexi-tesseract (or set LEXI_TESS_ENV). FriBiDi is what gives
# Pillow its Khmer shaping (raqm) on macOS; without it labels, reports and test fixtures draw broken Khmer.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV="${LEXI_TESS_ENV:-$HOME/.local/share/lexi-tesseract}"
PY="$ROOT/engine/.venv/bin/python"

[[ -x "$PY" ]] || { echo "missing $PY — create the venv first (CLAUDE.md §3)"; exit 1; }
if [[ -x "$ENV/bin/tesseract" ]]; then
  export PATH="$ENV/bin:$PATH" LEXI_TESSERACT="$ENV/bin/tesseract" DYLD_FALLBACK_LIBRARY_PATH="$ENV/lib"
else
  echo "warning: no Tesseract in $ENV — OCR will not work"
fi
# the macOS Object Capture helper, once built (scripts/build-objcap.sh / swift build in native/objcap)
OBJCAP="$ROOT/native/objcap/.build/release/lexi-objcap"
[[ -x "$OBJCAP" && -z "${LEXI_OBJCAP:-}" ]] && export LEXI_OBJCAP="$OBJCAP"
"$PY" -c 'from PIL import features; import sys; sys.exit(0 if features.check("raqm") else 1)' \
  || echo "warning: Pillow has no Khmer shaping (raqm/FriBiDi missing) — Khmer text will render broken"

case "${1:-app}" in
  test)
    shift || true
    cd "$ROOT/engine"
    # the committed fixtures (drawn on Linux with Khmer OS Siemreap): images drawn here use the bundled
    # Noto Sans Khmer, whose curled test page bends too little for the dewarp threshold, and a stale
    # /tmp/lexi-fixtures may hold images drawn without Khmer shaping. LEXI_FIXTURES=… to draw your own.
    export LEXI_FIXTURES="${LEXI_FIXTURES:-$ROOT/engine/fixtures}"
    export LEXI_FIXTURES_3D="${LEXI_FIXTURES_3D:-$ROOT/engine/.pytest_cache/fixtures-3d}"
    exec "$PY" -m pytest tests/ -q "$@"
    ;;
  app)
    cd "$ROOT/app"
    # absolute paths: tauri dev runs the app inside src-tauri/
    export LEXI_ENGINE_CMD="$PY -m lexi_engine serve" LEXI_ENGINE_CWD="$ROOT/engine"
    exec npm run tauri dev
    ;;
  *) echo "usage: $0 [app|test [pytest args]]"; exit 2 ;;
esac

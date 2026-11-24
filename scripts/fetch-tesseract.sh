#!/usr/bin/env bash
# macOS: stage a relocatable Tesseract + Khmer/English models into app/src-tauri/resources/tesseract
# Linux: not needed for .deb (depends on tesseract-ocr + tesseract-ocr-khm); run with --models-only
#        if you want the models bundled anyway (e.g. AppImage with system tesseract).
#   ./scripts/fetch-tesseract.sh [fast|standard|best] [--models-only]
set -euo pipefail
VARIANT="${1:-best}"; MODELS_ONLY="${2:-}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/app/src-tauri/resources/tesseract"
case "$VARIANT" in fast) REPO=tessdata_fast;; standard) REPO=tessdata;; best) REPO=tessdata_best;; *) echo "variant?"; exit 2;; esac
rm -rf "$OUT/bin" "$OUT/tessdata"; mkdir -p "$OUT/tessdata"

if [[ "$(uname)" == "Darwin" && "$MODELS_ONLY" != "--models-only" ]]; then
  command -v brew >/dev/null || { echo "Homebrew required"; exit 1; }
  brew list tesseract >/dev/null 2>&1 || brew install tesseract
  brew list dylibbundler >/dev/null 2>&1 || brew install dylibbundler
  P="$(brew --prefix)"
  mkdir -p "$OUT/bin/libs"
  cp "$P/bin/tesseract" "$OUT/bin/tesseract"; chmod u+w "$OUT/bin/tesseract"
  # rewrite dylib paths so the binary runs from inside the .app bundle
  dylibbundler -cd -of -b -x "$OUT/bin/tesseract" -d "$OUT/bin/libs" -p @executable_path/libs/
  SYS_TESSDATA="$P/share/tessdata"
else
  SYS_TESSDATA="$(tesseract --list-langs 2>/dev/null | head -1 | cut -d'"' -f2)"
fi

cp -R "$SYS_TESSDATA/configs" "$OUT/tessdata/configs"
[[ -d "$SYS_TESSDATA/tessconfigs" ]] && cp -R "$SYS_TESSDATA/tessconfigs" "$OUT/tessdata/tessconfigs"
cp "$SYS_TESSDATA/pdf.ttf" "$OUT/tessdata/" 2>/dev/null || echo "warning: pdf.ttf not found — searchable PDF output needs it"
for lang in khm eng; do
  curl -fL --retry 3 -o "$OUT/tessdata/$lang.traineddata" "https://github.com/tesseract-ocr/$REPO/raw/main/$lang.traineddata"
done
curl -fL --retry 3 -o "$OUT/tessdata/osd.traineddata" "https://github.com/tesseract-ocr/tessdata/raw/main/osd.traineddata"

BIN="$OUT/bin/tesseract"; [[ -x "$BIN" ]] || BIN=tesseract
"$BIN" --list-langs --tessdata-dir "$OUT/tessdata"
echo "Staged Tesseract ($VARIANT models) -> $OUT"

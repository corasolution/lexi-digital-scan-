#!/usr/bin/env bash
# Build pillow-heif against a DECODE-ONLY libheif (libde265 only, no x265 / x264 / AOM / plugins).
#
# Why: the pillow-heif PyPI wheels link libx265 (GPL-2.0+, an HEVC *encoder*) as a hard
# dependency, so it ends up inside the frozen engine. The app only decodes HEIC. libheif and
# libde265 are LGPL-3.0: we ship them as separate shared libraries (replaceable), which is fine
# for closed-source distribution.
#
# Usage (inside the CLEAN build venv, before scripts/build-engine.sh):
#   ./scripts/build-heif-decoder.sh            # Linux / macOS
# Needs: cmake >= 3.16, a C++17 compiler, git, pkg-config.
# Windows: see scripts/build-heif-decoder.ps1 (same cmake options with MSVC).
set -euo pipefail

LIBHEIF_TAG="${LIBHEIF_TAG:-v1.23.6}"
LIBDE265_TAG="${LIBDE265_TAG:-v1.1.3}"
PILLOW_HEIF_VERSION="${PILLOW_HEIF_VERSION:-1.8.1}"
WORK="${WORK:-$(pwd)/.heif-build}"
PREFIX="$WORK/prefix"
PY="${PYTHON:-python3}"
# libheif must find OUR libde265 (an older system libde265 lacks de265_get_security_limits)
if [[ "$(uname)" == "Darwin" ]]; then RP='@loader_path'; else RP='$ORIGIN'; fi

mkdir -p "$WORK" && cd "$WORK"
[ -d libde265 ] || git clone -q --depth 1 -b "$LIBDE265_TAG" https://github.com/strukturag/libde265
[ -d libheif ]  || git clone -q --depth 1 -b "$LIBHEIF_TAG"  https://github.com/strukturag/libheif

cmake -S libde265 -B build-de265 -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" \
  -DCMAKE_INSTALL_LIBDIR=lib -DENABLE_SDL=OFF -DENABLE_DECODER=OFF -DENABLE_ENCODER=OFF -DBUILD_SHARED_LIBS=ON
cmake --build build-de265 && cmake --install build-de265

# Every encoder and every optional codec OFF; plugin loading OFF so a system x265 plugin can never be picked up.
cmake -S libheif -B build-heif -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" \
  -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_PREFIX_PATH="$PREFIX" -DBUILD_SHARED_LIBS=ON \
  -DCMAKE_INSTALL_RPATH="$RP" -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON \
  -DENABLE_PLUGIN_LOADING=OFF -DWITH_LIBDE265=ON -DWITH_LIBDE265_PLUGIN=OFF \
  -DWITH_X265=OFF -DWITH_X264=OFF -DWITH_KVAZAAR=OFF -DWITH_UVG266=OFF -DWITH_VVDEC=OFF -DWITH_VVENC=OFF \
  -DWITH_OpenH264_DECODER=OFF -DWITH_DAV1D=OFF -DWITH_AOM_DECODER=OFF -DWITH_AOM_ENCODER=OFF \
  -DWITH_SvtEnc=OFF -DWITH_RAV1E=OFF -DWITH_JPEG_DECODER=OFF -DWITH_JPEG_ENCODER=OFF \
  -DWITH_OpenJPEG_DECODER=OFF -DWITH_OpenJPEG_ENCODER=OFF -DWITH_OPENJPH_ENCODER=OFF -DWITH_FFMPEG_DECODER=OFF \
  -DWITH_LIBSHARPYUV=OFF -DWITH_UNCOMPRESSED_CODEC=OFF -DWITH_EXAMPLES=OFF -DWITH_GDK_PIXBUF=OFF \
  -DBUILD_TESTING=OFF -DWITH_FUZZERS=OFF
cmake --build build-heif && cmake --install build-heif

# Build pillow-heif from source against it (rpath so the frozen engine finds the libs next to the module).
export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig"
export LDFLAGS="-L$PREFIX/lib -Wl,-rpath,$PREFIX/lib ${LDFLAGS:-}"
export CFLAGS="-I$PREFIX/include ${CFLAGS:-}"
"$PY" -m pip uninstall -y pillow-heif >/dev/null 2>&1 || true
"$PY" -m pip install --no-binary pillow-heif --no-build-isolation --no-cache-dir "pillow-heif==$PILLOW_HEIF_VERSION" 2>/dev/null \
  || "$PY" -m pip install --no-binary pillow-heif --no-cache-dir "pillow-heif==$PILLOW_HEIF_VERSION"

# Fail the build if an encoder (x265 or anything else) is present.
"$PY" - <<'EOF'
import pillow_heif, sys
info = pillow_heif.libheif_info()
enc = {k: v for k, v in info.get("encoders", {}).items() if k != "mask"}
print("libheif", info["libheif"], "decoders:", info["decoders"], "encoders:", enc or "none")
if enc or "x265" in str(info):
    sys.exit("FAIL: an encoder is linked into libheif — not decode-only")
if not any("de265" in v for v in info["decoders"].values()):
    sys.exit("FAIL: libde265 decoder missing — HEIC would not open")
EOF
echo "OK: decode-only pillow-heif installed (libs in $PREFIX/lib)"

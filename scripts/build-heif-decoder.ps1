# Windows: build pillow-heif against a DECODE-ONLY libheif (libde265 only, no x265/encoders/plugins).
# Same reason and options as build-heif-decoder.sh. Run in the CLEAN build venv from a
# "x64 Native Tools Command Prompt for VS 2022" PowerShell (cl.exe, cmake, ninja, git on PATH).
#   .\scripts\build-heif-decoder.ps1
# WRITTEN, NOT RUN (no Windows machine in the build workspace): verify on the Windows build PC.
param(
  [string]$LibheifTag = "v1.23.6",
  [string]$Libde265Tag = "v1.1.3",
  [string]$PillowHeifVersion = "1.8.1",
  [string]$Work = "$PWD\.heif-build"
)
$ErrorActionPreference = "Stop"
$Prefix = "$Work\prefix"
New-Item -ItemType Directory -Force $Work | Out-Null
Set-Location $Work
if (-not (Test-Path libde265)) { git clone -q --depth 1 -b $Libde265Tag https://github.com/strukturag/libde265 }
if (-not (Test-Path libheif))  { git clone -q --depth 1 -b $LibheifTag  https://github.com/strukturag/libheif }

cmake -S libde265 -B build-de265 -G Ninja -DCMAKE_BUILD_TYPE=Release "-DCMAKE_INSTALL_PREFIX=$Prefix" `
  -DENABLE_SDL=OFF -DENABLE_DECODER=OFF -DENABLE_ENCODER=OFF -DBUILD_SHARED_LIBS=ON
cmake --build build-de265; cmake --install build-de265

$off = "X265 X264 KVAZAAR UVG266 VVDEC VVENC OpenH264_DECODER DAV1D AOM_DECODER AOM_ENCODER SvtEnc RAV1E " +
       "JPEG_DECODER JPEG_ENCODER OpenJPEG_DECODER OpenJPEG_ENCODER OPENJPH_ENCODER FFMPEG_DECODER " +
       "LIBSHARPYUV UNCOMPRESSED_CODEC EXAMPLES GDK_PIXBUF FUZZERS"
$flags = $off.Split(" ") | ForEach-Object { "-DWITH_$_=OFF" }
cmake -S libheif -B build-heif -G Ninja -DCMAKE_BUILD_TYPE=Release "-DCMAKE_INSTALL_PREFIX=$Prefix" "-DCMAKE_PREFIX_PATH=$Prefix" `
  -DBUILD_SHARED_LIBS=ON -DENABLE_PLUGIN_LOADING=OFF -DWITH_LIBDE265=ON -DWITH_LIBDE265_PLUGIN=OFF -DBUILD_TESTING=OFF @flags
cmake --build build-heif; cmake --install build-heif

# pillow-heif's setup.py reads INCLUDE / LIB; the DLLs must sit next to the .pyd (Windows has no rpath)
$env:INCLUDE = "$Prefix\include;$env:INCLUDE"
$env:LIB = "$Prefix\lib;$env:LIB"
python -m pip uninstall -y pillow-heif 2>$null
python -m pip install --no-binary pillow-heif --no-cache-dir "pillow-heif==$PillowHeifVersion"
$site = python -c "import pillow_heif,os;print(os.path.dirname(os.path.dirname(pillow_heif.__file__)))"
Copy-Item "$Prefix\bin\*.dll" $site -Force   # heif.dll + libde265.dll (names vary by toolchain)

python -c "import pillow_heif,sys; i=pillow_heif.libheif_info(); e={k for k in i.get('encoders',{}) if k!='mask'}; print(i); sys.exit('FAIL: encoders linked' if e else 0)"
if ($LASTEXITCODE -ne 0) { throw "not decode-only" }
Write-Host "OK: decode-only pillow-heif installed"

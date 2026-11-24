# Windows: build the lexi-engine sidecar. Run in a CLEAN venv (Python 3.11+, Rust installed).
#   .\scripts\build-engine.ps1 -Edition core   # photos, books, maps, PDFs
#   .\scripts\build-engine.ps1 -Edition 3d     # + 3D objects / photogrammetry (default)
param([ValidateSet("core","3d")] [string]$Edition = "3d")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location "$Root\engine"
python -m pip install -q -r requirements.txt pyinstaller
# Licence guard: PyPI pillow-heif wheels link libx265 (GPL). Use scripts\build-heif-decoder.ps1 first.
if ($env:LEXI_ALLOW_GPL_HEIF -ne "1") {
  python -c "import pillow_heif,sys; e={k for k in pillow_heif.libheif_info().get('encoders',{}) if k!='mask'}; sys.exit('pillow-heif links encoders %s (x265 is GPL): run scripts/build-heif-decoder.ps1 first' % sorted(e) if e else 0)"
  if ($LASTEXITCODE -ne 0) { throw "pillow-heif licence guard failed" }
}
$args = @("--noconfirm","--clean","--onefile","--name","lexi-engine","--collect-all","pypdfium2","--collect-submodules","qrcode",
          "--collect-all","pillow_heif","--collect-all","rawpy","--collect-all","onnxruntime","--collect-all","rdflib","--copy-metadata","rdflib","--collect-submodules","pymarc","--hidden-import","pikepdf._core","--collect-submodules","lexi_engine","--add-data","lexi_engine/fonts:lexi_engine/fonts","--exclude-module","tkinter","--paths",".")
if ($Edition -eq "core") {
  $args += @("--exclude-module","trimesh","--exclude-module","skimage","--exclude-module","pycolmap",
             "--exclude-module","fast_simplification","--exclude-module","networkx","--exclude-module","scipy")
} else {
  $args += @("--collect-submodules","skimage.measure","--collect-all","pycolmap","--collect-all","trimesh")
}
# Licence key built into the sidecar (see build-engine.sh). Unset = Free only; LEXI_RELEASE=1 refuses the test key.
$testPub = python -c "import sys; sys.path.insert(0,'tests'); from licence_test_key import TEST_PUBLIC; print(TEST_PUBLIC)"
if ($env:LEXI_RELEASE -eq "1" -and (-not $env:LEXI_LICENCE_PUBKEY -or $env:LEXI_LICENCE_PUBKEY -eq $testPub)) {
  Write-Error "release build needs Lexi Core's licence public key in LEXI_LICENCE_PUBKEY (not the test key)"; exit 1
}
Set-Content -Encoding UTF8 lexi_engine/_licence_key.py "# written by scripts/build-engine.ps1 — do not edit`nPUBKEY = `"$($env:LEXI_LICENCE_PUBKEY)`""
try { python -m PyInstaller @args entry.py } finally { Remove-Item -ErrorAction SilentlyContinue lexi_engine/_licence_key.py }
if ($env:LEXI_ALLOW_GPL_HEIF -ne "1" -and (Select-String -Path "dist\lexi-engine.exe" -Pattern "libx265" -SimpleMatch -Quiet)) {
  throw "libx265 (GPL) is inside dist\lexi-engine.exe"
}
$Triple = (rustc -vV | Select-String "host:").ToString().Split(" ")[1]
New-Item -ItemType Directory -Force "$Root\app\src-tauri\binaries" | Out-Null
Copy-Item "dist\lexi-engine.exe" "$Root\app\src-tauri\binaries\lexi-engine-$Triple.exe" -Force
Write-Host "$Edition sidecar -> app\src-tauri\binaries\lexi-engine-$Triple.exe"

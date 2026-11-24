# Windows: stage a portable Tesseract + Khmer/English models into app\src-tauri\resources\tesseract
# Prereq (once):  winget install UB-Mannheim.TesseractOCR
param(
  [string]$TesseractDir = "C:\Program Files\Tesseract-OCR",
  [ValidateSet("fast","standard","best")] [string]$Variant = "best"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Out  = "$Root\app\src-tauri\resources\tesseract"
if (!(Test-Path "$TesseractDir\tesseract.exe")) { throw "tesseract.exe not found in $TesseractDir — install UB-Mannheim.TesseractOCR first" }

Remove-Item -Recurse -Force "$Out\bin","$Out\tessdata" -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$Out\bin","$Out\tessdata" | Out-Null
Copy-Item "$TesseractDir\tesseract.exe" "$Out\bin\"
Copy-Item "$TesseractDir\*.dll" "$Out\bin\"                       # all runtime DLLs sit next to the exe
Copy-Item -Recurse "$TesseractDir\tessdata\configs" "$Out\tessdata\configs"
if (Test-Path "$TesseractDir\tessdata\tessconfigs") { Copy-Item -Recurse "$TesseractDir\tessdata\tessconfigs" "$Out\tessdata\tessconfigs" }
Copy-Item "$TesseractDir\tessdata\pdf.ttf" "$Out\tessdata\"

$repo = @{ fast = "tessdata_fast"; standard = "tessdata"; best = "tessdata_best" }[$Variant]
foreach ($lang in "khm","eng") {
  Invoke-WebRequest "https://github.com/tesseract-ocr/$repo/raw/main/$lang.traineddata" -OutFile "$Out\tessdata\$lang.traineddata"
}
Invoke-WebRequest "https://github.com/tesseract-ocr/tessdata/raw/main/osd.traineddata" -OutFile "$Out\tessdata\osd.traineddata"

& "$Out\bin\tesseract.exe" --list-langs --tessdata-dir "$Out\tessdata"
Write-Host "Staged Tesseract ($Variant models) -> $Out"

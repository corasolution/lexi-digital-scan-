# Stage Siegfried (PRONOM format identification) into app\src-tauri\resources\siegfried (Windows release PC).
#   .\scripts\fetch-siegfried.ps1               # windows/amd64
#   .\scripts\fetch-siegfried.ps1 -Version v1.11.9
# Needs git + Go (GOTOOLCHAIN=auto fetches the version Siegfried asks for) and internet. See fetch-siegfried.sh.
param([string]$Version = "v1.11.9", [string]$Arch = "amd64")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Out = Join-Path $Root "app\src-tauri\resources\siegfried"
$Src = Join-Path ([IO.Path]::GetTempPath()) ("sf-" + [guid]::NewGuid())
git clone -q --depth 1 --branch $Version https://github.com/richardlehane/siegfried (Join-Path $Src "siegfried")
Push-Location (Join-Path $Src "siegfried")
$env:CGO_ENABLED = "0"; $env:GOOS = "windows"; $env:GOARCH = $Arch; $env:GOTOOLCHAIN = "auto"
go build -trimpath -ldflags "-s -w" -o (Join-Path $Src "sf.exe") ./cmd/sf
Pop-Location
Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $Out "sf.exe"), (Join-Path $Out "sf")
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $Out "home")
New-Item -ItemType Directory -Force (Join-Path $Out "home") | Out-Null
Copy-Item (Join-Path $Src "sf.exe") (Join-Path $Out "sf.exe")
Copy-Item (Join-Path $Src "siegfried\cmd\roy\data\default.sig") (Join-Path $Out "home\default.sig")
Copy-Item (Join-Path $Src "siegfried\LICENSE.txt") (Join-Path $Out "LICENSE-siegfried.txt")
"$Version windows/$Arch (built from source, $(Get-Date -Format yyyy-MM-dd))" | Set-Content (Join-Path $Out "VERSION")
Get-FileHash (Join-Path $Out "sf.exe"), (Join-Path $Out "home\default.sig") -Algorithm SHA256 | Format-Table -AutoSize
& (Join-Path $Out "sf.exe") -home (Join-Path $Out "home") -version
Remove-Item -Recurse -Force $Src
Write-Host "Staged Siegfried $Version (windows/$Arch) -> $Out"

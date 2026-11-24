# Bundled Siegfried (PRONOM format identification)

Staged by `scripts/fetch-siegfried.sh` (macOS/Linux) or `scripts/fetch-siegfried.ps1` (Windows) on the
release machine, before `npm run tauri build`:

```
sf (or sf.exe)          the Siegfried binary, built from the pinned tag (Apache-2.0)
home/default.sig        the PRONOM signature file from the same tag (PRONOM data, The National Archives)
LICENSE-siegfried.txt   Siegfried's licence
VERSION                 tag, target and build date
```

The app passes `LEXI_SF` (the binary) and `LEXI_SF_HOME` (`home/`) to the engine. Without these
files the app still works: formats are identified by a built-in signature check, with no PRONOM ID.
The binary and signature file are not committed (see `.gitignore`); only this README is.

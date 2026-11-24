Tauri bundles `lexi-engine-<target-triple>[.exe]` from here (externalBin).
Create it with `scripts/build-engine.sh` (macOS/Linux) or `scripts/build-engine.ps1` (Windows).
It must exist even for `tauri dev`; set LEXI_ENGINE_CMD to run the engine from source instead.

; Lexi Digital Scan — NSIS installer hooks (Tauri v2: bundle.windows.nsis.installerHooks)
; Phone-as-camera: the engine listens on TCP 8790 (basic page) and 8791 (HTTPS live camera) on the LOCAL network. Allow it for
; Private networks only (never Public / Domain), scoped to the engine executable.
; UNTESTED in the build workspace (Linux) — verify on Windows 10/11.

!macro NSIS_HOOK_POSTINSTALL
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="Lexi Digital Scan phone camera"'
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="Lexi Digital Scan phone camera" dir=in action=allow protocol=TCP localport=8790-8791 profile=private program="$INSTDIR\lexi-engine.exe" description="Receive scans from a phone on the same Wi-Fi"'
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="Lexi Digital Scan phone camera"'
!macroend

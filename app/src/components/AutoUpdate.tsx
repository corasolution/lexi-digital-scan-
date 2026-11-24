// Automatic updates (Settings → Updates: automatic / notify only / off; admin).
// A station paired with a Lexi Hub gets them from the hub first (PCs without internet), else from R2
// (Rust `updates.rs`; the release's signature is checked either way).
// Checks 1 minute after start and every 6 hours, downloads quietly, and never interrupts work:
// the new version is installed when the app is closed, or when staff press "Restart now" — which is
// only offered while no item or scan screen is open and the processing queue is empty.
import { useEffect, useRef, useState } from "react";
import { isTauri } from "../lib/engine";
import { tr } from "../i18n";
import { Button } from "./ui";

export type UpdatePolicy = "auto" | "notify" | "off";
const SIX_HOURS = 6 * 3600 * 1000;

export function AutoUpdate({ policy, busy }: { policy: UpdatePolicy; busy: boolean }) {
  const upd = useRef<{ version: string; source: string } | null>(null);
  const [state, setState] = useState<{ phase: "idle" | "found" | "downloading" | "ready" | "installing"; version?: string; pct?: number; source?: string }>({ phase: "idle" });
  const [hidden, setHidden] = useState(false);
  const invoke = async <T,>(cmd: string): Promise<T> => (await import("@tauri-apps/api/core")).invoke<T>(cmd);

  useEffect(() => {
    if (!isTauri || policy === "off") return;
    let stop = false;
    const run = async () => {
      if (stop || upd.current) return;
      try {
        const u = await invoke<{ version: string; source: string } | null>("update_check");
        if (!u || stop) return;
        upd.current = u;
        setState({ phase: "found", version: u.version, source: u.source });
        if (policy === "auto") await download();
      } catch {
        /* offline or updates not set up: try again later, quietly */
      }
    };
    const first = window.setTimeout(run, 60_000);
    const every = window.setInterval(run, SIX_HOURS);
    return () => { stop = true; window.clearTimeout(first); window.clearInterval(every); };
  }, [policy]);

  // a downloaded update is installed when the window closes (Windows: the installer runs quietly)
  useEffect(() => {
    if (!isTauri || state.phase !== "ready") return;
    let off: (() => void) | undefined;
    void (async () => {
      const { getCurrentWindow } = await import("@tauri-apps/api/window");
      const w = getCurrentWindow();
      off = await w.onCloseRequested(async (ev) => {
        if (!upd.current) return;
        ev.preventDefault();
        try { await invoke("update_install"); } finally { upd.current = null; await w.destroy(); }
      });
    })();
    return () => off?.();
  }, [state.phase]);

  const download = async () => {
    if (!upd.current) return;
    setState((s) => ({ ...s, phase: "downloading", pct: 0 }));
    const { listen } = await import("@tauri-apps/api/event");
    const unlisten = await listen<{ got: number; total: number | null }>("update://progress", (ev) =>
      setState((s) => ({ ...s, pct: ev.payload.total ? Math.round((ev.payload.got / ev.payload.total) * 100) : undefined })));
    try {
      await invoke("update_download");
      setState((s) => ({ ...s, phase: "ready" }));
    } catch {
      upd.current = null;
      setState({ phase: "idle" });          // try again at the next check
    } finally {
      unlisten();
    }
  };

  const restart = async () => {
    if (!upd.current) return;
    setState((s) => ({ ...s, phase: "installing" }));
    const { relaunch } = await import("@tauri-apps/plugin-process");
    await invoke("update_install");
    upd.current = null;
    await relaunch();
  };

  if (hidden || state.phase === "idle") return null;
  return (
    <div role="status" className="fixed right-5 bottom-5 z-50 flex max-w-[360px] flex-col gap-2 rounded-xl border border-line bg-white p-4 text-[13px] shadow-lg">
      <span className="font-semibold">{tr("Lexi Digital Scan {v0} is available", { v0: state.version ?? "" })}</span>
      {state.source === "hub" && <span className="text-xs text-muted">{tr("From the Lexi Hub — no internet needed")}</span>}
      {state.phase === "found" && (
        <div className="flex gap-2">
          <Button className="!h-8" onClick={() => void download()}>{tr("Download")}</Button>
          <Button variant="ghost" className="!h-8" onClick={() => setHidden(true)}>{tr("Later")}</Button>
        </div>
      )}
      {state.phase === "downloading" && <span className="text-muted">{tr("Downloading in the background…")}{state.pct != null ? ` ${state.pct}%` : ""}</span>}
      {state.phase === "ready" && (
        <>
          <span className="text-muted">{tr("It installs when you close the app. Nothing you are working on is interrupted.")}</span>
          <div className="flex gap-2">
            <Button className="!h-8" disabled={busy} onClick={() => void restart()}>{tr("Restart now")}</Button>
            <Button variant="ghost" className="!h-8" onClick={() => setHidden(true)}>{tr("Later")}</Button>
          </div>
          {busy && <span className="text-xs text-muted">{tr("Restart is possible once the queue is empty and no item is open.")}</span>}
        </>
      )}
      {state.phase === "installing" && <span>{tr("Installing…")}</span>}
    </div>
  );
}

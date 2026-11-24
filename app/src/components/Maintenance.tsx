import { tr } from "../i18n";
import { trMsg } from "../i18n/messages";
import { useEffect, useState } from "react";
import { Button } from "./ui";
import { call, isTauri } from "../lib/engine";

/** Settings → About: app updates (signed, Tauri updater) and opt-in crash reports. */
export function Maintenance({ admin }: { admin: boolean }) {
  const [upd, setUpd] = useState<{ state: "idle" | "checking" | "none" | "found" | "installing" | "error"; version?: string; notes?: string; err?: string; pct?: number; source?: string }>({ state: "idle" });
  const [crash, setCrash] = useState<any>(null);
  const [reports, setReports] = useState<any[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const load = async () => { setCrash(await call("crash.settings")); setReports(await call("crash.list")); };
  useEffect(() => { void load(); }, []);

  // the same hub-first check as AutoUpdate (Rust updates.rs): a station paired with a hub needs no internet
  const invoke = async <T,>(cmd: string): Promise<T> => (await import("@tauri-apps/api/core")).invoke<T>(cmd);
  const check = async () => {
    setUpd({ state: "checking" });
    try {
      const u = await invoke<{ version: string; notes?: string; source: string } | null>("update_check");
      setUpd(u ? { state: "found", version: u.version, notes: u.notes ?? "", source: u.source } : { state: "none" });
    } catch (e: any) { setUpd({ state: "error", err: String(e?.message ?? e) }); }
  };
  const install = async () => {
    try {
      const { relaunch } = await import("@tauri-apps/plugin-process");
      const { listen } = await import("@tauri-apps/api/event");
      setUpd((x) => ({ ...x, state: "installing", pct: 0 }));
      const off = await listen<{ got: number; total: number | null }>("update://progress", (ev) =>
        setUpd((x) => ({ ...x, pct: ev.payload.total ? Math.round((ev.payload.got / ev.payload.total) * 100) : undefined })));
      try { await invoke("update_download"); } finally { off(); }
      await invoke("update_install");
      await relaunch();
    } catch (e: any) { setUpd({ state: "error", err: String(e?.message ?? e) }); }
  };

  return (
    <div className="flex flex-col gap-4 text-sm">
      <div className="flex flex-col gap-2">
        <span className="font-semibold">{tr("Updates")}</span>
        {!isTauri ? <span className="text-muted">{tr("Updates are checked in the desktop app.")}</span> : (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" disabled={upd.state === "checking" || upd.state === "installing"} onClick={check}>{upd.state === "checking" ? tr("Checking…") : tr("Check for updates")}</Button>
            {upd.state === "none" && <span className="text-ok">{tr("This is the latest version.")}</span>}
            {upd.state === "found" && <><span>{tr("Version {v0} is available.", { v0: upd.version! })}</span><Button onClick={install}>{tr("Install and restart")}</Button></>}
            {upd.state === "installing" && <span>{tr("Downloading…")}{upd.pct != null ? ` ${upd.pct}%` : ""}</span>}
            {upd.state === "error" && <span className="text-bad">{/pubkey|signature|REPLACE_WITH/i.test(upd.err ?? "") ? tr("Updates are not set up for this build yet.") : trMsg(upd.err ?? "")}</span>}
          </div>
        )}
        {upd.source === "hub" && <span className="text-xs text-muted">{tr("From the Lexi Hub — no internet needed")}</span>}
        {upd.notes && <pre className="m-0 max-h-32 overflow-auto whitespace-pre-wrap rounded-lg bg-[#F7F8FA] p-2 text-xs">{upd.notes}</pre>}
        <span className="text-xs text-muted">{tr("Updates are signed by Lexi Core; an update that is not signed with Lexi Core's key is refused.")}</span>
      </div>
      {crash && (
        <div className="flex flex-col gap-2 border-t border-line pt-3">
          <label className="flex items-center gap-2 font-semibold">
            <input type="checkbox" className="h-[18px] w-[18px]" checked={crash.enabled} disabled={!admin}
              onChange={async (e) => { setCrash(await call("crash.settings", { enabled: e.target.checked })); if (e.target.checked) { const r = await call<any>("crash.send"); setMsg(tr("{v0} report(s) sent", { v0: r.sent })); void load(); } }} />
            {tr("Send crash reports to Lexi Core")}
          </label>
          <span className="text-xs text-muted">{tr("Only when something breaks because of a bug. A report holds the app version, the system, the error and where in Lexi's code it happened — never item data, file names, metadata, images or passwords. You can read each one below before it is sent.")}</span>
          <span className="text-xs">{tr("{v0} report(s) waiting on this computer", { v0: reports.length })}</span>
          {reports.slice(-10).map((r) => (
            <div key={r.file} className="rounded-lg border border-line p-2 text-xs">
              <button className="w-full text-left" onClick={() => setOpen(open === r.file ? null : r.file)}>{r.at ?? r.at_unix} · {r.kind} · <b>{r.exception}</b> {r.method ? `· ${r.method}` : ""}</button>
              {open === r.file && <pre className="m-0 mt-2 max-h-48 overflow-auto whitespace-pre-wrap">{JSON.stringify(r, null, 1)}</pre>}
            </div>
          ))}
          {reports.length > 0 && (
            <div className="flex gap-2">
              {crash.enabled && <Button variant="secondary" className="!h-9" onClick={async () => { const r = await call<any>("crash.send"); setMsg(r.error ? trMsg(r.error) : tr("{v0} report(s) sent", { v0: r.sent })); void load(); }}>{tr("Send now")}</Button>}
              <Button variant="ghost" className="!h-9" onClick={async () => { await call("crash.clear"); void load(); }}>{tr("Delete all")}</Button>
            </div>
          )}
          {msg && <span role="status" className="text-ok">{msg}</span>}
        </div>
      )}
    </div>
  );
}

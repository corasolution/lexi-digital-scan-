import { AutoUpdate } from "./components/AutoUpdate";
import { tr, roleLabel } from "./i18n";
import { trMsg } from "./i18n/messages";
import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "./components/ui";
import { call, hubMode, loadSettings, onEngineEvent, openArchive, type Settings } from "./lib/engine";
import Library from "./screens/Library";
import Scan from "./screens/Scan";
import ItemScreen from "./screens/Item";
import ExportScreen from "./screens/Export";
import SettingsScreen from "./screens/Settings";
import Queue from "./screens/Queue";
import Review from "./screens/Review";
import Stats from "./screens/Stats";
import Arrangement from "./screens/Arrangement";
import Authorities from "./screens/Authorities";
import { LanguageSwitch, Login, type Actor } from "./components/Governance";
import { CaptureOnlyBanner, useHubState } from "./components/HubOffline";

export type Route =
  | { name: "library" }
  | { name: "scan"; itemId?: string }
  | { name: "item"; itemId: string }
  | { name: "export"; ids?: string[] }
  | { name: "queue" }
  | { name: "review" }
  | { name: "stats" }
  | { name: "arrangement" }
  | { name: "authorities" }
  | { name: "settings" };

export interface Job { id: number; done: number; total: number; msg: string }

export default function App() {
  const [route, setRoute] = useState<Route>({ name: "library" });
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [takeOver, setTakeOver] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [info, setInfo] = useState<any>(null);
  const [ready, setReady] = useState(false);
  const [activeJobs, setActiveJobs] = useState(0);
  const [me, setMe] = useState<Actor | null>(null);
  const [managed, setManaged] = useState(false);
  const [toReview, setToReview] = useState(0);
  const [fixityFail, setFixityFail] = useState<string[]>([]);
  const hub = useHubState();
  const hubRefresh = hub.refresh;
  const offline = hubMode && !hub.online;
  // back online after starting in capture-only mode: open the hub's archive properly
  const wasOffline = useRef(false);
  useEffect(() => {
    if (offline) wasOffline.current = true;
    else if (wasOffline.current) { wasOffline.current = false; void boot(); }
  }, [offline]);
  const refreshAuth = useCallback(async () => {
    const w = await call<{ me: Actor | null; managed: boolean }>("session.whoami");
    setMe(w.me);
    setManaged(w.managed);
  }, []);

  const boot = useCallback(async (force = false) => {
    try {
      const s = await loadSettings();
      setSettings(s);
      const opened = s.archiveRoot ? await openArchive(s.archiveRoot, force) : null;
      setInfo(await call("engine.info"));
      // a hub station whose hub can't be reached opens in capture-only mode (operators sign in on the hub)
      if (s.archiveRoot && !opened?.offline) await refreshAuth();
      hubRefresh();
      setError(null);
      setReady(true); // screens query the catalog, so render them only once the archive is open
    } catch (e: any) {
      setError(String(e?.message ?? e));
    }
  }, []);

  // Dev-only hook for screenshots / manual testing: window.__ldsGo({name: "item", itemId})
  useEffect(() => {
    if (import.meta.env.DEV) (window as any).__ldsGo = setRoute;
  }, []);

  useEffect(() => {
    void boot();
    return onEngineEvent((ev) => {
      if (ev.event === "progress") {
        const d = ev.data;
        setJob(d.done >= d.total ? null : { id: d.job, done: d.done, total: d.total, msg: d.msg });
      }
      if (ev.event === "engine.exit") setError(tr("The processing engine stopped. Restart the app."));
      if (ev.event === "job.update" && ev.data.status !== "running") refreshJobs();
      if (ev.event === "licence.update") call("engine.info").then(setInfo).catch(() => {});   // Pro features appear at once
    });
  }, [boot]);

  // overnight AI checks: collect results that are ready (at start, then every 30 minutes)
  useEffect(() => {
    if (!ready || !info?.ai_enabled) return;
    const go = () => void call("ai.batch_poll").catch(() => {});
    go();
    const t = setInterval(go, 30 * 60 * 1000);
    return () => clearInterval(t);
  }, [ready, info?.ai_enabled]);

  // Pro by subscription: renew the licence quietly (the engine asks the service at most once a day)
  useEffect(() => {
    if (!ready || hubMode) return;
    const go = () => void call("account.refresh").catch(() => {});
    go();
    const t = setInterval(go, 12 * 3600 * 1000);
    return () => clearInterval(t);
  }, [ready]);

  const refreshJobs = () => {
    call<any[]>("jobs.list").then((js) => setActiveJobs(js.filter((j) => j.status === "queued" || j.status === "running").length)).catch(() => {});
    call<any[]>("qc.queue", { status: "qc" }).then((r) => setToReview(r.length)).catch(() => {});
    call<any>("fixity.status").then((f) => setFixityFail(f.failed.map((x: any) => x.accession))).catch(() => {});
  };
  useEffect(() => {
    if (!ready) return;
    refreshJobs();
    const t = setInterval(refreshJobs, 5000);
    return () => clearInterval(t);
  }, [ready]);

  const nav = [
    { name: "library", label: tr("Archive library"), icon: Icon.grid },
    { name: "scan", label: tr("Scan station"), icon: Icon.camera },
    { name: "queue", label: tr("Processing queue"), icon: Icon.spark },
    { name: "arrangement", label: tr("Arrangement"), icon: Icon.tree },
    { name: "authorities", label: tr("Authorities"), icon: Icon.search },
    { name: "review", label: tr("Quality control"), icon: Icon.lock },
    { name: "stats", label: tr("Statistics"), icon: Icon.chart },
    { name: "export", label: tr("Export to eLibrary"), icon: Icon.download },
    { name: "settings", label: tr("Settings"), icon: Icon.gear },
  ].filter((n) => n.name !== "stats" || !managed || me?.role === "approver" || me?.role === "admin");
  const fullBleed = route.name === "scan";

  if (ready && managed && !me && !offline) return <Login onIn={(a) => { setMe(a); refreshJobs(); }} />;

  return (
    <div className="flex h-full min-h-0">
      {!fullBleed && (
        <nav aria-label={tr("Main")} className="flex w-[240px] shrink-0 flex-col gap-1 bg-ink px-3.5 py-5 text-[#E7EAF0]">
          <div className="flex items-center gap-2.5 px-2 pb-5">
            <div className="flex h-[34px] w-[34px] items-center justify-center rounded-lg bg-accent">{Icon.logo()}</div>
            <div className="flex flex-col">
              <span className="text-[15px] font-bold">{tr("Lexi Digital Scan")}</span>
              <span className="text-xs text-[#A3ABBA]">{tr("Lexi Core")}</span>
            </div>
          </div>
          {nav.map((n) => {
            const active = route.name === n.name || (n.name === "library" && route.name === "item");
            const off = offline && n.name !== "library" && n.name !== "scan";
            return (
              <button
                key={n.name}
                disabled={off}
                title={off ? tr("Needs the Lexi Hub") : undefined}
                onClick={() => setRoute({ name: n.name } as Route)}
                aria-current={active ? "page" : undefined}
                className={`flex items-center gap-2.5 rounded-lg px-3 py-[11px] text-left text-sm disabled:opacity-40 ${active ? "bg-ink-2 font-semibold text-white" : "text-[#C9CFDA] hover:bg-[#1C212C]"}`}
              >
                {n.icon()}
                {n.label}
                {n.name === "review" && toReview > 0 && <span className="ml-auto rounded-full bg-[#E0A13D] px-2 py-0.5 text-xs text-ink">{toReview}</span>}
                {n.name === "queue" && activeJobs > 0 && <span className="ml-auto rounded-full bg-accent px-2 py-0.5 text-xs text-white">{activeJobs}</span>}
              </button>
            );
          })}
          {managed && me && (
            <div className="mt-auto flex items-center gap-2 rounded-[10px] bg-[#1C212C] p-3 text-xs">
              <div className="flex h-8 w-8 items-center justify-center rounded-full bg-accent font-bold text-white">{me.name.slice(0, 1)}</div>
              <div className="flex min-w-0 flex-col"><span className="truncate font-semibold text-white">{me.name}</span><span className="text-[#A3ABBA]">{roleLabel(me.role)}</span></div>
              <button className="ml-auto text-[#A3ABBA] underline" onClick={async () => { await call("session.logout"); setMe(null); }}>{tr("Switch")}</button>
            </div>
          )}
          <div className={managed && me ? "" : "mt-auto"}><LanguageSwitch compact /></div>
          <div className="flex flex-col gap-1.5 rounded-[10px] bg-[#1C212C] p-3 text-xs text-[#A3ABBA]">
            <span className="font-semibold text-[#E7EAF0]">{tr("Archive")}</span>
            <span className="break-all">{settings?.archiveRoot || tr("not set")}</span>
            <span>
              {tr("OCR:")}{" "}{info?.tesseract_langs?.includes("khm") ? tr("Khmer ✓") : tr("Khmer missing")} · {info?.tesseract_langs?.includes("eng") ? tr("English ✓") : tr("English missing")}
            </span>
          </div>
        </nav>
      )}

      <main className="relative flex min-w-0 flex-1 flex-col overflow-auto">
        {error && (
          <div role="alert" className="m-4 rounded-lg border border-[#F3CFCF] bg-[#FFF7F7] px-4 py-3 text-sm text-[#7E1F1F]">
            {trMsg(error)}{" "}
            <button className="ml-2 underline" onClick={() => void boot()}>{tr("Retry")}</button>
            {/last seen \d+ min ago/.test(error) && (takeOver ? (
              <span className="mt-2 block">{tr("Only take over if the other station is really closed — two stations writing one archive corrupt it.")}{" "}
                <button className="font-semibold underline" onClick={() => { setTakeOver(false); void boot(true); }}>{tr("Yes, take over")}</button>
              </span>
            ) : <button className="ml-3 font-semibold underline" onClick={() => setTakeOver(true)}>{tr("Take over")}</button>)}
          </div>
        )}
        {!ready && !error && <div className="p-8 text-sm text-muted">{tr("Opening archive…")}</div>}
        {ready && offline && !fullBleed && <CaptureOnlyBanner pending={hub.pending} />}
        {fixityFail.length > 0 && (
          <div role="alert" className="m-4 mb-0 rounded-lg border border-[#F3CFCF] bg-[#FFF7F7] px-4 py-3 text-sm text-[#7E1F1F]">
            <b>{tr("Fixity failure:")}</b>{" "}{tr("files of")}{" "}{fixityFail.join(", ")}{" "}{tr("no longer match their checksums. Restore them from backup.")}{" "}<button className="ml-2 underline" onClick={() => setRoute({ name: "settings" })}>{tr("Details")}</button>
          </div>
        )}
        {ready && route.name === "library" && <Library go={setRoute} aiEnabled={!!info?.ai_enabled} offline={offline} />}
        {ready && route.name === "scan" && <Scan go={setRoute} itemId={route.itemId} settings={settings} />}
        {ready && route.name === "item" && <ItemScreen go={setRoute} itemId={route.itemId} settings={settings} aiEnabled={!!info?.ai_enabled} me={me} managed={managed} />}
        {ready && route.name === "review" && <Review go={setRoute} />}
        {ready && route.name === "stats" && <Stats go={setRoute} />}
        {ready && route.name === "arrangement" && <Arrangement go={setRoute} />}
        {ready && route.name === "authorities" && <Authorities settings={settings} />}
        {ready && route.name === "queue" && <Queue go={setRoute} aiEnabled={!!info?.ai_enabled} />}
        {ready && route.name === "export" && <ExportScreen go={setRoute} preselect={route.ids} />}
        {route.name === "settings" && <SettingsScreen settings={settings} onSaved={() => void boot()} me={me} managed={managed} onAuthChanged={() => void refreshAuth()} />}

        {job && (
          <div role="status" className="fixed right-5 bottom-5 z-50 w-80 rounded-xl bg-ink p-4 text-sm text-white shadow-2xl">
            <div className="mb-2 flex justify-between"><span>{job.msg}</span><span>{job.done}/{job.total}</span></div>
            <div className="h-1.5 rounded bg-ink-3"><div className="h-1.5 rounded bg-[#4C7EE0]" style={{ width: `${(100 * job.done) / job.total}%` }} /></div>
          </div>
        )}
      </main>
      <AutoUpdate policy={settings?.updatePolicy ?? "auto"} busy={activeJobs > 0 || route.name === "item" || route.name === "scan"} />
    </div>
  );
}

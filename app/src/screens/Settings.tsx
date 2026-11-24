import LicencePanel from "../components/Licence";
import { tr } from "../i18n";
import { useEffect, useState } from "react";
import { Badge, Button, Field, inputCls } from "../components/ui";
import { ArkSettings, LanguageSwitch, IntegrityPanel, OperatorsAdmin, StoragePanel, type Actor } from "../components/Governance";
import { Maintenance } from "../components/Maintenance";
import { call, hubDisconnect, hubMode, hubPair, isTauri, onEngineEvent, pickFolder, saveSettings, type Settings } from "../lib/engine";
import { trMsg } from "../i18n/messages";

interface Models {
  folder: string | null;
  writable: boolean;
  tesseract: string;
  installed: { lang: string; name: string; variant: string; bytes: number | null }[];
  available: { lang: string; name: string }[];
  variants: string[];
}

function AiCredits() {
  const [c, setC] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { call("ai.credits").then(setC).catch((e) => setErr(String(e?.message ?? e))); }, []);
  if (err) return <p className="m-0 text-[13px] text-bad">{err}</p>;
  if (!c) return null;
  if (c.pro === false) return <p className="m-0 text-[13px]">{tr("AI is part of Lexi Digital Scan Pro (Settings → Licence).")}</p>;
  if (!c.counted) return <p className="m-0 text-[13px]">{tr("Using your own Gemini key — no Lexi credits are counted.")}</p>;
  const pct = c.included ? Math.round(100 * (c.included - c.included_left) / c.included) : 0;
  return (
    <div className="flex flex-col gap-1.5 text-[13px]">
      <span className="text-lg font-bold">{tr("{v0} AI credits left", { v0: Math.floor(c.credits_left ?? 0).toLocaleString() })}</span>
      <span>{tr("This month: {v0} of {v1} included credits used · renews {v2}", { v0: Math.ceil(c.included - c.included_left).toLocaleString(), v1: (c.included ?? 0).toLocaleString(), v2: c.period_end })}</span>
      {c.bought_left > 0 && <span>{tr("Top-up credits: {v0} (valid 12 months)", { v0: Math.floor(c.bought_left).toLocaleString() })}</span>}
      {pct >= 80 && <span className="rounded-lg bg-[#FFF4DB] px-3 py-2 text-[#5A4410]">{tr("{v0}% of this month's credits are used. Ask Lexi Core for a top-up (10,000 credits) if you need more.", { v0: pct })}</span>}
      <span className="text-xs text-muted">{tr("About 3 credits to check one page, about 20 for metadata or a summary. AI photo restoration runs on this PC and is free.")}</span>
    </div>
  );
}

function AiModel() {
  const [st, setSt] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { call("ai.status").then(setSt); }, []);
  if (!st) return null;
  return (
    <div className="flex flex-col gap-2 text-[13px]">
      <div className="flex items-center gap-2">
        <span className="mr-auto">{tr("Real-ESRGAN “")}{st.model}{tr("” — removes noise and scan artefacts, upscales old photos ×2/×4")}</span>
        {st.installed ? <Badge tone="ok">{tr("Installed ·")}{" "}{(st.bytes / 1e6).toFixed(1)}{" "}{tr("MB")}</Badge> : (
          <Button variant="secondary" className="!h-9" disabled={busy} onClick={async () => { setBusy(true); setErr(null); try { setSt(await call("ai.install")); } catch (e: any) { setErr(String(e?.message ?? e)); } finally { setBusy(false); } }}>
            {busy ? tr("Downloading…") : tr("Install (5 MB)")}
          </Button>
        )}
      </div>
      {err && <span className="text-bad">{err}</span>}
      <span className="text-xs text-muted">{st.license}{tr(". Runs on this computer (no upload). Results are saved as separate “AI restored” versions and are never exported unless you choose to.")}</span>
    </div>
  );
}

function OcrModels() {
  const [m, setM] = useState<Models | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [pct, setPct] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  const [add, setAdd] = useState("tha");

  useEffect(() => {
    call<Models>("ocr.models").then(setM).catch((e) => setErr(String(e?.message ?? e)));
    return onEngineEvent((ev) => {
      if (ev.event === "progress" && String(ev.data.msg).startsWith("Downloading")) setPct(Math.round((100 * ev.data.done) / ev.data.total));
    });
  }, []);

  const install = async (lang: string, variant: string) => {
    setBusy(`${lang}:${variant}`);
    setPct(0);
    setErr(null);
    try {
      setM(await call<Models>("ocr.install_model", { lang, variant }));
    } catch (e: any) {
      setErr(String(e?.message ?? e));
    } finally {
      setBusy(null);
    }
  };
  const remove = async (lang: string) => setM(await call<Models>("ocr.remove_model", { lang }));

  if (!m) return <p className="m-0 text-sm text-muted">{err ?? tr("Loading models…")}</p>;
  return (
    <div className="flex flex-col gap-3">
      <table className="w-full border-collapse text-[13px]">
        <thead>
          <tr className="text-left text-muted"><th className="py-1.5 font-semibold">{tr("Language")}</th><th className="font-semibold">{tr("Model")}</th><th className="font-semibold">{tr("Size")}</th><th /></tr>
        </thead>
        <tbody>
          {m.installed.map((x) => (
            <tr key={x.lang} className="border-t border-[#EEF0F3]">
              <td className="py-2.5">{x.name} <span className="text-muted">({x.lang})</span></td>
              <td><Badge tone={x.variant === "best" ? "ok" : "plain"}>{x.variant}</Badge></td>
              <td className="text-muted">{x.bytes ? `${(x.bytes / 1e6).toFixed(1)} MB` : "—"}</td>
              <td className="text-right">
                {m.writable && x.lang !== "osd" && x.variant !== "best" && (
                  <Button variant="secondary" className="!h-9" disabled={!!busy} onClick={() => install(x.lang, "best")}>
                    {busy === `${x.lang}:best` ? tr("Downloading {v0}%", { v0: pct }) : tr("Upgrade to best")}
                  </Button>
                )}
                {m.writable && !["khm", "eng", "osd"].includes(x.lang) && (
                  <Button variant="ghost" className="!h-9" onClick={() => remove(x.lang)}>{tr("Remove")}</Button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {m.writable ? (
        <div className="flex items-center gap-2">
          <select aria-label={tr("Add a language")} value={add} onChange={(e) => setAdd(e.target.value)} className={`${inputCls} flex-1`}>
            {m.available.map((a) => <option key={a.lang} value={a.lang}>{a.name} ({a.lang})</option>)}
          </select>
          <Button variant="secondary" disabled={!!busy || !m.available.length} onClick={() => install(add, "best")}>
            {busy === `${add}:best` ? tr("Downloading {v0}%", { v0: pct }) : tr("Add language")}
          </Button>
        </div>
      ) : (
        <p className="m-0 text-xs text-muted">{tr("Using system Tesseract models (read-only in development mode).")}</p>
      )}
      {err && <p className="m-0 text-xs text-bad">{err}</p>}
      <p className="m-0 text-xs break-all text-muted">{tr("Engine:")}{" "}{m.tesseract}{" "}{tr("· models:")}{" "}{m.folder}</p>
      <p className="m-0 text-xs text-muted">{tr("“best” models are the most accurate for old Khmer print, and slower. Downloads come from github.com/tesseract-ocr.")}</p>
    </div>
  );
}

/** Pair this station with a Lexi Hub, or leave it. */
function HubConnect({ settings }: { settings: Settings | null }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  if (settings?.hubUrl) {
    return (
      <div className="flex flex-col gap-2 text-sm">
        <p className="m-0">{tr("This station works on the Lexi Hub at {v0} as “{v1}”. The archive, the catalogue and processing are on the hub; captures are sent there.", { v0: settings.hubUrl, v1: settings.hubStation ?? "" })}</p>
        {isTauri && (
          <div>
            <Button variant={confirm ? "danger" : "secondary"} onClick={async () => {
              if (!confirm) return setConfirm(true);
              await hubDisconnect(); window.location.reload();
            }}>{confirm ? tr("Disconnect — click again to confirm") : tr("Disconnect from the hub")}</Button>
          </div>
        )}
        <HubImageCache />
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      <p className="m-0 text-sm">{tr("Several scan stations can share one archive on a Lexi Hub server. Ask the hub admin for this station's pairing code.")}</p>
      <div className="flex flex-wrap gap-2">
        <input aria-label={tr("Pairing code")} className={`${inputCls} min-w-[320px] flex-1 font-mono text-xs`} placeholder="lexihub:https://…#…" value={code} onChange={(e) => setCode(e.target.value)} />
        <Button disabled={!code.trim() || busy || !isTauri} onClick={async () => {
          setBusy(true); setErr(null);
          try { await hubPair(code.trim()); window.location.reload(); } catch (e: any) { setErr(trMsg(String(e?.message ?? e))); } finally { setBusy(false); }
        }}>{busy ? tr("Connecting…") : tr("Connect")}</Button>
      </div>
      {err && <div role="alert" className="text-sm text-bad">{err}</div>}
      <span className="text-xs text-muted">{tr("The code also checks the hub's certificate, so nothing has to be installed on this computer. This station's own archive folder stays as it is.")}</span>
    </div>
  );
}

/** On the hub (admin): pair new stations, see when each was last seen, revoke. */
function HubStations() {
  type St = { id: string; name: string; created: string; last_seen: string | null; revoked: string | null };
  const [list, setList] = useState<St[]>([]);
  const [name, setName] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => call<St[]>("hub.stations").then(setList).catch((e) => setErr(trMsg(String(e?.message ?? e))));
  useEffect(() => { void load(); }, []);
  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); await load(); } catch (e: any) { setErr(trMsg(String(e?.message ?? e))); } };
  return (
    <div className="flex flex-col gap-2 text-sm">
      {list.map((st) => (
        <div key={st.id} className="flex flex-wrap items-center gap-2 border-t border-line pt-2">
          <span className="mr-auto"><b>{st.name}</b> <span className="text-xs text-muted">· {st.revoked ? tr("revoked") : st.last_seen ? tr("last seen {v0}", { v0: new Date(st.last_seen).toLocaleString() }) : tr("not connected yet")}</span></span>
          {!st.revoked && <Button variant={revoking === st.id ? "danger" : "secondary"} className="!h-8" onClick={() => revoking === st.id ? act(async () => { await call("hub.revoke", { id: st.id }); setRevoking(null); }) : setRevoking(st.id)}>{revoking === st.id ? tr("Revoke — click again") : tr("Revoke")}</Button>}
        </div>
      ))}
      <div className="flex flex-wrap gap-2 border-t border-line pt-3">
        <input aria-label={tr("New station name")} className={`${inputCls} w-60`} placeholder={tr("e.g. Scan PC 3")} value={name} onChange={(e) => setName(e.target.value)} />
        <Button variant="secondary" disabled={!name.trim()} onClick={() => act(async () => { const r = await call<{ pairing: string }>("hub.pair", { name: name.trim() }); setCode(r.pairing); setName(""); })}>{tr("Pair a new station")}</Button>
      </div>
      {code && (
        <div className="flex flex-col gap-1 rounded-lg bg-accent-soft p-3">
          <span className="text-xs font-semibold">{tr("Pairing code — shown once. Paste it in the new station's Settings → Lexi Hub.")}</span>
          <code className="break-all text-xs">{code}</code>
          <div><Button variant="secondary" className="!h-8" onClick={() => navigator.clipboard?.writeText(code)}>{tr("Copy")}</Button></div>
        </div>
      )}
      <HubUpdates />
      {err && <div role="alert" className="text-sm text-bad">{err}</div>}
    </div>
  );
}

/** On the hub: the app updates it keeps for stations without internet (update_mirror.py). */
function HubUpdates() {
  type App = { version?: string; platforms?: string[]; synced?: string; tried?: string; error?: string | null; source?: string };
  const [st, setSt] = useState<{ apps: Record<string, App> } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { call<any>("hub.updates").then(setSt).catch(() => setSt(null)); }, []);
  if (!st) return null;
  const name = (a: string) => (a === "lexi-digital-scan-3d" ? "Lexi Digital Scan 3D" : a === "lexi-digital-scan" ? "Lexi Digital Scan" : a);
  return (
    <div className="flex flex-col gap-1 border-t border-line pt-3">
      <span className="font-semibold">{tr("Updates for the stations")}</span>
      <span className="text-xs text-muted">{tr("The hub keeps the newest version of the app, so stations without internet update from it. It checks every 6 hours; with no internet on the hub either, copy a release onto it from a USB stick (lexi-engine hub --updates-import).")}</span>
      {Object.entries(st.apps).map(([a, x]) => (
        <span key={a} className="text-[13px]">
          {name(a)}: {x.version ? <b>{x.version}</b> : <span className="text-muted">{tr("none yet")}</span>}
          {x.synced && <span className="text-xs text-muted"> · {x.source === "usb" ? tr("from a USB copy, {v0}", { v0: new Date(x.synced).toLocaleString() }) : tr("copied {v0}", { v0: new Date(x.synced).toLocaleString() })}</span>}
          {x.error && <span className="text-xs text-bad"> · {tr("last check failed: {v0}", { v0: x.error })}</span>}
        </span>
      ))}
      <div><Button variant="secondary" className="!h-8" disabled={busy} onClick={async () => { setBusy(true); try { setSt(await call<any>("hub.updates_sync")); } finally { setBusy(false); } }}>{busy ? tr("Checking…") : tr("Check now")}</Button></div>
    </div>
  );
}

function HubImageCache() {
  // v1.20: previews and pages from the hub kept on this PC (src-tauri imgcache.rs); Tauri only
  const [c, setC] = useState<{ files: number; bytes: number; limit: number } | null>(null);
  useEffect(() => { call<any>("hub.image_cache").then(setC).catch(() => setC(null)); }, []);
  if (!c) return null;
  const mb = (b: number) => (b / 1048576).toFixed(b < 10485760 ? 1 : 0);
  return (
    <div className="flex flex-col gap-1 border-t border-line pt-3">
      <span className="font-semibold">{tr("Images kept on this PC")}</span>
      <span className="text-xs text-muted">{tr("Pages and previews from the hub are kept here after the first view, so screens open faster and use less network. Up to {v0} MB; removed when this PC is disconnected from the hub.", { v0: mb(c.limit) })}</span>
      <span className="text-[13px]">{tr("{v0} images · {v1} MB", { v0: c.files, v1: mb(c.bytes) })}</span>
      <div><Button variant="secondary" className="!h-8" onClick={async () => setC(await call<any>("hub.image_cache_clear"))}>{tr("Clear")}</Button></div>
    </div>
  );
}

function CatalogDb() {
  const [db, setDb] = useState<{ engine: string; schema?: string; host?: string; port?: string; dbname?: string } | null>(null);
  useEffect(() => { call<any>("catalog.info").then(setDb).catch(() => setDb(null)); }, []);
  if (!db) return null;
  return (
    <p className="m-0 text-xs text-muted">
      {db.engine === "postgresql"
        ? tr("Catalogue database: Lexi Hub server {v0} (PostgreSQL, {v1}). Several stations can share it.", { v0: `${db.host ?? ""}${db.port ? ":" + db.port : ""}/${db.dbname ?? ""}`, v1: db.schema ?? "" })
        : tr("Catalogue database: on this computer (SQLite, catalog.db in the archive folder).")}
    </p>
  );
}

export default function SettingsScreen({ settings, onSaved, me = null, managed = false, onAuthChanged }: { settings: Settings | null; onSaved: () => void; me?: Actor | null; managed?: boolean; onAuthChanged?: () => void }) {
  const [s, setS] = useState<Settings>(settings ?? { archiveRoot: "" });
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (settings) setS(settings);
  }, [settings]);
  const set = (k: keyof Settings, v: any) => {
    setSaved(false);
    setS((x) => ({ ...x, [k]: v }));
  };

  return (
    <div className="flex max-w-[720px] flex-col gap-5 px-8 py-7">
      <h1 className="m-0 text-[26px] font-bold">{tr("Settings")}</h1>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Interface language")}</h2>
        <LanguageSwitch />
        <span className="text-xs text-muted">{tr("Khmer translations are a first draft — report wrong terms to Lexi Core so the archive vocabulary can be agreed with the Ministry.")}</span>
      </section>
      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Licence")}</h2>
        <LicencePanel canManage={!managed || me?.role === "admin"} />
      </section>
      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Archive")}</h2>
        <Field label={tr("Archive folder (catalog database, originals, versions, exports)")}>
          <div className="flex gap-2">
            <input className={`${inputCls} flex-1`} value={s.archiveRoot} disabled={hubMode} onChange={(e) => set("archiveRoot", e.target.value)} />
            {isTauri && !hubMode && <Button variant="secondary" onClick={async () => { const d = await pickFolder(); if (d) set("archiveRoot", d); }}>{tr("Choose…")}</Button>}
          </div>
        </Field>
        <p className="m-0 text-xs text-muted">{tr("Back this folder up. Originals inside it are read-only and checksummed.")}</p>
        {settings?.archiveRoot && <CatalogDb />}
      </section>
      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Lexi Hub (several scan stations)")}</h2>
        <HubConnect settings={settings} />
      </section>
      {hubMode && (!managed || me?.role === "admin") && (
        <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
          <h2 className="m-0 text-base font-semibold">{tr("Stations paired with this hub")}</h2>
          <HubStations />
        </section>
      )}

      {settings?.archiveRoot && (
        <>
          <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
            <h2 className="m-0 text-base font-semibold">{tr("Operators & roles")}</h2>
            <OperatorsAdmin me={me} onChanged={() => onAuthChanged?.()} />
          </section>
          <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
            <h2 className="m-0 text-base font-semibold">{tr("Preservation & QC")}</h2>
            <IntegrityPanel me={me} managed={managed} />
          </section>
          <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
            <h2 className="m-0 text-base font-semibold">{tr("Persistent identifiers (ARK)")}</h2>
            <ArkSettings />
          </section>
          <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
            <h2 className="m-0 text-base font-semibold">{tr("Archival storage (OAIS replicas)")}</h2>
            <StoragePanel me={me} managed={managed} />
          </section>
        </>
      )}
      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("OCR & phone")}</h2>
        <div className="grid grid-cols-2 gap-3">
          <Field label={tr("OCR languages (Tesseract codes)")}>
            <input className={inputCls} value={s.ocrLangs ?? "khm+eng"} onChange={(e) => set("ocrLangs", e.target.value)} />
          </Field>
          <Field label={tr("Phone pairing port")}>
            <input className={inputCls} type="number" value={s.phonePort ?? 8790} onChange={(e) => set("phonePort", +e.target.value)} />
          </Field>
        </div>
      </section>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Catalogue records (MARC21 · BIBFRAME)")}</h2>
        <div className="grid grid-cols-2 gap-3">
          <Field label={tr("MARC organisation code (003 / 040)")}>
            <input className={inputCls} value={s.marcOrgCode ?? ""} onChange={(e) => set("marcOrgCode", e.target.value)} placeholder={tr("e.g. KhPhMOT")} />
          </Field>
          <Field label={tr("Public file URL (856 / electronic locator)")}>
            <input className={inputCls} value={s.publicBaseUrl ?? ""} onChange={(e) => set("publicBaseUrl", e.target.value)} placeholder="https://elibrary.example.gov.kh/files" />
          </Field>
        </div>
        <p className="m-0 text-xs text-muted">{tr("Used in every MARC record and BIBFRAME description. Ask the Library of Congress for an official code, or use a local one.")}</p>
      </section>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Lexi eLibrary (direct push)")}</h2>
        <Field label={tr("eLibrary API base URL")}>
          <input className={inputCls} value={s.elibraryUrl ?? ""} onChange={(e) => set("elibraryUrl", e.target.value)} placeholder="https://elibrary.example.gov.kh/api" />
        </Field>
        <Field label={tr("Access token (from eLibrary → Profile → API tokens)")}>
          <input className={inputCls} type="password" autoComplete="off" value={s.elibraryToken ?? ""} onChange={(e) => set("elibraryToken", e.target.value)} />
        </Field>
        <p className="m-0 text-xs text-muted">{tr("Needs the lexicore/scan-import package on the eLibrary with SCAN_IMPORT_HTTP=true. Without it, export the ZIP and import it there.")}</p>
      </section>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("OCR models")}</h2>
        <OcrModels />
      </section>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("AI photo restoration")}</h2>
        <AiModel />
      </section>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("AI (Gemini)")}</h2>
        <AiCredits />
        <p className="m-0 text-xs text-muted">{tr("AI reads only what you send it, when you press a button: OCR text, or a page image for an OCR check. Closed and restricted items are never sent. Suggestions are never saved without your review, and every AI use is in the item's history.")}</p>
        {(!managed || me?.role === "admin") && (
          <details className="text-[13px]">
            <summary className="cursor-pointer text-muted">{tr("Use your own Gemini API key instead (developers)")}</summary>
            <Field label={tr("Gemini API key (kept in the OS keychain; no Lexi credits are counted)")}>
              <input className={inputCls} type="password" autoComplete="off" value={s.geminiApiKey ?? ""} onChange={(e) => set("geminiApiKey", e.target.value)} placeholder="AIza…" />
            </Field>
            <p className="m-0 mt-1 text-xs text-muted">{tr("Use a paid-tier key: on Google's free tier your data may be used to improve their products.")}</p>
          </details>
        )}
      </section>

      <section className="flex flex-col gap-3 rounded-xl border border-line bg-white p-5">
        <h2 className="m-0 text-base font-semibold">{tr("Updates & crash reports")}</h2>
        <Field label={tr("Automatic updates")}>
          <select className={inputCls} value={s.updatePolicy ?? "auto"} disabled={managed && me?.role !== "admin"} onChange={(e) => set("updatePolicy", e.target.value)}>
            <option value="auto">{tr("Automatic — download quietly, install when the app closes")}</option>
            <option value="notify">{tr("Notify only — staff choose when to download")}</option>
            <option value="off">{tr("Off — IT installs updates")}</option>
          </select>
        </Field>
        <Maintenance admin={!managed || me?.role === "admin"} />
      </section>

      <div className="flex items-center gap-3">
        <Button onClick={async () => { await saveSettings(s); setSaved(true); onSaved(); }}>{tr("Save settings")}</Button>
        {saved && <span className="text-sm text-ok">{tr("Saved · engine restarted")}</span>}
        {isTauri && s.secretsInKeychain === false && (
          <span className="text-xs text-orig">{tr("No OS keychain found: the API key and token are stored in this user's settings file.")}</span>
        )}
      </div>
    </div>
  );
}

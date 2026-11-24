import { tr, versionLabel } from "../i18n";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Route } from "../App";
import { Badge, Button, Field, Icon, inputCls } from "../components/ui";
import CropOverlay, { type Corners } from "../components/CropOverlay";
import RedactOverlay, { type Box } from "../components/RedactOverlay";
import ObjectViewer from "./ObjectItem";
import { call, fileUrl, thumbUrl, isTauri, reveal, type Settings, onEngineEvent } from "../lib/engine";
import { HistoryPanel, QcPanel, StatusBadge, type Actor } from "../components/Governance";
import { LeaseBanner, useLease } from "../components/Lease";
import { AiCharged, AiConfirm, useAiConfirm, type AiCharge } from "../components/AiCost";
import { CreatorSuggest } from "../components/ElibraryAuthors";
import { TYPE_LABEL, type Item, type Metadata, type Profile, type Version } from "../lib/types";

type Tab = "meta" | "ocr" | "versions" | "pages" | "record" | "qc" | "history";

const TOOLS: { key: string; label: string; profiles: Profile[] }[] = [
  { key: "crop", label: tr("Auto-crop"), profiles: ["book", "document", "map", "photo"] },
  { key: "deskew", label: tr("Deskew"), profiles: ["book", "document", "map", "photo"] },
  { key: "flatten", label: tr("Remove shadows"), profiles: ["book", "document", "map"] },
  { key: "whiten", label: tr("Whiten paper"), profiles: ["book", "document"] },
  { key: "color_balance", label: tr("Restore faded colour"), profiles: ["photo", "map", "book", "document"] },
  { key: "dust", label: tr("Dust & scratches"), profiles: ["photo", "map"] },
  { key: "grayscale", label: tr("Greyscale"), profiles: ["book", "document"] },
  { key: "binarize", label: tr("Black & white text"), profiles: ["book", "document"] },
];

export default function ItemScreen({ go, itemId, settings, aiEnabled, me = null, managed = false }: { go: (r: Route) => void; itemId: string; settings: Settings | null; aiEnabled: boolean; me?: Actor | null; managed?: boolean }) {
  const { lease, takeOver } = useLease(itemId);
  const [item, setItem] = useState<Item | null>(null);
  const [left, setLeft] = useState(1);
  const [right, setRight] = useState(1);
  const [page, setPage] = useState(0);
  const [tab, setTab] = useState<Tab>("meta");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [cropMode, setCropMode] = useState(false);
  const [crops, setCrops] = useState<Record<number, Corners>>({}); // page seq -> corners on the LEFT version
  const [ctx, setCtx] = useState<any>(null);
  const [redactMode, setRedactMode] = useState(false);
  const [boxes, setBoxes] = useState<Record<number, Box[]>>({});
  const [redactReason, setRedactReason] = useState("");
  const [fingerMode, setFingerMode] = useState(false);
  const [fingerBoxes, setFingerBoxes] = useState<Record<number, Box[]>>({});
  const [fingerFound, setFingerFound] = useState<number | null>(null); // boxes the engine found, null = still looking
  useEffect(() => { call("item.context", { id: itemId }).then(setCtx).catch(() => setCtx(null)); }, [itemId]);

  const load = useCallback(async () => {
    const it = await call<Item>("item.get", { id: itemId });
    setItem(it);
    return it;
  }, [itemId]);

  useEffect(() => {
    load().then((it) => {
      setLeft(1);
      setRight(it.versions.length);
    });
  }, [load]);

  const run = async (label: string, fn: () => Promise<any>) => {
    setBusy(label);
    setErr(null);
    try {
      await fn();
      const it = await load();
      setRight(it.versions.length);
    } catch (e: any) {
      setErr(String(e?.message ?? e));
    } finally {
      setBusy(null);
    }
  };

  const leftPage = item?.versions.find((v) => v.number === left)?.pages[page];
  useEffect(() => {
    if (!cropMode || !leftPage || crops[leftPage.seq ?? 0]) return;
    call<{ corners: Corners | null }>("scan.detect", { path: leftPage.path }).then((d) =>
      setCrops((c) => ({ ...c, [leftPage.seq ?? 0]: d.corners ?? [[0.04, 0.04], [0.96, 0.04], [0.96, 0.96], [0.04, 0.96]] })),
    );
  }, [cropMode, leftPage?.path]);
  useEffect(() => setCrops({}), [left]); // corners belong to one source version

  if (!item) return <div className="p-8 text-muted">{tr("Loading…")}</div>;
  const vL = item.versions.find((v) => v.number === left) ?? item.versions[0];
  const vR = item.versions.find((v) => v.number === right) ?? item.versions[item.versions.length - 1];
  const nPages = Math.max(vL.pages.length, vR.pages.length);
  const latest = item.versions[item.versions.length - 1];
  const pdf = [...item.versions].reverse().flatMap((v) => v.derivatives).find((d) => d.role === "pdf");

  return (
    <div className="flex min-h-full flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b border-line bg-white px-7 py-4">
        <button aria-label={tr("Back to library")} onClick={() => go({ name: "library" })} className="flex h-11 w-11 items-center justify-center rounded-[10px] bg-[#F1F3F6]">
          {Icon.back()}
        </button>
        <div className="mr-auto flex min-w-0 flex-col gap-0.5">
          <span className="text-xs text-muted">
            {TYPE_LABEL[item.type]} · {item.type === "object" ? (vL.pages.length ? tr("{v0} photos", { v0: vL.pages.length }) : tr("3D model")) : `${vL.pages.length} ${vL.pages.length === 1 ? tr("page") : tr("pages")}`} · {item.accession}
          </span>
          <span className="flex items-center gap-2 truncate text-lg font-bold">{item.title || tr("Untitled")} <StatusBadge status={item.status} /></span>
          {ctx && <span className="truncate font-mono text-xs text-accent" title={ctx.path.map((p: any) => `${p.level} ${p.code} · ${p.title}`).join("\n")}>{ctx.reference_code}</span>}
        </div>
        <Button variant="secondary" onClick={() => go({ name: "scan", itemId: item.id })}>{Icon.camera()} {item.type === "object" ? tr("Add photos") : tr("Scan more pages")}</Button>
        {pdf && isTauri && <Button variant="secondary" onClick={() => reveal(pdf.path)}>{tr("Show PDF")}</Button>}
        {pdf && !isTauri && <a className="inline-flex h-11 items-center rounded-[10px] border border-[#D5D9E0] bg-white px-4 text-sm text-ink" href={fileUrl(pdf.path)} target="_blank" rel="noreferrer">{tr("Open PDF")}</a>}
        <Button onClick={() => go({ name: "export", ids: [item.id] })}>{tr("Send to eLibrary")}</Button>
        {lease?.hub && (lease.taken_over_from || !lease.mine) && <div className="w-full"><LeaseBanner lease={lease} onTakeOver={takeOver} /></div>}
      </header>
      {err && <div role="alert" className="border-b border-[#F3CFCF] bg-[#FFF7F7] px-7 py-2.5 text-sm text-[#7E1F1F]">{err}</div>}

      <div className="flex min-h-0 flex-1 flex-wrap">
        <section aria-label={tr("Page viewer")} className="flex min-w-[560px] flex-[999_1_560px] flex-col gap-3.5 px-7 py-5">
          {item.type === "object" ? (
            <ObjectViewer item={item} onChanged={load} />
          ) : (
            <>
          <div className="flex flex-wrap items-center gap-2.5 text-sm">
            <VersionPick label={tr("Left")} versions={item.versions} value={left} onChange={setLeft} />
            <VersionPick label={tr("Right")} versions={item.versions} value={right} onChange={setRight} />
            <Button variant={cropMode ? "dark" : "secondary"} className="!h-9" aria-pressed={cropMode} onClick={() => { setCropMode((m) => !m); setRedactMode(false); setFingerMode(false); }}>
              {cropMode ? tr("Done adjusting") : tr("Adjust crop")}
            </Button>
            {cropMode && leftPage && (
              <Button variant="ghost" className="!h-9" onClick={() => setCrops((c) => { const n = { ...c }; delete n[leftPage.seq ?? 0]; return n; })}>{tr("Reset page")}</Button>
            )}
            {(
              <Button variant={redactMode ? "dark" : "secondary"} className="!h-9" aria-pressed={redactMode} onClick={() => { setRedactMode((m) => !m); setCropMode(false); setFingerMode(false); }}>
                {redactMode ? tr("Stop redacting") : tr("Redact…")}
              </Button>
            )}
            <Button variant={fingerMode ? "dark" : "secondary"} className="!h-9" aria-pressed={fingerMode}
              onClick={() => {
                const on = !fingerMode;
                setFingerMode(on); setCropMode(false); setRedactMode(false); setFingerBoxes({}); setFingerFound(null);
                if (on) call<{ pages: Record<string, Box[]> }>("fingers.detect", { id: item.id, from_version: vL.number })
                  .then((d) => { const b = Object.fromEntries(Object.entries(d.pages).map(([k, v]) => [Number(k), v])); setFingerBoxes(b); setFingerFound(Object.values(b).flat().length); })
                  .catch((e) => { setErr(String(e?.message ?? e)); setFingerFound(0); });
              }}>
              {fingerMode ? tr("Stop removing fingers") : tr("Remove fingers…")}
            </Button>
            {Object.keys(crops).length > 0 && <span className="text-xs text-accent">{Object.keys(crops).length}{" "}{tr("page")}{Object.keys(crops).length > 1 ? "s" : ""}{" "}{tr("with manual crop")}</span>}
            <div className="ml-auto flex items-center gap-2">
              <Button variant="secondary" className="!h-9 !w-9 !px-0" aria-label={tr("Previous page")} disabled={page === 0} onClick={() => setPage((p) => p - 1)}>‹</Button>
              <span className="text-muted">{tr("Page")}{" "}{page + 1}{" "}{tr("of")}{" "}{nPages || 0}</span>
              <Button variant="secondary" className="!h-9 !w-9 !px-0" aria-label={tr("Next page")} disabled={page >= nPages - 1} onClick={() => setPage((p) => p + 1)}>›</Button>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-4">
            {[vL, vR].map((v, i) => {
              const p = v.pages[page];
              const editing = i === 0 && cropMode && p && crops[p.seq ?? 0];
              return (
                <figure key={i} className="m-0 flex flex-col gap-2">
                  <div className={`flex h-[500px] items-center justify-center overflow-hidden rounded-xl ${v.kind === "original" ? "bg-[#3B342A]" : "bg-[#E7EAF0]"}`}>
                    {p ? (
                      <div className="relative inline-block">
                        <img src={thumbUrl((i === 0 && (cropMode || redactMode || fingerMode) ? p.full_path : null) ?? p.display_path ?? p.path, 1200)} alt={tr("{v0}, page {v1}", { v0: v.label, v1: p.seq })} className="block max-h-[500px] max-w-full" draggable={false} />
                        {editing && <CropOverlay corners={crops[p.seq ?? 0]} onChange={(c) => setCrops((x) => ({ ...x, [p.seq ?? 0]: c }))} />}
                        {i === 0 && redactMode && <RedactOverlay boxes={boxes[p.seq ?? 0] ?? []} onChange={(b) => setBoxes((x) => ({ ...x, [p.seq ?? 0]: b }))} />}
                        {i === 0 && fingerMode && <RedactOverlay variant="outline" boxes={fingerBoxes[p.seq ?? 0] ?? []} onChange={(b) => setFingerBoxes((x) => ({ ...x, [p.seq ?? 0]: b }))} />}
                      </div>
                    ) : (
                      <span className="text-sm text-muted">{tr("No page")}</span>
                    )}
                  </div>
                  <figcaption className="flex flex-wrap items-center gap-2 text-[13px]">
                    {v.kind === "original" ? <Badge tone="orig">{Icon.lock()}{" "}{tr("v1 Original · locked")}</Badge> : v.kind === "ai-restored" ? <Badge tone="bad">v{v.number} {versionLabel(v.label)}{" "}{tr("· AI-generated detail")}</Badge> : <Badge tone="accent">v{v.number} {versionLabel(v.label)}</Badge>}
                    {p && (
                      <span className="text-muted">
                        {p.width}×{p.height} · {(p.bytes / 1e6).toFixed(1)}{" "}{tr("MB")}{p.extra?.steps ? ` · ${p.extra.steps.join(", ")}` : ""}
                      </span>
                    )}
                  </figcaption>
                </figure>
              );
            })}
          </div>

          {redactMode && (
            <div className="flex flex-wrap items-center gap-2.5 rounded-xl border-2 border-[#E0533D] bg-[#FFF7F5] p-4 text-sm">
              <span className="mr-auto">
                <b>{tr("Redact v")}{vL.number}</b>{" "}{tr("— drag boxes over the left image (any page).")}{" "}{Object.values(boxes).flat().length}{" "}{tr("box(es) on")}{" "}{Object.values(boxes).filter((b) => b.length).length}{" "}{tr("page(s).")}
                <span className="block text-xs text-muted">{tr("Creates a new “Redacted” version with the areas burned in black. The original stays untouched in the archive. Restricted items export only redacted versions.")}</span>
              </span>
              <input className={`${inputCls} w-64`} placeholder={tr("Reason (required)")} value={redactReason} onChange={(e) => setRedactReason(e.target.value)} aria-label={tr("Redaction reason")} />
              <Button disabled={!!busy || !redactReason.trim() || !Object.values(boxes).flat().length}
                onClick={() => run(tr("Redacting…"), () => call("access.redact", { id: item.id, from_version: vL.number, regions: Object.fromEntries(Object.entries(boxes).filter(([, b]) => b.length)), reason: redactReason }).then(() => { setBoxes({}); setRedactMode(false); setRedactReason(""); }))}>
                {tr("Create redacted version")}
              </Button>
            </div>
          )}

          {fingerMode && (() => {
            const nBoxes = Object.values(fingerBoxes).flat().length;
            const nPages = Object.values(fingerBoxes).filter((b) => b.length).length;
            return (
              <div className="flex flex-wrap items-center gap-2.5 rounded-xl border-2 border-accent bg-[#F3F6FD] p-4 text-sm">
                <span className="mr-auto">
                  <b>{tr("Remove fingers from v{v0}", { v0: vL.number })}</b>{" "}
                  {fingerFound === null ? tr("Looking for fingers…") : fingerFound ? tr("Found {v0} area(s) at the page edges.", { v0: fingerFound }) : tr("No fingers found — drag boxes over any you see.")}{" "}
                  {tr("{v0} box(es) on {v1} page(s). Click a box to remove it, drag to add one.", { v0: nBoxes, v1: nPages })}
                  <span className="block text-xs text-muted">{tr("Creates a new “Fingers removed” version: the skin inside each box is filled from the page around it (a box with no skin is filled whole). The original stays untouched. What a finger covered cannot be recovered — re-shoot pages where it hides text.")}</span>
                </span>
                <Button disabled={!!busy || !nBoxes}
                  onClick={() => run(tr("Removing fingers…"), () => call("fingers.remove", { id: item.id, from_version: vL.number, regions: Object.fromEntries(Object.entries(fingerBoxes).filter(([, b]) => b.length)) }).then(() => { setFingerBoxes({}); setFingerMode(false); }))}>
                  {tr("Create version without fingers")}
                </Button>
              </div>
            );
          })()}

          <EnhancePanel item={item} sourceVersion={vL} page={page} busy={!!busy} manualCrops={Object.keys(crops).length} onRun={(profile, options, from) => run(tr("Enhancing…"), () => call("enhance.run", { id: item.id, profile, options: { ...options, page_corners: Object.keys(crops).length ? crops : undefined }, from_version: from }).then(() => { setCrops({}); setCropMode(false); }))} />

          {(item.type === "photo" || item.type === "map") && <AiRestoreCard item={item} source={vL} busy={!!busy} onRun={(scale) => run(tr("AI restoration… (about a minute per photo)"), () => call("ai.restore", { id: item.id, from_version: vL.number, out_scale: scale }))} />}

          <div className="flex flex-wrap items-center gap-2.5 rounded-xl border border-line bg-white p-4">
            <span className="mr-auto text-[15px] font-semibold">{tr("OCR & PDF · on v")}{latest.number}</span>
            {busy && <span className="text-sm text-muted">{busy}</span>}
            <Button variant="secondary" disabled={!!busy} onClick={() => run(tr("Building PDF…"), () => call("pdf.build", { id: item.id }))}>{tr("Image-only PDF")}</Button>
            <Button variant="dark" disabled={!!busy} onClick={() => run(tr("Running OCR…"), () => call("ocr.run", { id: item.id, langs: settings?.ocrLangs || "khm+eng" }))}>
              {tr("OCR Khmer + English → searchable PDF")}
            </Button>
          </div>
            </>
          )}
        </section>

        <aside aria-label={tr("Item details")} className="flex w-[440px] shrink-0 flex-col gap-4 border-l border-line bg-white px-5 py-5">
          <div role="tablist" aria-label={tr("Item panel")} className="flex gap-0 overflow-x-auto border-b border-line">
            {(item.type === "object" ? (["meta", "pages", "qc", "record", "versions", "history"] as Tab[]) : (["meta", "ocr", "pages", "qc", "record", "versions", "history"] as Tab[])).map((t) => (
              <button
                key={t}
                role="tab"
                aria-selected={tab === t}
                onClick={() => setTab(t)}
                className={`h-11 shrink-0 border-b-[3px] px-2 text-[13px] ${tab === t ? "border-accent font-semibold" : "border-transparent text-muted"}`}
              >
                {{ meta: tr("Metadata"), ocr: tr("OCR"), versions: tr("Versions"), record: tr("Record"), qc: tr("QC"), history: tr("History"), pages: item.type === "object" ? "Photos" : tr("Pages") }[t]}
              </button>
            ))}
          </div>
          {tab === "meta" && <MetadataForm item={item} aiEnabled={aiEnabled} onSaved={setItem} />}
          {tab === "ocr" && <OcrPanel item={item} page={page} aiEnabled={aiEnabled} />}
          {tab === "record" && <RecordPanel item={item} settings={settings} />}
          {tab === "pages" && <PagesPanel item={item} onChanged={(it) => setItem(it)} />}
          {tab === "qc" && <QcPanel item={item} me={me} managed={managed} onChanged={() => void call<Item>("item.get", { id: item.id }).then(setItem)} />}
          {tab === "history" && <HistoryPanel item={item} />}
          {tab === "versions" && <VersionsPanel item={item} onVerify={async () => alert(JSON.stringify(await call("item.verify", { id: item.id })))} />}
        </aside>
      </div>
    </div>
  );
}

function VersionPick({ label, versions, value, onChange }: { label: string; versions: Version[]; value: number; onChange: (n: number) => void }) {
  return (
    <label className="flex items-center gap-2 text-muted">
      {label}
      <select value={value} onChange={(e) => onChange(+e.target.value)} className="h-9 rounded-lg border border-[#D5D9E0] bg-white px-2 text-ink">
        {versions.map((v) => (
          <option key={v.number} value={v.number}>
            v{v.number} · {v.kind === "original" ? tr("Original") : versionLabel(v.label)}
          </option>
        ))}
      </select>
    </label>
  );
}

function EnhancePanel({ item, sourceVersion, page, busy, manualCrops, onRun }: { item: Item; sourceVersion: Version; page: number; busy: boolean; manualCrops: number; onRun: (profile: Profile, options: Record<string, any>, from: number) => void }) {
  const defaultProfile: Profile = item.type === "pdf" ? "document" : (item.type as Profile);
  const [profile, setProfile] = useState<Profile>(defaultProfile);
  const [defaults, setDefaults] = useState<Record<string, any> | null>(null);
  const [opts, setOpts] = useState<Record<string, any>>({});
  const [upscale, setUpscale] = useState(1);
  const [preview, setPreview] = useState<string | null>(null);

  useEffect(() => {
    call("engine.info").then((i) => setDefaults(i.defaults));
  }, []);
  useEffect(() => {
    if (defaults) setOpts({ ...defaults[profile] });
  }, [defaults, profile]);

  const options = useMemo(() => ({ ...opts, upscale }), [opts, upscale]);
  const p = sourceVersion.pages[page];

  useEffect(() => {
    if (!p || !defaults) return;
    setPreview(null);
    const t = setTimeout(() => {
      call("enhance.preview", { path: p.path, profile, options }).then((r) => setPreview(r.image)).catch(() => {});
    }, 350);
    return () => clearTimeout(t);
  }, [p?.path, profile, options, defaults]);

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-line bg-white p-4">
      <div className="flex flex-wrap items-center gap-2.5">
        <span className="mr-auto text-[15px] font-semibold">{tr("Enhance v")}{sourceVersion.number}{" "}{tr("→ new version")}</span>
        <select aria-label={tr("Profile")} value={profile} onChange={(e) => setProfile(e.target.value as Profile)} className="h-10 rounded-lg border border-[#D5D9E0] px-2 text-sm">
          {(["book", "document", "photo", "map"] as Profile[]).map((x) => <option key={x} value={x}>{tr("{v0} profile", { v0: tr(x[0].toUpperCase() + x.slice(1)) })}</option>)}
        </select>
        <Button variant="dark" className="!h-10" disabled={busy || !p} onClick={() => onRun(profile, options, sourceVersion.number)}>
          {tr("Create v")}{item.versions.length + 1}
        </Button>
      </div>
      <div className="flex flex-wrap gap-2">
        {TOOLS.filter((t) => t.profiles.includes(profile)).map((t) => {
          const on = !!opts[t.key];
          return (
            <button
              key={t.key}
              aria-pressed={on}
              onClick={() => setOpts((o) => ({ ...o, [t.key]: on ? false : defaults?.[profile]?.[t.key] || true }))}
              className={`rounded-lg border px-3 py-2 text-[13px] ${on ? "border-accent bg-accent-soft text-accent" : "border-[#D5D9E0] text-[#2A303C]"}`}
            >
              {t.label}
            </button>
          );
        })}
        <label className="flex items-center gap-2 rounded-lg border border-[#D5D9E0] px-3 text-[13px]">
          {tr("Upscale")}
          <select value={upscale} onChange={(e) => setUpscale(+e.target.value)} className="h-8 bg-transparent">
            <option value={1}>1×</option>
            <option value={2}>2×</option>
          </select>
        </label>
      </div>
      <div className="flex items-center gap-3 text-xs text-muted">
        <div className="h-[84px] w-[120px] shrink-0 overflow-hidden rounded-md bg-[#E7EAF0]">
          {preview && <img src={preview} alt={tr("Preview of the enhancement on this page")} className="h-full w-full object-contain" />}
        </div>
        <span>
          {tr("Live preview of page")}{" "}{page + 1}{" "}{tr("with these settings")}{manualCrops ? tr(" · {v0} manual crop{v1} will be applied, other pages auto-crop", { v0: manualCrops, v1: manualCrops > 1 ? "s" : "" }) : ""}{tr(". The original stays locked; the result is saved as v")}{item.versions.length + 1}{" "}{tr("with its settings recorded, so it can be reproduced.")}
        </span>
      </div>
    </div>
  );
}

const LANGS = [
  ["khm", "Khmer"],
  ["eng", "English"],
  ["fra", "French"],
  ["zxx", "No linguistic content"],
] as const;
const RIGHTS = ["Public domain", "In copyright", "Restricted — staff only", "Copyright not evaluated"];

function NightLabel({ stale }: { stale: boolean }) {
  return (
    <span className="text-xs text-muted">
      {tr("Overnight AI suggestion — nothing is saved until you use it and save.")}
      {stale && <b className="ml-1 text-[#8A3B12]">{tr("Read from older text: the OCR was corrected since.")}</b>}
    </span>
  );
}

function MetadataForm({ item, aiEnabled, onSaved }: { item: Item; aiEnabled: boolean; onSaved: (i: Item) => void }) {
  const [md, setMd] = useState<Metadata>(item.metadata);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [sugg, setSugg] = useState<{ suggestions: Partial<Metadata>; confidence: Record<string, string> } | null>(null);
  const [aiErr, setAiErr] = useState<string | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  useEffect(() => setMd(item.metadata), [item.id]);
  const [vocab, setVocab] = useState<{ rights: { uri: string; label: string }[]; genre: string[] } | null>(null);
  const [edtf, setEdtf] = useState<any>(null);
  const [romanNote, setRomanNote] = useState<string | null>(null);
  useEffect(() => { void call("vocab.list").then(setVocab); }, []);
  useEffect(() => {
    if (!md.date) return setEdtf(null);
    const t = setTimeout(() => void call("edtf.parse", { text: md.date }).then(setEdtf), 250);
    return () => clearTimeout(t);
  }, [md.date]);
  const khmer = /[\u1780-\u17FF]/;
  const romanize = async () => {
    await call("metadata.set", { id: item.id, metadata: { title: md.title, creator: md.creator } });
    const r = await call<any>("metadata.romanize", { id: item.id });
    setMd((m) => ({ ...m, title_romanized: r.title_romanized ?? m.title_romanized, creator_romanized: r.creator_romanized ?? m.creator_romanized }));
    setRomanNote(r.note);
  };

  const set = (k: keyof Metadata, v: any) => {
    setSaved(false);
    setMd((m) => ({ ...m, [k]: v }));
  };
  const list = (k: keyof Metadata) => ((md[k] as string[] | undefined) ?? []).join("; ");
  const setList = (k: keyof Metadata, s: string) => set(k, s.split(";").map((x) => x.trim()).filter(Boolean));

  const save = async () => {
    setSaving(true);
    try {
      const it = await call<Item>("metadata.set", { id: item.id, metadata: md });
      onSaved(it);
      setSaved(true);
      // an overnight suggestion the cataloguer used is dealt with once the record is saved
      for (const k of used.current) await done(k);
      used.current.clear();
    } finally {
      setSaving(false);
    }
  };
  const ai = useAiConfirm();
  const [charge, setCharge] = useState<AiCharge | null>(null);
  const [summary, setSummary] = useState<{ summary_km: string; summary_en: string } | null>(null);
  const runAi = (method: string, done: (r: any) => void) => async () => {
    setAiBusy(true);
    setAiErr(null);
    try {
      const r = await call<any>(method, { id: item.id });
      setCharge(r);
      done(r);
    } catch (e: any) {
      setAiErr(String(e?.message ?? e));
    } finally {
      setAiBusy(false);
    }
  };
  const suggest = () => ai.ask("metadata", item.id, runAi("metadata.suggest", setSugg)).catch((e) => setAiErr(String(e?.message ?? e)));
  const summarise = () => ai.ask("summary", item.id, runAi("ai.summary", setSummary)).catch((e) => setAiErr(String(e?.message ?? e)));
  // overnight suggestions for this item (Library → AI overnight → Suggest metadata, v1.21)
  type Night = { metadata: { suggestions: Partial<Metadata>; confidence: Record<string, string>; stale: boolean } | null;
                 summary: { summary_km: string; summary_en: string; stale: boolean } | null; pending: boolean };
  const [night, setNight] = useState<Night | null>(null);
  const loadNight = () => { if (aiEnabled) call<Night>("ai.batch_results", { id: item.id }).then(setNight).catch(() => {}); };
  useEffect(() => { loadNight(); return onEngineEvent((ev) => { if (ev.event === "ai.batch") loadNight(); }); }, [item.id, aiEnabled]);
  const used = useRef(new Set<"metadata" | "summary">());
  const done = async (kind: "metadata" | "summary") => { await call("ai.batch_dismiss", { id: item.id, kind }).catch(() => {}); loadNight(); };
  const shownSugg = sugg ?? night?.metadata ?? null;
  const shownSummary = summary ?? night?.summary ?? null;
  const hasOcr = item.versions.some((v) => v.pages.some((p) => p.ocr_text));
  const missing = ["title", "type", "language", "rights"].filter((k) => !(md as any)[k] || ((md as any)[k] as any).length === 0);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-2 rounded-[10px] bg-[#F1F5FE] px-3 py-2.5 text-[13px] text-[#1E3F8A]">
        {Icon.spark()}
        <span className="mr-auto">{aiEnabled ? (hasOcr ? tr("Suggest fields from the OCR text") : tr("Run OCR first to get AI suggestions")) : tr("AI is part of Lexi Digital Scan Pro (Settings → Licence)")}</span>
        <button disabled={!aiEnabled || !hasOcr || aiBusy} onClick={summarise} className="h-8 rounded-lg border border-accent bg-white px-2.5 text-xs font-semibold text-accent">
          {tr("Summarise")}
        </button>
        <button disabled={!aiEnabled || !hasOcr || aiBusy} onClick={suggest} className="h-8 rounded-lg border border-accent bg-white px-2.5 text-xs font-semibold text-accent">
          {aiBusy ? tr("Reading…") : tr("Suggest")}
        </button>
      </div>
      <AiConfirm pending={ai.pending} clear={ai.clear} />
      <AiCharged r={charge} />
      {aiErr && <p className="m-0 text-xs text-bad">{aiErr}</p>}
      {night?.pending && !shownSugg && !shownSummary && <p className="m-0 text-xs text-muted">{tr("Overnight AI suggestions for this item are on their way.")}</p>}
      {shownSummary && (
        <div className="flex flex-col gap-2 rounded-[10px] border border-[#C9D6F5] p-3 text-[13px]">
          {!summary && <NightLabel stale={!!night?.summary?.stale} />}
          {(["summary_km", "summary_en"] as const).map((k) => shownSummary[k] && (
            <div key={k} className="flex items-start gap-2">
              <span className={`flex-1 ${k === "summary_km" ? "font-khmer" : ""}`}>{shownSummary[k]}</span>
              <button className="text-xs font-semibold text-accent" onClick={() => { set("description", shownSummary[k]); if (!summary) used.current.add("summary"); }}>{tr("Use as description")}</button>
            </div>
          ))}
          <button className="self-end text-xs text-muted" onClick={() => (summary ? setSummary(null) : void done("summary"))}>{tr("Dismiss")}</button>
        </div>
      )}
      {shownSugg && (
        <div className="flex flex-col gap-2 rounded-[10px] border border-[#C9D6F5] p-3 text-[13px]">
          {!sugg && <NightLabel stale={!!night?.metadata?.stale} />}
          {Object.entries(shownSugg.suggestions).map(([k, v]) => (
            <div key={k} className="flex items-start gap-2">
              <span className="w-24 shrink-0 text-muted">{k}</span>
              <span className="flex-1">{Array.isArray(v) ? v.join("; ") : String(v)}</span>
              <Badge tone={shownSugg.confidence[k] === "high" ? "ok" : "plain"}>{shownSugg.confidence[k] ?? "?"}</Badge>
              <button className="text-xs font-semibold text-accent" onClick={() => { set(k as keyof Metadata, v); if (!sugg) used.current.add("metadata"); }}>{tr("Use")}</button>
            </div>
          ))}
          <button className="self-end text-xs text-muted" onClick={() => (sugg ? setSugg(null) : void done("metadata"))}>{tr("Dismiss")}</button>
        </div>
      )}

      <Field label={tr("Title (dc:title) *")}><input className={inputCls} value={md.title ?? ""} onChange={(e) => set("title", e.target.value)} /></Field>
      {(khmer.test(md.title ?? "") || md.title_romanized) && (
        <div className="flex flex-col gap-1.5 rounded-[10px] border border-line p-3">
          <div className="flex items-center gap-2">
            <span className="mr-auto text-xs font-semibold text-ink">{tr("Romanised (ALA-LC) — goes in MARC 245/1XX, Khmer kept in linked 880")}</span>
            <button className="h-8 rounded-lg border border-accent px-2.5 text-xs font-semibold text-accent" onClick={() => void romanize()}>{tr("Draft romanisation")}</button>
          </div>
          <Field label={tr("Romanised title")}><input className={inputCls} value={md.title_romanized ?? ""} onChange={(e) => set("title_romanized", e.target.value)} placeholder={tr("Cpāpʹ stībī carācaraṇ phlūv gok")} /></Field>
          <Field label={tr("Romanised creators (; separated, same order)")}><input className={inputCls} value={list("creator_romanized")} onChange={(e) => setList("creator_romanized", e.target.value)} /></Field>
          {romanNote && <span className="text-xs text-[#8A5A00]">{romanNote}</span>}
        </div>
      )}
      <Field label={tr("Alternative title")}><input className={inputCls} value={md.alternative ?? ""} onChange={(e) => set("alternative", e.target.value)} /></Field>
      <div className="grid grid-cols-2 gap-2.5">
        <Field label={tr("Creator (; separated)")}>
          <input className={inputCls} value={list("creator")} onChange={(e) => setList("creator", e.target.value)} />
          <CreatorSuggest value={list("creator")} onPick={(v) => setList("creator", v)} />
        </Field>
        <Field label={tr("Date (EDTF)")}>
          <input className={inputCls} value={md.date ?? ""} onChange={(e) => set("date", e.target.value)} placeholder={tr("1972 · 1966? · 196X · 1979/1998")} />
          {edtf && <span className={`text-[11px] ${edtf.valid ? "text-ok" : "text-[#8A5A00]"}`}>{edtf.valid ? `✓ ${edtf.display}` : tr("Not EDTF — use 1966? (uncertain), 1966~ (about), 196X (1960s), 1979/1998 (range)")}</span>}
        </Field>
        <Field label={tr("Publisher")}><input className={inputCls} value={md.publisher ?? ""} onChange={(e) => set("publisher", e.target.value)} /></Field>
        <Field label={tr("Resource type *")}>
          <select className={inputCls} value={md.type ?? ""} onChange={(e) => set("type", e.target.value)}>
            {["Book", "Photograph", "Map", "Document", "Manuscript", "Periodical", "PhysicalObject"].map((t) => <option key={t} value={t}>{t === "PhysicalObject" ? tr("3D object") : tr(t)}</option>)}
          </select>
        </Field>
      </div>
      <fieldset className="m-0 border-0 p-0">
        <legend className="mb-1.5 text-xs text-[#4A5263]">{tr("Language *")}</legend>
        <div className="flex flex-wrap gap-2">
          {LANGS.map(([code, name]) => {
            const on = (md.language ?? []).includes(code);
            return (
              <button key={code} aria-pressed={on} onClick={() => set("language", on ? (md.language ?? []).filter((l) => l !== code) : [...(md.language ?? []), code])} className={`h-9 rounded-lg border px-3 text-[13px] ${on ? "border-accent bg-accent-soft text-accent" : "border-[#D5D9E0]"}`}>
                {tr(name)}
              </button>
            );
          })}
        </div>
      </fieldset>
      <Field label={tr("Subjects (; separated)")}><input className={inputCls} value={list("subject")} onChange={(e) => setList("subject", e.target.value)} /></Field>
      <Field label={tr("Description")}>
        <textarea rows={3} className={`${inputCls} h-auto py-2`} value={md.description ?? ""} onChange={(e) => set("description", e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-2.5">
        <Field label={tr("Rights *")}>
          <select className={inputCls} value={md.rights ?? ""} onChange={(e) => set("rights", e.target.value)}>
            <option value="">{tr("Choose…")}</option>
            {RIGHTS.map((r) => <option key={r} value={r}>{tr(r)}</option>)}
          </select>
        </Field>
        <Field label={tr("Rights statement (URI)")}>
          <select className={inputCls} value={md.rights_uri ?? ""} onChange={(e) => set("rights_uri", e.target.value || undefined)}>
            <option value="">{tr("None")}</option>
            {vocab?.rights.map((r) => <option key={r.uri} value={r.uri}>{r.label}</option>)}
          </select>
        </Field>
        <Field label={tr("Genre / form (LCGFT, ; separated)")}>
          <input className={inputCls} list="lcgft" value={list("genre")} onChange={(e) => setList("genre", e.target.value)} />
          <datalist id="lcgft">{vocab?.genre.map((g) => <option key={g} value={g} />)}</datalist>
        </Field>
        <Field label={tr("Collection")}><input className={inputCls} value={md.collection ?? ""} onChange={(e) => set("collection", e.target.value)} /></Field>
        <Field label={tr("Physical location")}><input className={inputCls} value={md.physical_location ?? ""} onChange={(e) => set("physical_location", e.target.value)} placeholder={tr("Shelf B-14, box 3")} /></Field>
        {item.type === "object" && (
          <>
            <Field label={tr("Dimensions (as measured)")}><input className={inputCls} value={md.dimensions ?? ""} onChange={(e) => set("dimensions", e.target.value)} placeholder={tr("H 24 cm × Ø 17 cm")} /></Field>
            <Field label={tr("Material")}><input className={inputCls} value={md.material ?? ""} onChange={(e) => set("material", e.target.value)} placeholder={tr("Terracotta")} /></Field>
            <Field label={tr("Technique")}><input className={inputCls} value={md.technique ?? ""} onChange={(e) => set("technique", e.target.value)} placeholder={tr("Wheel-thrown, painted")} /></Field>
            <Field label={tr("Object number")}><input className={inputCls} value={md.object_number ?? ""} onChange={(e) => set("object_number", e.target.value)} /></Field>
          </>
        )}
        {item.type === "map" ? (
          <Field label={tr("Scale")}><input className={inputCls} value={md.scale ?? ""} onChange={(e) => set("scale", e.target.value)} placeholder="1:50,000" /></Field>
        ) : (
          <Field label={tr("Condition")}><input className={inputCls} value={md.condition ?? ""} onChange={(e) => set("condition", e.target.value)} placeholder={item.type === "object" ? tr("Chipped rim, repaired base") : tr("Water damage pp. 180–196")} /></Field>
        )}
      </div>
      <fieldset className={`m-0 flex flex-col gap-2 rounded-[10px] border p-3 ${md.access_level && md.access_level !== "open" ? "border-[#E0A13D] bg-[#FFFBF2]" : "border-line"}`}>
        <legend className="px-1 text-xs font-semibold text-ink">{tr("Access")}</legend>
        <div className="flex gap-1.5" role="radiogroup" aria-label={tr("Access level")}>
          {(["open", "restricted", "closed"] as const).map((l) => (
            <button key={l} role="radio" aria-checked={(md.access_level ?? "open") === l} onClick={() => set("access_level", l)}
              className={`h-9 flex-1 rounded-lg border text-[13px] capitalize ${(md.access_level ?? "open") === l ? "border-accent bg-accent-soft font-semibold text-accent" : "border-[#D5D9E0]"}`}>{tr(l[0].toUpperCase() + l.slice(1))}</button>
          ))}
        </div>
        <span className="text-[11px] text-muted">{{ open: tr("Record and files can be published."), restricted: tr("Record is public; files leave the archive only from a Redacted version."), closed: tr("Nothing is exported or pushed.") }[md.access_level ?? "open"]}</span>
        {md.access_level && md.access_level !== "open" && (
          <div className="grid grid-cols-[120px_1fr] gap-2">
            <Field label={tr("Until (embargo)")}><input className={inputCls} value={md.access_until ?? ""} onChange={(e) => set("access_until", e.target.value)} placeholder="2045" /></Field>
            <Field label={tr("Reason (MARC 506)")}><input className={inputCls} value={md.access_reason ?? ""} onChange={(e) => set("access_reason", e.target.value)} placeholder={tr("Personal data")} /></Field>
          </div>
        )}
      </fieldset>
      {md.ark && <span className="font-mono text-xs text-muted">{tr("ARK:")}{" "}{md.ark}</span>}
      <div className="sticky bottom-0 flex items-center gap-3 bg-white py-2">
        <span className={`mr-auto text-xs ${missing.length ? "text-bad" : "text-ok"}`}>{missing.length ? tr("Required for export: {v0}", { v0: missing.join(", ") }) : saved ? tr("Saved ✓") : tr("Ready for export")}</span>
        <Button onClick={save} disabled={saving}>{saving ? tr("Saving…") : tr("Save metadata")}</Button>
      </div>
    </div>
  );
}

function OcrPanel({ item, page, aiEnabled }: { item: Item; page: number; aiEnabled: boolean }) {
  const ai = useAiConfirm();
  const [check, setCheck] = useState<{ text: string; changes: { from: string; to: string }[]; confidence?: string; unchanged: boolean } | null>(null);
  const [charge, setCharge] = useState<AiCharge | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiErr, setAiErr] = useState<string | null>(null);
  const v = [...item.versions].reverse().find((x) => x.pages.some((p) => p.ocr_text));
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const [local, setLocal] = useState<Item | null>(null);
  const cur = (local ?? item);
  const cv = cur.versions.find((x) => x.number === v?.number);
  const p = cv?.pages[Math.min(page, (cv?.pages.length ?? 1) - 1)];
  // overnight AI check results for this item (Library → AI check overnight)
  const [night, setNight] = useState<{ pages: Record<string, any>; pending: boolean } | null>(null);
  useEffect(() => {
    if (!aiEnabled) return;
    const load = () => call<any>("ai.batch_results", { id: item.id }).then(setNight).catch(() => {});
    void load();
    return onEngineEvent((ev) => { if (ev.event === "ai.batch") void load(); });
  }, [item.id, aiEnabled, local]);
  useEffect(() => { setEditing(false); setLocal(null); setCheck(null); }, [page, item.id]);
  if (!v || !cv || !p) return <p className="text-sm text-muted">{tr("No OCR yet. Use “OCR Khmer + English” under the viewer.")}</p>;
  const pdf = cv.derivatives.find((d) => d.role === "pdf");
  const corrected = p.extra?.ocr_machine !== undefined;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="ok">{pdf?.extra?.langs ?? tr("khm+eng")}</Badge>
        <Badge tone="plain">{tr("Page")}{" "}{p.seq}{" "}{tr("confidence")}{" "}{p.ocr_conf ?? "—"}%</Badge>
        {corrected && <Badge tone="accent">{tr("Corrected by staff")}</Badge>}
        {pdf && <Badge tone="plain">{tr("PDF")}{" "}{(pdf.bytes / 1e6).toFixed(1)}{" "}{tr("MB")}</Badge>}
        {!editing && aiEnabled && (
          <Button variant="secondary" className="ml-auto !h-8" disabled={aiBusy} onClick={() => ai.ask("page_check", item.id, async () => {
            setAiBusy(true); setAiErr(null);
            try {
              const r = await call<any>("ai.ocr_check", { id: item.id, version: cv.number, pages: [p.seq ?? 1] });
              setCharge(r); setCheck(r.pages[0] ?? null);
            } catch (e: any) { setAiErr(String(e?.message ?? e)); } finally { setAiBusy(false); }
          }, [p.seq ?? 1]).catch((e) => setAiErr(String(e?.message ?? e)))}>{aiBusy ? tr("Checking…") : tr("Check with AI")}</Button>
        )}
        {!editing && <Button variant="secondary" className={aiEnabled ? "!h-8" : "ml-auto !h-8"} onClick={() => { setText(p.ocr_text ?? ""); setEditing(true); }}>{tr("Correct text")}</Button>}
      </div>
      <AiConfirm pending={ai.pending} clear={ai.clear} />
      {aiErr && <p className="m-0 text-xs text-bad">{aiErr}</p>}
      {!check && !editing && p && night?.pages[p.id] && (() => {
        const n = night.pages[p.id];
        return (
          <div className="flex flex-col gap-2 rounded-[10px] border border-[#C9D6F5] p-3 text-[13px]">
            <span className="text-xs text-muted">{tr("Overnight AI check")}</span>
            {n.unchanged ? <span>{tr("The AI found nothing to correct on this page.")}</span> : (
              <>
                <span className="font-semibold">{n.changes.length === 1 ? tr("The AI suggests 1 correction (confidence: {v0}).", { v0: n.confidence ?? "?" }) : tr("The AI suggests {v0} corrections (confidence: {v1}).", { v0: n.changes.length, v1: n.confidence ?? "?" })}</span>
                <ul className="m-0 flex list-none flex-col gap-1 p-0 font-khmer">{n.changes.slice(0, 12).map((c: any, i: number) => <li key={i}><s className="text-muted">{c.from}</s> → {c.to}</li>)}</ul>
                <div><Button className="!h-8" onClick={() => { setText(n.text); setEditing(true); }}>{tr("Review and save")}</Button></div>
              </>
            )}
          </div>
        );
      })()}
      {!check && !editing && night?.pending && !(p && night.pages[p.id]) && <p className="m-0 text-xs text-muted">{tr("An overnight AI check of this item is on its way.")}</p>}
      {check && !editing && (
        <div className="flex flex-col gap-2 rounded-[10px] border border-[#C9D6F5] p-3 text-[13px]">
          {check.unchanged ? <span>{tr("The AI found nothing to correct on this page.")}</span> : (
            <>
              <span className="font-semibold">{check.changes.length === 1 ? tr("The AI suggests 1 correction (confidence: {v0}).", { v0: check.confidence ?? "?" }) : tr("The AI suggests {v0} corrections (confidence: {v1}).", { v0: check.changes.length, v1: check.confidence ?? "?" })}</span>
              <ul className="m-0 flex list-none flex-col gap-1 p-0 font-khmer">
                {check.changes.slice(0, 12).map((c, i) => <li key={i}><s className="text-muted">{c.from}</s> → {c.to}</li>)}
              </ul>
              <div className="flex gap-2">
                <Button className="!h-8" onClick={() => { setText(check.text); setEditing(true); setCheck(null); }}>{tr("Review and save")}</Button>
                <Button variant="ghost" className="!h-8" onClick={() => setCheck(null)}>{tr("Dismiss")}</Button>
              </div>
            </>
          )}
          <AiCharged r={charge} />
        </div>
      )}
      {editing ? (
        <>
          <textarea aria-label={tr("OCR text of page {v0}", { v0: p.seq })} value={text} onChange={(e) => setText(e.target.value)} rows={18}
            className="rounded-[10px] border border-accent bg-white p-3.5 font-khmer text-[15px] leading-[1.9] outline-none" />
          <div className="flex items-center gap-2">
            <Button disabled={saving} onClick={async () => { setSaving(true); try { setLocal(await call<Item>("ocr.correct", { id: item.id, file_id: p.id, text })); setEditing(false); } finally { setSaving(false); } }}>
              {saving ? tr("Saving…") : tr("Save correction")}
            </Button>
            <Button variant="ghost" onClick={() => setEditing(false)}>{tr("Cancel")}</Button>
          </div>
          <p className="m-0 text-xs text-muted">{tr("The corrected text is used for search, the full text, the eLibrary and the PDF's hidden text layer (words stay in place). The machine OCR is kept.")}</p>
        </>
      ) : (
        <div className="max-h-[560px] overflow-auto rounded-[10px] border border-line bg-[#FAFAFB] p-3.5 font-khmer text-[15px] leading-[1.9] whitespace-pre-line">{p.ocr_text?.trim() || tr("(no text on this page)")}</div>
      )}
    </div>
  );
}

function VersionsPanel({ item, onVerify }: { item: Item; onVerify: () => void }) {
  return (
    <div className="flex flex-col gap-2.5">
      {[...item.versions].reverse().map((v) => {
        const pdf = v.derivatives.find((d) => d.role === "pdf");
        return (
          <div key={v.id} className={`flex flex-col gap-1 rounded-[10px] border p-3 ${v.kind === "original" ? "border-[#F0D2A8] bg-[#FFFAF2]" : "border-line"}`}>
            <span className="text-sm font-semibold">
              v{v.number} · {v.kind === "original" ? tr("Original capture · locked") : versionLabel(v.label)}
            </span>
            <span className="text-xs text-muted">
              {v.pages.length}{" "}{tr("pages")}{pdf ? tr(" · PDF") : ""}
              {v.params?.from_version ? tr(" · from v{v0}", { v0: v.params.from_version }) : ""} · {new Date(v.created_at).toLocaleString()}
            </span>
            {v.params?.options && (
              <span className="text-xs text-muted">
                {Object.entries(v.params.options).filter(([, x]) => x && x !== 1).map(([k]) => k).join(", ")}
              </span>
            )}
          </div>
        );
      })}
      <Button variant="secondary" onClick={onVerify}>{tr("Verify checksums")}</Button>
    </div>
  );
}


/** Original (v1) page order + discarding mis-captures. Discard is only possible while the
 *  item is a draft (no processed versions); reordering re-applies to the next enhancement. */
function PagesPanel({ item, onChanged }: { item: Item; onChanged: (i: Item) => void }) {
  const pages = item.versions[0].pages;
  const [order, setOrder] = useState(pages.map((p) => p.id));
  const [drag, setDrag] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => setOrder(pages.map((p) => p.id)), [pages.map((p) => p.id).join()]);
  const draft = item.versions.length === 1;
  const byId = Object.fromEntries(pages.map((p) => [p.id, p]));
  const changed = order.join() !== pages.map((p) => p.id).join();
  const move = (id: string, to: number) => setOrder((o) => { const n = o.filter((x) => x !== id); n.splice(to, 0, id); return n; });

  return (
    <div className="flex flex-col gap-3">
      <p className="m-0 text-xs leading-relaxed text-muted">
        {tr("Drag to reorder the original pages")}{draft ? tr(", or discard a mis-capture") : ""}. {draft ? "" : tr("Processed items keep their originals locked; re-run Enhance after reordering.")}
      </p>
      <ol className="m-0 grid list-none grid-cols-3 gap-2.5 p-0">
        {order.map((id, i) => {
          const p = byId[id];
          if (!p) return null;
          return (
            <li
              key={id}
              draggable
              onDragStart={() => setDrag(id)}
              onDragOver={(e) => { e.preventDefault(); if (drag && drag !== id) move(drag, i); }}
              onDragEnd={() => setDrag(null)}
              className={`flex flex-col gap-1 rounded-lg border p-1.5 ${drag === id ? "border-accent opacity-60" : "border-line"}`}
            >
              <img src={thumbUrl(p.display_path ?? p.path, 360)} alt={tr("Original page {v0}", { v0: i + 1 })} className="h-28 w-full rounded object-cover" draggable={false} />
              <div className="flex items-center justify-between text-xs">
                <span>{i + 1}</span>
                <span className="flex gap-1">
                  <button aria-label={tr("Move page {v0} earlier", { v0: i + 1 })} disabled={i === 0} onClick={() => move(id, i - 1)} className="h-7 w-7 rounded border border-line">‹</button>
                  <button aria-label={tr("Move page {v0} later", { v0: i + 1 })} disabled={i === order.length - 1} onClick={() => move(id, i + 1)} className="h-7 w-7 rounded border border-line">›</button>
                  {draft && (
                    <button aria-label={tr("Discard page {v0}", { v0: i + 1 })} className="h-7 rounded border border-[#F3CFCF] px-1.5 text-bad"
                      onClick={async () => { try { onChanged(await call("item.discard_page", { id: item.id, file_id: id, reason: "discarded in Pages tab" })); } catch (e: any) { setErr(String(e?.message ?? e)); } }}>
                      {tr("Discard")}
                    </button>
                  )}
                </span>
              </div>
            </li>
          );
        })}
      </ol>
      {err && <p className="m-0 text-xs text-bad">{err}</p>}
      {changed && (
        <div className="flex gap-2">
          <Button onClick={async () => onChanged(await call("item.reorder", { id: item.id, file_ids: order }))}>{tr("Save page order")}</Button>
          <Button variant="ghost" onClick={() => setOrder(pages.map((p) => p.id))}>{tr("Undo")}</Button>
        </div>
      )}
    </div>
  );
}


function AiRestoreCard({ item, source, busy, onRun }: { item: Item; source: Version; busy: boolean; onRun: (scale: number) => void }) {
  const [st, setSt] = useState<any>(null);
  const [scale, setScale] = useState(2);
  useEffect(() => { call("ai.status").then(setSt); }, []);
  if (!st) return null;
  return (
    <div className="flex flex-wrap items-center gap-2.5 rounded-xl border border-[#F0D2A8] bg-[#FFFAF2] p-4 text-[13px]">
      <div className="mr-auto flex flex-col gap-0.5">
        <span className="text-[15px] font-semibold">{tr("AI restoration (opt-in)")}</span>
        <span className="text-[#6B4A1C]">{tr("Sharper, cleaner copy of v")}{source.number}{" "}{tr("as a separate “AI restored” version. The AI invents fine detail — keep it for viewing, not as evidence.")}</span>
      </div>
      {st.installed ? (
        <>
          <select aria-label={tr("Upscale")} value={scale} onChange={(e) => setScale(+e.target.value)} className="h-10 rounded-lg border border-[#D5D9E0] bg-white px-2">
            <option value={2}>×2</option>
            <option value={4}>×4</option>
          </select>
          <Button variant="dark" className="!h-10" disabled={busy || source.kind === "ai-restored"} onClick={() => onRun(scale)}>{tr("Create v")}{item.versions.length + 1}{" "}{tr("(AI)")}</Button>
        </>
      ) : (
        <span className="text-muted">{tr("Install the model in Settings → AI photo restoration.")}</span>
      )}
    </div>
  );
}


/** The catalogue record exactly as it will be exported: MARC21 (MarcEdit-style) or BIBFRAME (Turtle). */
function RecordPanel({ item, settings }: { item: Item; settings: Settings | null }) {
  const [fmt, setFmt] = useState<"marc" | "bibframe">("marc");
  const [text, setText] = useState<string>("");
  useEffect(() => {
    call<{ text: string }>("records.preview", { id: item.id, format: fmt, org_code: settings?.marcOrgCode || "LexiCore", base_url: settings?.publicBaseUrl || undefined })
      .then((r) => setText(r.text)).catch((e) => setText(String(e?.message ?? e)));
  }, [item.id, item.updated_at, fmt]);
  return (
    <div className="flex flex-col gap-3">
      <div role="radiogroup" aria-label={tr("Record format")} className="flex gap-1 self-start rounded-[10px] bg-[#E7EAF0] p-1">
        {(["marc", "bibframe"] as const).map((f) => (
          <button key={f} role="radio" aria-checked={fmt === f} onClick={() => setFmt(f)}
            className={`h-8 rounded-lg px-3 text-[13px] ${fmt === f ? "bg-white font-semibold" : "text-[#4A5263]"}`}>
            {f === "marc" ? tr("MARC21") : tr("BIBFRAME 2.0")}
          </button>
        ))}
      </div>
      <pre className="m-0 max-h-[620px] overflow-auto rounded-[10px] border border-line bg-[#FAFAFB] p-3.5 font-mono text-[12px] leading-[1.6] whitespace-pre-wrap">{text}</pre>
      <p className="m-0 text-xs text-muted">{tr("Generated from the metadata — edit the Metadata tab and this updates. Set the organisation code in Settings.")}</p>
    </div>
  );
}

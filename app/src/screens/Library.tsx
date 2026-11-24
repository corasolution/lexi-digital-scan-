import { tr } from "../i18n";
import { useEffect, useMemo, useState } from "react";
import type { Route } from "../App";
import { StatusBadge } from "../components/Governance";
import { Badge, Button, Field, Icon, inputCls } from "../components/ui";
import { call, thumbUrl, hubMode, isTauri, pickFiles, pickSavePath, reveal } from "../lib/engine";
import { useLeases } from "../components/Lease";
import { ProvisionalItems } from "../components/HubOffline";
import { TYPE_LABEL, type ItemSummary, type ItemType } from "../lib/types";

const FILTERS: (ItemType | "all")[] = ["all", "photo", "book", "map", "document", "pdf", "object"];
const TONE: Record<ItemType, string> = { photo: "#B9BCC2", book: "#D9CDB5", map: "#C9D6C2", document: "#DCDFE5", pdf: "#DCDFE5", object: "#E7EAF0" };

export default function Library({ go, aiEnabled = false, offline = false }: { go: (r: Route) => void; aiEnabled?: boolean; offline?: boolean }) {
  const leases = useLeases(hubMode);
  const [items, setItems] = useState<ItemSummary[]>([]);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<ItemType | "all">("all");
  const [creating, setCreating] = useState<null | "scan" | "import">(null);
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [queued, setQueued] = useState<string | null>(null);
  const toggle = (id: string) => setSel((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const enqueue = async (steps: string[]) => {
    const r = await call("jobs.enqueue", { ids: [...sel], steps });
    setQueued(tr("{v0} jobs queued", { v0: r.jobs.length }));
    setSel(new Set());
  };

  // overnight AI for the selected items at half the credits, results within a day: the OCR page check,
  // or Dublin Core suggestions + a Khmer/English summary per item (v1.21)
  const [overnight, setOvernight] = useState<{ pages: number; items: number } | null>(null);
  const askOvernight = async () => {
    let pages = 0, items = 0;
    for (const id of sel) {
      const e = await call<{ calls: number }>("ai.estimate", { task: "page_check", id }).catch(() => ({ calls: 0 }));
      pages += e.calls;
      if (e.calls > 0) items += 1;
    }
    setOvernight({ pages, items });
  };
  const sendOvernight = async (task: "page_check" | "catalogue") => {
    setOvernight(null);
    try {
      const r = await call<{ pages: number; items?: number; skipped: { title: string }[] }>("ai.batch_submit", { ids: [...sel], task });
      const head = task === "catalogue" ? tr("{v0} items sent for overnight metadata + summaries", { v0: r.items ?? 0 })
        : tr("{v0} pages sent for the overnight AI check", { v0: r.pages });
      setQueued(head + (r.skipped.length ? " · " + tr("{v0} items skipped (no OCR, or not open)", { v0: r.skipped.length }) : ""));
      setSel(new Set());
    } catch (e: any) { setQueued(String(e?.message ?? e)); }
  };

  const load = async () => {
    if (offline) return setLoading(false);   // capture-only mode: the catalogue is on the hub
    setLoading(true);
    try {
      setItems(await call<ItemSummary[]>("item.list", { q: q || undefined }));
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    const t = setTimeout(load, q ? 250 : 0);
    return () => clearTimeout(t);
  }, [q, offline]);

  const counts = useMemo(() => {
    const c: Record<string, number> = { photo: 0, book: 0, map: 0, document: 0, pdf: 0, object: 0 };
    items.forEach((i) => (c[i.type] += 1));
    return c;
  }, [items]);
  const shown = filter === "all" ? items : items.filter((i) => i.type === filter);
  const pages = items.reduce((a, i) => a + i.page_count, 0);
  const needMeta = items.filter((i) => i.missing.length).length;

  return (
    <div className="flex flex-col gap-5 px-8 py-7">
      <header className="flex flex-wrap items-center gap-3.5">
        <div className="mr-auto flex flex-col gap-1">
          <h1 className="m-0 text-[26px] font-bold">{tr("Archive library")}</h1>
          {!offline && <span className="text-sm text-muted">
            {items.length}{" "}{tr("items ·")}{" "}{pages}{" "}{tr("pages ·")}{" "}{needMeta}{" "}{tr("waiting for metadata")}
          </span>}
        </div>
        {!offline && <label className="flex h-11 min-w-[300px] items-center gap-2 rounded-[10px] border border-[#D5D9E0] bg-white px-3">
          {Icon.search("text-muted")}
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={tr("Search title, OCR text, ស្វែងរក…")}
            aria-label={tr("Search the archive")}
            className="flex-1 bg-transparent text-sm outline-none"
          />
        </label>}
        {isTauri && !offline && (
          <Button variant="secondary" onClick={() => setCreating("import")}>
            {Icon.upload()}{" "}{tr("Import files")}
          </Button>
        )}
        <Button onClick={() => setCreating("scan")}>{Icon.plus()}{" "}{offline ? tr("New scan (provisional)") : tr("New scan")}</Button>
      </header>

      {hubMode && <ProvisionalItems go={go} />}

      {offline ? (
        <div className="rounded-xl border border-dashed border-line bg-white px-6 py-10 text-center text-sm text-muted">
          {tr("The archive's catalogue is on the Lexi Hub. It shows here again as soon as the hub can be reached.")}
        </div>
      ) : (<>
      <div className="grid grid-cols-5 gap-3.5">
        {[
          [tr("Photos"), counts.photo],
          [tr("Books"), counts.book],
          [tr("Maps"), counts.map],
          [tr("Documents & PDFs"), counts.document + counts.pdf],
          [tr("3D objects"), counts.object],
        ].map(([l, n]) => (
          <div key={l} className="flex flex-col gap-1.5 rounded-xl border border-line bg-white p-4">
            <span className="text-[13px] text-muted">{l}</span>
            <span className="text-2xl font-bold">{n}</span>
          </div>
        ))}
      </div>

      <div role="tablist" aria-label={tr("Filter by type")} className="flex flex-wrap gap-2">
        {FILTERS.map((f) => (
          <button
            key={f}
            role="tab"
            aria-selected={filter === f}
            onClick={() => setFilter(f)}
            className={`h-[38px] rounded-full border px-4 text-[13px] ${filter === f ? "border-ink bg-ink font-semibold text-white" : "border-[#D5D9E0] bg-white text-[#2A303C]"}`}
          >
            {f === "all" ? tr("All items") : f === "object" ? tr("3D objects") : TYPE_LABEL[f] + "s"}
          </button>
        ))}
      </div>

      {(sel.size > 0 || queued) && (
        <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2.5 rounded-xl bg-ink px-4 py-3 text-sm text-white shadow-lg">
          {sel.size > 0 ? (
            <>
              <span className="mr-auto font-semibold">{sel.size}{" "}{tr("selected")}</span>
              <Button variant="secondary" className="!h-9" onClick={() => enqueue(["enhance", "ocr"])}>{tr("Enhance + OCR")}</Button>
              <Button variant="secondary" className="!h-9" onClick={() => enqueue(["enhance"])}>{tr("Enhance only")}</Button>
              <Button variant="secondary" className="!h-9" onClick={() => enqueue(["ocr"])}>{tr("OCR only")}</Button>
              <PlaceIn ids={[...sel]} onDone={(m) => { setQueued(m); setSel(new Set()); }} />
              <Button variant="secondary" className="!h-9" onClick={async () => { const r = await call<any>("labels.pdf", { item_ids: [...sel], dest: (await pickSavePath("labels.pdf", "pdf")) ?? undefined }); void reveal(r.path); setQueued(tr("{v0} labels saved to {v1}", { v0: r.labels, v1: r.path })); }}>{tr("Labels")}</Button>
              {aiEnabled && <Button variant="secondary" className="!h-9" onClick={() => void askOvernight()}>{tr("AI overnight (½ price)")}</Button>}
              <Button className="!h-9" onClick={() => go({ name: "export", ids: [...sel] })}>{tr("Export…")}</Button>
              <Button variant="ghost" className="!h-9 !text-white" onClick={() => setSel(new Set())}>{tr("Clear")}</Button>
            </>
          ) : (
            <>
              <span className="mr-auto">{queued}{" "}{tr("— runs in the background.")}</span>
              <Button variant="secondary" className="!h-9" onClick={() => go({ name: "queue" })}>{tr("Open queue")}</Button>
              <Button variant="ghost" className="!h-9 !text-white" onClick={() => setQueued(null)}>{tr("Dismiss")}</Button>
            </>
          )}
        </div>
      )}
      {overnight && (
        <div className="flex flex-col gap-2 rounded-[10px] border border-[#C9D6F5] bg-white px-3 py-2.5 text-[13px]">
          {overnight.pages === 0 ? <span>{tr("None of the selected items has OCR text yet — run OCR first.")}</span> : (
            <>
              <span className="text-muted">{tr("Half the usual credits. Results come back within a day; nothing is saved until you review it on each item.")}</span>
              <div className="flex flex-wrap items-center gap-2">
                <span className="mr-auto">{tr("Check the OCR of {v0} pages against the page images — about {v1} credits", { v0: overnight.pages, v1: Math.round(overnight.pages * 3 / 2) })}</span>
                <button className="h-8 rounded-lg bg-accent px-3 text-xs font-semibold text-white" onClick={() => void sendOvernight("page_check")}>{tr("Check pages")}</button>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="mr-auto">{tr("Suggest metadata and a Khmer + English summary for {v0} items — about {v1} credits", { v0: overnight.items, v1: overnight.items * 20 })}</span>
                <button className="h-8 rounded-lg bg-accent px-3 text-xs font-semibold text-white" onClick={() => void sendOvernight("catalogue")}>{tr("Suggest metadata")}</button>
              </div>
            </>
          )}
          <button className="self-end h-8 px-2 text-xs text-muted" onClick={() => setOvernight(null)}>{tr("Cancel")}</button>
        </div>
      )}

      {!loading && shown.length === 0 && (
        <div className="rounded-xl border border-dashed border-[#C9CED8] bg-white p-10 text-center text-sm text-muted">
          {q ? tr("No items match your search.") : tr("No items yet. Start with New scan, or import existing photos and PDFs.")}
        </div>
      )}

      <div className="grid grid-cols-[repeat(auto-fill,minmax(230px,1fr))] gap-4">
        {shown.map((it) => (
          <div key={it.id} className={`relative flex flex-col overflow-hidden rounded-xl border bg-white ${sel.has(it.id) ? "border-accent ring-2 ring-accent" : "border-line hover:border-[#B9C3D6]"}`}>
          <label className="absolute top-2 left-2 z-[1] flex h-9 w-9 items-center justify-center rounded-lg bg-white/90 shadow">
            <input type="checkbox" className="h-[18px] w-[18px]" checked={sel.has(it.id)} onChange={() => toggle(it.id)} aria-label={tr("Select {v0}", { v0: it.title ?? it.accession })} />
          </label>
          <button
            onClick={() => (sel.size ? toggle(it.id) : go({ name: "item", itemId: it.id }))}
            className="flex flex-col text-left"
          >
            <div className="relative h-[160px]" style={{ background: TONE[it.type] }}>
              {it.cover_path && <img src={thumbUrl(it.cover_path, 360)} alt="" className={`h-full w-full ${it.type === "object" ? "object-contain" : "object-cover"}`} loading="lazy" />}
              <div className="absolute inset-x-2.5 bottom-2.5 flex justify-between">
                <span className="rounded-md bg-white px-2 py-0.5 text-[11px] font-semibold">{TYPE_LABEL[it.type]}</span>
                <span className="rounded-md bg-ink px-2 py-0.5 text-[11px] text-white">
                  {it.type === "object" ? (it.page_count ? tr("{v0} photos", { v0: it.page_count }) : tr("3D model")) : `${it.page_count} ${it.page_count === 1 ? tr("page") : tr("pages")}`}
                </span>
              </div>
            </div>
            <div className="flex flex-col gap-1.5 px-3.5 pt-3 pb-3.5">
              <span className="line-clamp-2 text-sm leading-snug font-semibold">{it.title || tr("Untitled")}</span>
              <span className="text-xs text-muted">
                {it.accession}
                {it.metadata.date ? ` · ${it.metadata.date}` : ""}
              </span>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {leases[it.id] && !leases[it.id].mine && <Badge tone="plain">✎ {leases[it.id].operator ? tr("{v0} by {v1}", { v0: leases[it.id].station, v1: leases[it.id].operator! }) : leases[it.id].station}</Badge>}
                <Badge tone="orig">{tr("Original v1")}</Badge>
                {it.latest_version > 1 && <Badge tone="accent">{it.type === "object" ? tr("Model") : tr("Enhanced")} v{it.latest_version}</Badge>}
                {it.has_pdf && <Badge tone="ok">{tr("PDF")}</Badge>}
                {it.status && it.status !== "draft" && <StatusBadge status={it.status} />}
                {it.missing.length > 0 && <Badge tone="bad">{tr("Metadata missing")}</Badge>}
              </div>
            </div>
          </button>
          </div>
        ))}
      </div>
      </>)}

      {creating && (
        <NewItemDialog
          mode={creating}
          onClose={() => setCreating(null)}
          onCreated={(id) => {
            setCreating(null);
            go(creating === "scan" ? { name: "scan", itemId: id } : { name: "item", itemId: id });
          }}
        />
      )}
    </div>
  );
}

function NewItemDialog({ mode, onClose, onCreated }: { mode: "scan" | "import"; onClose: () => void; onCreated: (id: string) => void }) {
  const [type, setType] = useState<ItemType>("book");
  const [has3d, setHas3d] = useState(true);
  useEffect(() => { call("engine.info").then((i) => setHas3d(!!i.features?.["3d"])); }, []);
  const [title, setTitle] = useState("");
  const [collection, setCollection] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      let files: string[] = [];
      if (mode === "import") {
        files = await pickFiles();
        if (!files.length) return setBusy(false);
      }
      const it = await call("item.create", { type, title: title || undefined, collection: collection || undefined, metadata: collection ? { collection } : {} });
      if (files.length) await call("item.add_files", { id: it.id, files });
      onCreated(it.id);
    } catch (e: any) {
      setErr(String(e?.message ?? e));
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center bg-[rgba(20,24,33,0.45)]" role="dialog" aria-modal="true" aria-label={tr("New item")}>
      <div className="flex w-[460px] flex-col gap-4 rounded-2xl bg-white p-6 shadow-2xl">
        <h2 className="m-0 text-lg font-bold">{mode === "scan" ? tr("New scan") : tr("Import files")}</h2>
        <div className="grid grid-cols-3 gap-2">
          {(Object.keys(TYPE_LABEL) as ItemType[]).filter((t) => t !== "object" || has3d).map((t) => (
            <button
              key={t}
              onClick={() => setType(t)}
              aria-pressed={type === t}
              className={`h-11 rounded-lg border text-[13px] ${type === t ? "border-accent bg-accent-soft font-semibold text-accent" : "border-[#D5D9E0]"}`}
            >
              {TYPE_LABEL[t]}
            </button>
          ))}
        </div>
        {type === "object" && (
          <p className="m-0 rounded-lg bg-accent-soft px-3 py-2 text-xs leading-relaxed text-[#1E3F8A]">
            {mode === "import"
              ? tr("Choose a 3D model from a scanning app (GLB, OBJ + MTL + textures, PLY, STL, USDZ, or the app's .zip).")
              : tr("You'll photograph the object from all sides (40–120 photos), then build the 3D model from them.")}
          </p>
        )}
        <Field label={tr("Title (you can fill this in later)")}>
          <input className={inputCls} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="ឧ. ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក" autoFocus />
        </Field>
        <Field label={tr("Collection")}>
          <input className={inputCls} value={collection} onChange={(e) => setCollection(e.target.value)} placeholder={tr("e.g. Ministry archive 1960–1975")} />
        </Field>
        {err && <p className="m-0 text-sm text-bad">{err}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>{tr("Cancel")}</Button>
          <Button onClick={submit} disabled={busy}>{mode === "scan" ? tr("Start scanning") : tr("Choose files…")}</Button>
        </div>
      </div>
    </div>
  );
}

function PlaceIn({ ids, onDone }: { ids: string[]; onDone: (msg: string) => void }) {
  const [units, setUnits] = useState<{ id: string; label: string }[] | null>(null);
  const open = async () => {
    const t = await call<any>("unit.tree");
    const out: { id: string; label: string }[] = [];
    const walk = (ns: any[], d: number) => ns.forEach((n) => { out.push({ id: n.id, label: `${"\u00a0\u00a0".repeat(d)}${n.reference_code.split("-").slice(2).join("-")} · ${n.title}` }); walk(n.children, d + 1); });
    walk(t.units, 0);
    setUnits(out);
  };
  if (!units) return <Button variant="secondary" className="!h-9" onClick={() => void open()}>{tr("Place in…")}</Button>;
  return (
    <select aria-label={tr("Place in unit")} autoFocus className="h-9 max-w-[260px] rounded-lg px-2 text-sm text-ink" defaultValue=""
      onChange={async (e) => { await call("unit.assign", { ids, unit_id: e.target.value || null }); onDone(tr("{v0} item(s) placed", { v0: ids.length })); setUnits(null); }}
      onBlur={() => setUnits(null)}>
      <option value="" disabled>{units.length ? tr("Choose fonds / series / file…") : tr("No units yet — create them in Arrangement")}</option>
      {units.map((u) => <option key={u.id} value={u.id}>{u.label}</option>)}
    </select>
  );
}

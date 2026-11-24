import { tr } from "../i18n";
import { trMsg } from "../i18n/messages";
import { useEffect, useMemo, useState } from "react";
import type { Route } from "../App";
import { Badge, Button, Icon } from "../components/ui";
import { call, isTauri, loadSettings, pickFolder, pickSavePath, reveal, type Settings } from "../lib/engine";
import { TYPE_LABEL, type ItemSummary } from "../lib/types";

interface Check { id: string; accession: string; title: string | null; ok: boolean; problems: string[] }
interface Result { batch_id: string; zip: string; exported: number; skipped: Check[]; bytes: number }

export default function ExportScreen({ go, preselect }: { go: (r: Route) => void; preselect?: string[] }) {
  const [items, setItems] = useState<ItemSummary[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set(preselect ?? []));
  const [checks, setChecks] = useState<Record<string, Check>>({});
  const [opts, setOpts] = useState({ include_pdf: true, include_images: true, include_text: true, include_masters: false, pdfa: false, prefer_ai: false, records_only: false, iiif_tiles: "auto" as "auto" | "all" | "none" });
  const [formats, setFormats] = useState<string[]>(["dc", "mets", "marc", "bibframe"]);
  const [recFile, setRecFile] = useState<string | null>(null);
  const [pdfaOk, setPdfaOk] = useState(false);
  useEffect(() => { call("engine.info").then((i) => setPdfaOk(!!i.pdfa)); }, []);
  const [dest, setDest] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [push, setPush] = useState<{ busy: boolean; result?: any; err?: string }>({ busy: false });
  const [replicas, setReplicas] = useState<{ id: string; name: string; reachable: boolean }[]>([]);
  const [source, setSource] = useState("");
  useEffect(() => { call<any[]>("storage.targets").then(setReplicas).catch(() => setReplicas([])); }, []);
  useEffect(() => { loadSettings().then(setSettings); }, []);
  const canPush = !!(settings?.elibraryUrl && settings?.elibraryToken);
  const sendToElibrary = async (dry: boolean) => {
    if (!result) return;
    setPush({ busy: true });
    try {
      const r = await call("export.push", { zip: result.zip, url: settings!.elibraryUrl, token: settings!.elibraryToken, dry_run: dry });
      setPush({ busy: false, result: r });
    } catch (e: any) {
      setPush({ busy: false, err: String(e?.message ?? e) });
    }
  };

  useEffect(() => {
    call<ItemSummary[]>("item.list").then((xs) => {
      setItems(xs);
      if (!preselect?.length) setSelected(new Set(xs.filter((x) => !x.missing.length).map((x) => x.id)));
    });
  }, []);
  useEffect(() => {
    const ids = [...selected];
    if (!ids.length) return setChecks({});
    call<Check[]>("export.validate", { ids }).then((cs) => setChecks(Object.fromEntries(cs.map((c) => [c.id, c]))));
  }, [selected]);

  const ready = useMemo(() => [...selected].filter((id) => checks[id]?.ok), [selected, checks]);
  const blocked = [...selected].length - ready.length;
  const toggle = (id: string) => setSelected((s) => {
    const n = new Set(s);
    n.has(id) ? n.delete(id) : n.add(id);
    return n;
  });

  const run = async () => {
    setBusy(true);
    setErr(null);
    setResult(null);
    try {
      const common = { ids: ready, dest_dir: dest ?? undefined, formats, org_code: settings?.marcOrgCode || "LexiCore", base_url: settings?.publicBaseUrl || undefined };
      setResult(source
        ? await call<Result>("storage.dip", { ...common, target: source, include_masters: opts.include_masters })
        : await call<Result>("export.run", { ...common, ...opts }));
    } catch (e: any) {
      setErr(String(e?.message ?? e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col">
      <header className="flex items-center gap-3.5 border-b border-line bg-white px-7 py-4">
        <div className="mr-auto flex flex-col gap-0.5">
          <span className="text-xs text-muted">{tr("BagIt package · Dublin Core · METS · MARC21 · BIBFRAME 2.0")}</span>
          <h1 className="m-0 text-xl font-bold">{tr("Export to Lexi eLibrary, Koha, Alma & others")}</h1>
        </div>
      </header>

      <div className="flex flex-wrap gap-5 px-7 py-6">
        <section aria-label={tr("Items")} className="min-w-0 flex-[999_1_560px] overflow-hidden rounded-xl border border-line bg-white">
          <div className="flex items-center gap-2.5 border-b border-line px-4.5 px-5 py-3.5">
            <span className="mr-auto font-semibold">{selected.size}{" "}{tr("selected ·")}{" "}{ready.length}{" "}{tr("ready")}</span>
            <Button variant="secondary" className="!h-9" onClick={() => setSelected(new Set(items.map((i) => i.id)))}>{tr("Select all")}</Button>
            <Button variant="secondary" className="!h-9" onClick={() => setSelected(new Set())}>{tr("Clear")}</Button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] border-collapse text-[13px]">
              <thead>
                <tr className="bg-[#FAFAFB] text-left text-muted">
                  <th className="w-10 px-5 py-2.5"><span className="sr-only">{tr("Select")}</span></th>
                  <th className="py-2.5 font-semibold">{tr("Item")}</th>
                  <th className="px-3 py-2.5 font-semibold">{tr("Type")}</th>
                  <th className="px-3 py-2.5 font-semibold">{tr("Version")}</th>
                  <th className="px-3 py-2.5 font-semibold">{tr("Pages")}</th>
                  <th className="px-5 py-2.5 font-semibold">{tr("Check")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((it) => {
                  const c = checks[it.id];
                  const on = selected.has(it.id);
                  return (
                    <tr key={it.id} className="border-t border-[#EEF0F3]">
                      <td className="px-5 py-3"><input type="checkbox" aria-label={tr("Select {v0}", { v0: it.title ?? it.accession })} className="h-[18px] w-[18px]" checked={on} onChange={() => toggle(it.id)} /></td>
                      <td className="py-3">
                        <button className="text-left font-medium hover:text-accent" onClick={() => go({ name: "item", itemId: it.id })}>{it.title || tr("Untitled")}</button>
                        <div className="text-xs text-muted">{it.accession}</div>
                      </td>
                      <td className="px-3 py-3">{TYPE_LABEL[it.type]}</td>
                      <td className="px-3 py-3">v{it.latest_version}{it.has_pdf ? tr(" · PDF") : ""}</td>
                      <td className="px-3 py-3 text-muted">{it.page_count}</td>
                      <td className="px-5 py-3">
                        {!on ? <span className="text-muted">—</span> : c?.ok ? <Badge tone="ok">{tr("Ready")}</Badge> : <Badge tone="bad">{c?.problems.map(trMsg).join(", ") ?? "…"}</Badge>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <aside aria-label={tr("Export settings")} className="flex max-w-[420px] flex-[1_1_340px] flex-col gap-4">
          <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-white p-4.5 p-5 text-[13px]">
            <span className="text-sm font-semibold">{tr("Include")}</span>
            {([
              ["include_pdf", "Searchable PDF (access copy)"],
              ["include_images", "Page images of the exported version"],
              ["include_text", "OCR full text + hOCR"],
              ["include_masters", "Original masters v1 (preservation, large)"],
            ] as const).map(([k, l]) => (
              <label key={k} className="flex min-h-8 items-center gap-2.5">
                <input type="checkbox" className="h-[18px] w-[18px]" checked={opts[k]} onChange={(e) => setOpts((o) => ({ ...o, [k]: e.target.checked }))} />
                {l}
              </label>
            ))}
            <label className={`flex min-h-8 items-center gap-2.5 ${pdfaOk ? "" : "opacity-50"}`}>
              <input type="checkbox" className="h-[18px] w-[18px]" disabled={!pdfaOk} checked={opts.pdfa} onChange={(e) => setOpts((o) => ({ ...o, pdfa: e.target.checked }))} />
              {tr("PDF/A-2b archival PDFs")}{" "}{pdfaOk ? "" : tr("(install Ghostscript to enable)")}
            </label>
            <label className="flex min-h-8 items-center gap-2.5">
              <input type="checkbox" className="h-[18px] w-[18px]" checked={opts.prefer_ai} onChange={(e) => setOpts((o) => ({ ...o, prefer_ai: e.target.checked }))} />
              {tr("Use AI-restored versions where they exist (marked ai_generated)")}
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-muted">{tr("Deep zoom (IIIF tiles)")}</span>
              <select className="h-10 rounded-[10px] border border-[#D5D9E0] bg-white px-3" value={opts.iiif_tiles}
                onChange={(e) => setOpts((o) => ({ ...o, iiif_tiles: e.target.value as "auto" | "all" | "none" }))}>
                <option value="auto">{tr("Maps and large images (4,000 px or more)")}</option>
                <option value="all">{tr("Every page image")}</option>
                <option value="none">{tr("None")}</option>
              </select>
              <span className="text-xs text-muted">{tr("Pre-cut 512 px tiles let the eLibrary viewer zoom into a large map without an image server.")}</span>
            </label>
            <span className="text-xs text-muted">{tr("SHA-256 checksums for every file are always included (BagIt manifest). Every PDF carries its Dublin Core record (XMP).")}</span>
          </div>
          <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-white p-5 text-[13px]">
            <span className="text-sm font-semibold">{tr("Catalogue formats")}</span>
            <div className="grid grid-cols-2 gap-2">
              {([["dc", "Dublin Core"], ["mets", "METS"], ["marc", "MARC21 (.mrc + MARCXML)"], ["bibframe", "BIBFRAME 2.0 (RDF + JSON-LD)"]] as const).map(([k, l]) => (
                <label key={k} className="flex min-h-8 items-center gap-2">
                  <input type="checkbox" className="h-[18px] w-[18px]" checked={formats.includes(k)}
                    onChange={(e) => setFormats((f) => (e.target.checked ? [...f, k] : f.filter((x) => x !== k)))} />
                  {l}
                </label>
              ))}
            </div>
            <label className="flex min-h-8 items-center gap-2.5">
              <input type="checkbox" className="h-[18px] w-[18px]" checked={opts.records_only} onChange={(e) => setOpts((o) => ({ ...o, records_only: e.target.checked }))} />
              {tr("Catalogue records only (no images / PDFs / 3D files)")}
            </label>
            {replicas.length > 0 && (
              <label className="flex flex-col gap-1">
                <span className="text-xs text-muted">{tr("Build the package from")}</span>
                <select className="h-10 rounded-[10px] border border-[#D5D9E0] bg-white px-3" value={source} onChange={(e) => setSource(e.target.value)}>
                  <option value="">{tr("This archive (working copy)")}</option>
                  {replicas.map((r) => <option key={r.id} value={r.id} disabled={!r.reachable}>{tr("Replica: {v0} (from the AIP)", { v0: r.name })}</option>)}
                </select>
                {source && <span className="text-xs text-muted">{tr("Rebuilt from the preservation copy and checked against its checksums — use this if the working archive is lost or suspect.")}</span>}
              </label>
            )}
            <span className="text-xs text-muted">{tr("Koha: Tools → Stage MARC records →")}{" "}<code>{tr("records.mrc")}</code>{tr(". Alma / FOLIO: MARCXML or BIBFRAME. DSpace: Dublin Core.")}</span>
            <div className="flex flex-wrap gap-2 border-t border-line pt-2.5">
              {([["mrc", "MARC file (.mrc)"], ["marcxml", "MARCXML"], ["bibframe", "BIBFRAME RDF"], ["jsonld", "BIBFRAME JSON-LD"]] as const).map(([f, l]) => (
                <Button key={f} variant="secondary" className="!h-9" disabled={!ready.length} onClick={async () => {
                  const ext = { mrc: "mrc", marcxml: "xml", bibframe: "rdf", jsonld: "jsonld" }[f];
                  const dest = (await pickSavePath(`lexi-records.${ext}`, ext)) ?? `${settings?.archiveRoot || "."}/exports/lexi-records.${ext}`;
                  const r = await call("records.export", { ids: ready, dest, format: f, org_code: settings?.marcOrgCode || "LexiCore", base_url: settings?.publicBaseUrl || undefined });
                  setRecFile(`${r.records} records → ${r.path}`);
                }}>{tr("Save")}{" "}{l}</Button>
              ))}
            </div>
            {recFile && <span className="break-all text-ok">{recFile}</span>}
          </div>
          <div className="flex flex-col gap-2 rounded-xl border border-line bg-white p-5 text-[13px]">
            <span className="text-sm font-semibold">{tr("Save to")}</span>
            <span className="break-all text-muted">{dest ?? tr("Archive › exports (default)")}</span>
            {isTauri && <Button variant="secondary" className="!h-9 self-start" onClick={async () => setDest(await pickFolder())}>{tr("Choose folder…")}</Button>}
          </div>
          {blocked > 0 && (
            <div className="rounded-xl border border-[#F3CFCF] bg-[#FFF7F7] px-4 py-3.5 text-[13px] leading-normal text-[#7E1F1F]">
              {blocked}{" "}{tr("selected")}{" "}{blocked === 1 ? tr("item is") : tr("items are")}{" "}{tr("missing required fields and will be skipped. Open the item to fix its metadata.")}
            </div>
          )}
          {err && <div role="alert" className="text-sm text-bad">{err}</div>}
          <Button className="!h-[50px] text-[15px]" disabled={busy || !ready.length} onClick={run}>
            {Icon.download()} {busy ? tr("Packaging…") : tr("Export {v0} ready {v1}", { v0: ready.length, v1: ready.length === 1 ? "item" : "items" })}
          </Button>
          {result && (
            <div className="flex flex-col gap-2 rounded-xl border border-[#BFE3CD] bg-ok-soft p-4 text-[13px] text-ok">
              <span className="font-semibold">{tr("Package ready ·")}{" "}{result.exported}{" "}{tr("items ·")}{" "}{(result.bytes / 1e6).toFixed(1)}{" "}{tr("MB")}</span>
              <span className="break-all">{result.zip}</span>
              {isTauri && <Button variant="secondary" className="!h-9 self-start" onClick={() => reveal(result.zip)}>{tr("Show in folder")}</Button>}
            </div>
          )}
          {result && (
            <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-white p-4 text-[13px]">
              <span className="text-sm font-semibold">{tr("Send to Lexi eLibrary")}</span>
              {canPush ? (
                <div className="flex gap-2">
                  <Button variant="secondary" className="!h-10 flex-1 whitespace-nowrap" disabled={push.busy} onClick={() => sendToElibrary(true)}>{tr("Dry run")}</Button>
                  <Button className="!h-10 flex-1 whitespace-nowrap" disabled={push.busy} onClick={() => sendToElibrary(false)}>{push.busy ? tr("Sending…") : tr("Upload & import")}</Button>
                </div>
              ) : (
                <span className="text-muted">{tr("Add the eLibrary URL and token in Settings to upload directly. Or import the ZIP on the server:")}{" "}<code>{tr("php artisan scan-import:run <zip>")}</code></span>
              )}
              {push.err && <span className="text-bad">{push.err}</span>}
              {push.result && (
                <div className="flex flex-col gap-1">
                  <span className={push.result.status === "done" ? "font-semibold text-ok" : "font-semibold text-bad"}>
                    {push.result.status === "done" ? tr("Import finished") : tr("Import failed: {v0}", { v0: push.result.error })}
                  </span>
                  {push.result.counts && <span className="text-muted">{Object.entries(push.result.counts).map(([k, v]) => `${v} ${k}`).join(" · ")}</span>}
                  {(push.result.report?.items ?? []).filter((i: any) => i.error).map((i: any) => (
                    <span key={i.accession} className="text-bad">{i.accession}: {i.error}</span>
                  ))}
                </div>
              )}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}

import { ElibraryAuthorsPanel } from "../components/ElibraryAuthors";
import type { Settings } from "../lib/engine";
import { tr } from "../i18n";
import { trMsg } from "../i18n/messages";
import { useEffect, useState } from "react";
import { Badge, Button, Field, inputCls } from "../components/ui";
import { call } from "../lib/engine";

interface Auth { id: string; kind: string; label: string; label_vernacular: string | null; label_romanized: string | null; variants: string[]; uri: string | null; source: string; dates: string | null; note: string | null }
interface Hit { label: string; uri: string; kind: string; source: string; variants: string[]; vernacular: string | null }
type Draft = Omit<Auth, "id"> & { id?: string };
interface SyncRow { id: string; label: string; uri: string; kind: string; status: "ok" | "changed" | "deprecated" | "gone" | "error"; lc_label?: string; note?: string | null; message?: string; replacement?: { uri: string; label: string | null } | null }
interface SyncReport { checked: number; counts: Record<string, number>; results: SyncRow[]; at: string; scheduled?: boolean }

const KIND_LABEL: Record<string, string> = { person: tr("Person"), corporate: tr("Organisation"), family: tr("Family"), topic: tr("Topic"), place: tr("Place"), genre: tr("Genre / form") };
const FIELD_LABEL: Record<string, string> = { creator: tr("creator"), contributor: tr("contributor"), subject: tr("subject"), coverage: tr("place") };
const empty = (kind = "topic", label = ""): Draft => ({ kind, label, label_vernacular: null, label_romanized: null, variants: [], uri: null, source: "local", dates: null, note: null });

export default function Authorities({ settings = null }: { settings?: Settings | null }) {
  const [list, setList] = useState<Auth[]>([]);
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [harvest, setHarvest] = useState<{ field: string; value: string; count: number }[]>([]);
  const [lookup, setLookup] = useState<{ q: string; vocab: string; hits: Hit[] | null; busy: boolean }>({ q: "", vocab: "names", hits: null, busy: false });
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sync, setSync] = useState<{ rep: SyncReport | null; busy: boolean }>({ rep: null, busy: false });
  const [syncDays, setSyncDays] = useState<number | null>(null);
  useEffect(() => { call<{ days: number }>("authority.sync_settings").then((r) => setSyncDays(r.days)).catch(() => {}); }, []);
  useEffect(() => { call<SyncReport | null>("authority.sync_last").then((rep) => setSync({ rep, busy: false })).catch(() => {}); }, []);

  const load = async () => {
    setList(await call<Auth[]>("authority.list", { q: q || undefined, kind: kind || undefined }));
    setHarvest(await call("authority.harvest", { limit: 60 }));
  };
  useEffect(() => { void load(); }, [q, kind]);
  const act = async (fn: () => Promise<unknown>) => { setErr(null); setMsg(null); try { await fn(); await load(); } catch (e: any) { setErr(trMsg(String(e?.message ?? e).split("\n")[0])); } };
  const fromHarvest = (field: string, value: string) => setDraft(empty(field === "coverage" ? "place" : field === "subject" ? "topic" : /ministry|ក្រសួង|department|office/i.test(value) ? "corporate" : "person", value));
  const save = () => act(async () => {
    if (!draft) return;
    const { id, ...f } = draft;
    const r = id ? await call<Auth>("authority.update", { id, ...f }) : await call<Auth>("authority.create", f);
    setDraft(null); setMsg(tr("Saved: {v0}", { v0: r.label }));
  });
  const runLookup = () => act(async () => {
    setLookup((l) => ({ ...l, busy: true, hits: null }));
    try { const hits = await call<Hit[]>("authority.lookup", { q: lookup.q, vocab: lookup.vocab }); setLookup((l) => ({ ...l, busy: false, hits })); }
    catch (e) { setLookup((l) => ({ ...l, busy: false })); throw e; }
  });

  const runSync = () => act(async () => {
    setSync((x) => ({ ...x, busy: true }));
    try { const rep = await call<SyncReport>("authority.sync_check"); setSync({ rep, busy: false }); }
    catch (e) { setSync((x) => ({ ...x, busy: false })); throw e; }
  });
  const fixOf = (r: SyncRow) => r.status === "changed" ? { id: r.id, label: r.lc_label }
    : r.status === "deprecated" && r.replacement ? { id: r.id, label: r.replacement.label ?? undefined, uri: r.replacement.uri } : null;
  const applySync = (rows: SyncRow[]) => act(async () => {
    const changes = rows.map(fixOf).filter(Boolean);
    const res = await call<{ updated: number }>("authority.sync_apply", { changes });
    setSync({ rep: await call<SyncReport | null>("authority.sync_last"), busy: false });
    setMsg(tr("{v0} authority record(s) updated. The old headings are kept as variants.", { v0: res.updated }));
  });
  const syncRows = (sync.rep?.results ?? []).filter((r) => r.status !== "ok");
  const fixable = syncRows.filter((r) => fixOf(r));
  const STATUS: Record<string, [string, "accent" | "bad" | "plain"]> = {
    changed: [tr("LC changed the heading"), "accent"], deprecated: [tr("Cancelled by LC"), "bad"],
    gone: [tr("No longer at id.loc.gov"), "bad"], error: [tr("Could not check"), "plain"] };

  return (
    <div className="flex flex-col gap-4 p-7">
      <header className="flex flex-wrap items-center gap-3">
        <h1 className="m-0 mr-auto text-[22px] font-bold">{tr("Authorities")}</h1>
        <Button onClick={() => setDraft(empty())}>{tr("+ New authority")}</Button>
      </header>
      <ElibraryAuthorsPanel settings={settings} onSynced={() => void load()} />
      <p className="m-0 max-w-[820px] text-sm text-muted">{tr("Agreed names, subjects and places. When a record's creator, subject or place matches an authority (any spelling listed here), exports use the authorised form with its link: MARC $0 and 650/651, BIBFRAME URIs, the Khmer form in MARC 880.")}</p>
      {msg && <div role="status" className="text-sm text-ok">{msg}</div>}
      {err && <div role="alert" className="text-sm text-bad">{err}</div>}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1fr_420px]">
        <section className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-2">
            <input aria-label={tr("Search authorities")} className={`${inputCls} w-72`} placeholder={tr("Search authorities…")} value={q} onChange={(e) => setQ(e.target.value)} />
            <select aria-label={tr("Kind")} className={inputCls} value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="">{tr("All kinds")}</option>
              {Object.entries(KIND_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </div>
          <div className="overflow-hidden rounded-xl border border-line bg-white">
            {list.length === 0 && <div className="p-6 text-center text-sm text-muted">{tr("No authorities yet. Start from the values already used in records (right), or look one up at the Library of Congress.")}</div>}
            {list.map((a) => (
              <button key={a.id} className="flex w-full flex-col items-start gap-0.5 border-b border-line px-4 py-3 text-left last:border-0 hover:bg-[#F7F8FA]" onClick={() => setDraft({ ...a })}>
                <span className="flex flex-wrap items-center gap-2"><b>{a.label}</b>{a.label_vernacular && <span>{a.label_vernacular}</span>}<Badge tone="plain">{KIND_LABEL[a.kind]}</Badge><Badge tone={a.source === "local" ? "plain" : "ok"}>{a.source === "elibrary" ? "eLibrary" : a.source.toUpperCase()}</Badge>{a.note?.startsWith("removed in eLibrary") && <Badge tone="bad">{tr("Removed in eLibrary")}</Badge>}</span>
                <span className="text-xs text-muted">{a.uri ?? tr("local authority")}{a.variants.length ? " · " + tr("also: {v0}", { v0: a.variants.join("; ") }) : ""}</span>
              </button>
            ))}
          </div>
        </section>
        <aside className="flex flex-col gap-4">
          {draft && (
            <div className="flex flex-col gap-2.5 rounded-xl border border-line bg-white p-4">
              <b>{draft.id ? tr("Edit authority") : tr("New authority")}</b>
              <Field label={tr("Kind")}><select className={inputCls} value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value })}>{Object.entries(KIND_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></Field>
              <Field label={tr("Authorised form")}><input className={inputCls} value={draft.label} onChange={(e) => setDraft({ ...draft, label: e.target.value })} /></Field>
              <Field label={tr("Khmer form")}><input className={inputCls} lang="km" value={draft.label_vernacular ?? ""} onChange={(e) => setDraft({ ...draft, label_vernacular: e.target.value || null })} /></Field>
              <Field label={tr("Other spellings (; separated)")}><input className={inputCls} value={draft.variants.join("; ")} onChange={(e) => setDraft({ ...draft, variants: e.target.value.split(";").map((v) => v.trim()).filter(Boolean) })} /></Field>
              {(draft.kind === "person" || draft.kind === "family") && <Field label={tr("Dates (e.g. 1920-2011)")}><input className={inputCls} value={draft.dates ?? ""} onChange={(e) => setDraft({ ...draft, dates: e.target.value || null })} /></Field>}
              <div className="grid grid-cols-[120px_1fr] gap-2">
                <Field label={tr("Source")}><select className={inputCls} value={draft.source} onChange={(e) => setDraft({ ...draft, source: e.target.value })}>{["local", "lcnaf", "lcsh", "lcgft", "viaf", "wikidata", "other"].map((s) => <option key={s}>{s}</option>)}</select></Field>
                <Field label={tr("URI")}><input className={inputCls} value={draft.uri ?? ""} placeholder="http://id.loc.gov/…" onChange={(e) => setDraft({ ...draft, uri: e.target.value || null })} /></Field>
              </div>
              <Field label={tr("Note")}><input className={inputCls} value={draft.note ?? ""} onChange={(e) => setDraft({ ...draft, note: e.target.value || null })} /></Field>
              <div className="flex gap-2">
                <Button disabled={!draft.label.trim()} onClick={save}>{tr("Save")}</Button>
                <Button variant="ghost" onClick={() => setDraft(null)}>{tr("Cancel")}</Button>
                {draft.id && <Button variant="ghost" className="ml-auto text-bad" onClick={() => act(async () => { await call("authority.delete", { id: draft.id }); setDraft(null); })}>{tr("Delete")}</Button>}
              </div>
            </div>
          )}
          <div className="flex flex-col gap-2 rounded-xl border border-line bg-white p-4">
            <b>{tr("Look up at the Library of Congress")}</b>
            <div className="flex flex-wrap gap-2">
              <select aria-label={tr("Vocabulary")} className={inputCls} value={lookup.vocab} onChange={(e) => setLookup({ ...lookup, vocab: e.target.value })}>
                <option value="names">{tr("Names (LC NAF)")}</option><option value="subjects">{tr("Subjects (LCSH)")}</option><option value="genreForms">{tr("Genres (LCGFT)")}</option>
              </select>
              <input aria-label={tr("Search the Library of Congress")} className={`${inputCls} min-w-[140px] flex-1`} value={lookup.q} onChange={(e) => setLookup({ ...lookup, q: e.target.value })} onKeyDown={(e) => { if (e.key === "Enter" && lookup.q) runLookup(); }} />
              <Button variant="secondary" disabled={!lookup.q || lookup.busy} onClick={runLookup}>{tr("Search")}</Button>
            </div>
            <span className="text-xs text-muted">{tr("Needs internet on this station. Results come from id.loc.gov.")}</span>
            {lookup.hits?.map((h) => (
              <div key={h.uri} className="flex items-center gap-2 border-t border-line pt-2 text-sm">
                <div className="mr-auto min-w-0"><div className="font-medium">{h.label}</div><div className="truncate text-xs text-muted">{h.uri}</div></div>
                <Button variant="secondary" className="!h-9" onClick={() => setDraft({ ...empty(h.kind, h.label), uri: h.uri, source: h.source, variants: h.variants, label_vernacular: h.vernacular })}>{tr("Use")}</Button>
              </div>
            ))}
            {lookup.hits && lookup.hits.length === 0 && !lookup.busy && <span className="text-sm text-muted">{tr("No match.")}</span>}
          </div>
          <div className="flex flex-col gap-2 rounded-xl border border-line bg-white p-4">
            <div className="flex flex-wrap items-center gap-2">
              <b className="mr-auto">{tr("Check against Library of Congress")}</b>
              <Button variant="secondary" className="!h-9" disabled={sync.busy} onClick={runSync}>{sync.busy ? tr("Checking…") : tr("Check now")}</Button>
            </div>
            <span className="text-xs text-muted">{tr("LC revises and cancels headings. This compares every authority linked to id.loc.gov with LC today. Nothing changes until you accept.")}</span>
            {syncDays !== null && (
              <label className="flex flex-wrap items-center gap-2 text-xs text-muted">
                {tr("Check automatically (when this station is online)")}
                <select aria-label={tr("Check automatically (when this station is online)")} className="h-8 rounded-lg border border-[#D5D9E0] bg-white px-2 text-[13px] text-ink" value={syncDays}
                  onChange={(e) => act(async () => { const r = await call<{ days: number }>("authority.sync_settings", { days: Number(e.target.value) }); setSyncDays(r.days); })}>
                  {[30, 90, 180, 365, 0].map((d) => <option key={d} value={d}>{d ? tr("every {v0} days", { v0: d }) : tr("never")}</option>)}
                </select>
              </label>
            )}
            {sync.rep && (
              <span className="text-sm">
                {tr("Last check {v0}: {v1} checked, {v2} up to date.", { v0: new Date(sync.rep.at).toLocaleString(), v1: sync.rep.checked, v2: sync.rep.counts.ok ?? 0 })}{sync.rep.scheduled ? " " + tr("(automatic)") : ""}
              </span>
            )}
            {syncRows.map((r) => {
              const fix = fixOf(r);
              return (
                <div key={r.id} className="flex flex-col gap-1 border-t border-line pt-2 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="mr-auto min-w-0 font-medium">{r.label}</span>
                    <Badge tone={STATUS[r.status][1]}>{STATUS[r.status][0]}</Badge>
                  </div>
                  {r.status === "changed" && <span className="text-xs">{tr("LC heading now: {v0}", { v0: r.lc_label ?? "" })}</span>}
                  {r.status === "deprecated" && <span className="text-xs">{r.replacement ? tr("Use instead: {v0}", { v0: r.replacement.label ?? r.replacement.uri }) : tr("LC gives no replacement. Choose a new heading or make it local.")}</span>}
                  {r.status === "gone" && <span className="text-xs text-muted">{tr("Check the URI, or make this authority local.")}</span>}
                  {r.status === "error" && <span className="text-xs text-muted">{trMsg(r.message ?? "")}</span>}
                  {fix && <div><Button variant="secondary" className="!h-8" onClick={() => applySync([r])}>{tr("Accept")}</Button></div>}
                </div>
              );
            })}
            {fixable.length > 1 && <div><Button onClick={() => applySync(fixable)}>{tr("Accept all {v0}", { v0: fixable.length })}</Button></div>}
          </div>
          <div className="flex flex-col gap-1 rounded-xl border border-line bg-white p-4">
            <b>{tr("Used in records, not yet controlled")}</b>
            {harvest.length === 0 && <span className="text-sm text-muted">{tr("Every creator, subject and place is controlled.")}</span>}
            {harvest.slice(0, 25).map((h) => (
              <div key={h.field + h.value} className="flex items-center gap-2 text-sm">
                <span className="mr-auto truncate">{h.value} <span className="text-xs text-muted">· {FIELD_LABEL[h.field] ?? h.field} · {tr("{v0} record(s)", { v0: h.count })}</span></span>
                <button className="text-xs text-accent underline" onClick={() => fromHarvest(h.field, h.value)}>{tr("Make authority")}</button>
              </div>
            ))}
          </div>
        </aside>
      </div>
    </div>
  );
}

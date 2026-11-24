// Optional link to the authors kept in eLibrary admin (Authorities screen + Creator suggestions on the item).
// Pull-only: eLibrary admin is the master list; nothing here changes it.
import { useEffect, useState } from "react";
import { call, type Settings } from "../lib/engine";
import { tr } from "../i18n";
import { trMsg } from "../i18n/messages";
import { Button } from "./ui";

interface Status { last_sync: string | null; authors: number; last_report: Record<string, number> | null }
interface Report { added: number; updated: number; linked: number; removed_upstream: number; unchanged: number; skipped: { name: string; why: string }[] }

export function ElibraryAuthorsPanel({ settings, onSynced }: { settings: Settings | null; onSynced: () => void }) {
  const [st, setSt] = useState<Status | null>(null);
  const [rep, setRep] = useState<Report | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const url = settings?.elibraryUrl, token = settings?.elibraryToken;
  const load = () => call<Status>("authority.elibrary_status").then(setSt).catch(() => {});
  useEffect(() => { void load(); }, []);

  const run = async (full = false) => {
    setBusy(true); setErr(null);
    try {
      setRep(await call<Report>("authority.elibrary_sync", { url, token, full }));
      await load(); onSynced();
    } catch (e: any) { setErr(trMsg(String(e?.message ?? e).split("\n")[0])); } finally { setBusy(false); }
  };

  // keep the list fresh without anyone thinking about it: once a day when the screen opens
  useEffect(() => {
    if (!url || !token || !st) return;
    const age = st.last_sync ? Date.now() - Date.parse(st.last_sync) : Infinity;
    if (age > 24 * 3600 * 1000) void run();
  }, [st?.last_sync === undefined ? 0 : 1, url, token]);   // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <section className="flex max-w-[820px] flex-col gap-2 rounded-xl border border-line bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="m-0 mr-auto text-base font-semibold">{tr("Authors from eLibrary")}</h2>
        {url && token && <Button variant="secondary" className="!h-8" disabled={busy} onClick={() => void run()}>{busy ? tr("Syncing…") : tr("Sync now")}</Button>}
      </div>
      {!url || !token ? (
        <p className="m-0 text-[13px] text-muted">{tr("Optional. Add the eLibrary address and token in Settings → eLibrary to use the authors kept in eLibrary admin, so the same author is never entered twice.")}</p>
      ) : (
        <p className="m-0 text-[13px]">
          {st?.last_sync ? tr("{v0} authors from eLibrary · last synced {v1}", { v0: st.authors, v1: new Date(st.last_sync).toLocaleString() }) : tr("Not synced yet.")}
          {" "}<span className="text-muted">{tr("Change authors in eLibrary admin; changes here are replaced at the next sync.")}</span>
        </p>
      )}
      {rep && (
        <p className="m-0 text-[13px]">{tr("{v0} added, {v1} updated, {v2} linked to an existing authority, {v3} removed in eLibrary (kept here, marked).", { v0: rep.added, v1: rep.updated, v2: rep.linked, v3: rep.removed_upstream })}
          {rep.skipped.length > 0 && <> {tr("{v0} skipped:", { v0: rep.skipped.length })} {rep.skipped.slice(0, 3).map((s) => `${s.name} (${trMsg(s.why)})`).join("; ")}</>}
        </p>
      )}
      {err && <p role="alert" className="m-0 text-[13px] text-bad">{err}</p>}
    </section>
  );
}

/** Suggestions for the last name typed in a "; separated" Creator field, from the authority file (eLibrary first). */
export function CreatorSuggest({ value, onPick }: { value: string; onPick: (full: string) => void }) {
  const parts = value.split(";");
  const last = parts[parts.length - 1].trim();
  const [hits, setHits] = useState<{ id: string; label: string; label_vernacular: string | null; source: string }[]>([]);
  const [known, setKnown] = useState<Record<string, string>>({});
  useEffect(() => {
    if (last.length < 2) { setHits([]); return; }
    const t = window.setTimeout(() => {
      call<any[]>("authority.list", { q: last, limit: 8 })
        .then((r) => setHits(r.filter((a) => ["person", "corporate", "family"].includes(a.kind))
          .sort((a, b) => Number(b.source === "elibrary") - Number(a.source === "elibrary")).slice(0, 5)))
        .catch(() => {});
    }, 250);
    return () => window.clearTimeout(t);
  }, [last]);
  useEffect(() => {   // which typed names are already controlled
    const names = parts.map((p) => p.trim()).filter(Boolean);
    if (!names.length) { setKnown({}); return; }
    call<any[]>("authority.list", { limit: 2000 }).then((all) => {
      const m: Record<string, string> = {};
      for (const n of names) {
        const k = n.toLowerCase();
        const a = all.find((x) => [x.label, x.label_vernacular, x.label_romanized, ...(x.variants ?? [])].some((f: string | null) => f && f.toLowerCase() === k));
        if (a) m[n] = a.source;
      }
      setKnown(m);
    }).catch(() => {});
  }, [value]);   // eslint-disable-line react-hooks/exhaustive-deps
  const exact = hits.some((h) => [h.label, h.label_vernacular].includes(last));
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      {parts.map((p) => p.trim()).filter(Boolean).map((n) => (
        <span key={n} className={`rounded-full px-2 py-0.5 ${known[n] === "elibrary" ? "bg-[#E6F4EA] text-[#1E6B34]" : known[n] ? "bg-accent-soft" : "bg-paper text-muted"}`}>
          {known[n] === "elibrary" ? "✓ " + tr("eLibrary author") : known[n] ? "✓ " + tr("authority") : tr("not linked")}: {n}
        </span>
      ))}
      {!exact && hits.map((h) => (
        <button key={h.id} type="button" className="rounded-full border border-[#C9D6F5] px-2 py-0.5 text-accent"
          onClick={() => onPick([...parts.slice(0, -1).map((p) => p.trim()), h.label_vernacular && /[ក-៿]/.test(last) ? h.label_vernacular : h.label].filter(Boolean).join("; "))}>
          + {h.label}{h.label_vernacular ? ` · ${h.label_vernacular}` : ""}{h.source === "elibrary" ? " (eLibrary)" : ""}
        </button>
      ))}
    </div>
  );
}

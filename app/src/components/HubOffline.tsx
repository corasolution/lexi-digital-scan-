// Multi-station phase 3 (v1.19): capture-only mode on a hub station. When the Lexi Hub cannot be
// reached, the station keeps scanning: new items are PROVISIONAL (no accession number yet) and every
// shot waits in the station's spool. When the hub is back, the app sends them (src-tauri hub.rs
// sync_provisional + resend_spool) and the hub gives the accession number and checks for duplicates.
import { useCallback, useEffect, useState } from "react";
import { tr } from "../i18n";
import { call, fileUrl, hubMode, onEngineEvent } from "../lib/engine";
import { TYPE_LABEL, type ItemType } from "../lib/types";
import { Badge, Button } from "./ui";

export interface HubState { online: boolean; pending: number; provisional: number }

/** Whether this station can reach its hub, and what is waiting to be sent. */
export function useHubState(): HubState & { refresh: () => void } {
  const [st, setSt] = useState<HubState>({ online: true, pending: 0, provisional: 0 });
  const refresh = useCallback(() => {
    if (!hubMode) return;
    call<HubState>("hub.state").then(setSt).catch(() => {});
  }, []);
  useEffect(() => {
    refresh();
    return onEngineEvent((ev) => {
      if (ev.event === "hub.connected") setSt((s) => ({ ...s, online: true }));
      if (ev.event === "hub.disconnected") setSt((s) => ({ ...s, online: false }));
      if (ev.event === "hub.capture_pending" || ev.event === "hub.provisional_synced" || ev.event === "hub.capture_sent") refresh();
    });
  }, [refresh]);
  return { ...st, refresh };
}

export function CaptureOnlyBanner({ pending }: { pending: number }) {
  return (
    <div role="status" className="m-4 mb-0 rounded-lg border border-[#F0D9A8] bg-[#FFF8E8] px-4 py-3 text-sm text-[#6B4B0E]">
      <b>{tr("Capture-only mode: the Lexi Hub can't be reached.")}</b>{" "}
      {tr("You can start new items and scan their pages. They wait on this PC and go to the hub as soon as it is back; the hub then gives the accession numbers. Cataloguing, QC and export need the hub.")}
      {pending > 0 && <span className="ml-1 font-semibold">{tr("{v0} shot(s) waiting.", { v0: pending })}</span>}
    </div>
  );
}

interface Prov { id: string; type: ItemType; title: string | null; hub_id: string | null; page_count: number; cover_path: string | null; created_at: string }
interface Synced { provisional_id: string; item_id: string; accession: string; title: string | null; duplicates: { item_id: string; accession: string; title: string | null }[] }

/** Library: items started while the hub was away, and the ones that just reached it. */
export function ProvisionalItems({ go }: { go: (r: { name: "scan"; itemId: string } | { name: "item"; itemId: string }) => void }) {
  const [list, setList] = useState<Prov[]>([]);
  const [synced, setSynced] = useState<Synced[]>([]);
  const load = useCallback(() => {
    if (!hubMode) return;
    call<Prov[]>("agent.provisional_list").then(setList).catch(() => setList([]));
  }, []);
  useEffect(() => {
    load();
    return onEngineEvent((ev) => {
      if (ev.event === "hub.provisional_synced") setSynced((s) => [ev.data, ...s.filter((x) => x.item_id !== ev.data.item_id)]);
      if (ev.event.startsWith("hub.")) load();
    });
  }, [load]);
  if (!list.length && !synced.length) return null;
  return (
    <section aria-label={tr("Waiting for the Lexi Hub")} className="flex flex-col gap-2.5 rounded-xl border border-[#F0D9A8] bg-[#FFFCF4] p-4">
      {list.length > 0 && <>
        <h2 className="m-0 text-[15px] font-semibold">{tr("Waiting for the Lexi Hub")} · {list.length}</h2>
        {list.map((p) => (
          <div key={p.id} className="flex items-center gap-3 rounded-lg bg-white px-3 py-2.5 text-sm">
            {p.cover_path ? <img src={fileUrl(p.cover_path)} alt="" className="h-12 w-9 rounded object-cover" /> : <div className="h-12 w-9 rounded bg-[#EEF0F3]" />}
            <div className="flex min-w-0 flex-1 flex-col">
              <span className="truncate font-semibold">{p.title || tr("Untitled item")}</span>
              <span className="text-xs text-muted">{TYPE_LABEL[p.type]} · {tr("{v0} page(s) waiting", { v0: p.page_count })}</span>
            </div>
            <Badge tone="orig">{p.hub_id ? tr("Sending to the hub…") : tr("Provisional · no accession number yet")}</Badge>
            {!p.hub_id && <Button variant="secondary" onClick={() => go({ name: "scan", itemId: p.id })}>{tr("Continue scanning")}</Button>}
          </div>
        ))}
      </>}
      {synced.map((s) => (
        <div key={s.item_id} role="status" className="flex flex-wrap items-center gap-2 rounded-lg bg-white px-3 py-2.5 text-sm">
          <span>{tr("{v0} reached the hub as {v1}.", { v0: s.title || tr("Untitled item"), v1: s.accession })}</span>
          {s.duplicates.length > 0 && (
            <span className="font-semibold text-[#8A3B12]">
              {tr("It looks like {v0} — the same item captured twice? A cataloguer should check it in Quality control.", { v0: s.duplicates.map((d) => d.accession).join(", ") })}
            </span>
          )}
          <button className="ml-auto text-accent underline" onClick={() => go({ name: "item", itemId: s.item_id })}>{tr("Open the item")}</button>
        </div>
      ))}
    </section>
  );
}

// Item leases (multi-station phase 2). On a Lexi Hub, a station that opens an item holds its lease
// while the screen is open (renewed every 30 s, released on close); another station sees who has it
// and can look but not change it. On a desktop the lease is always ours, so nothing shows.
import { useCallback, useEffect, useRef, useState } from "react";
import { call, onEngineEvent } from "../lib/engine";
import { tr } from "../i18n";
import { Button } from "./ui";

export interface LeaseHolder { station: string; operator: string | null; since: string; last: string }
export interface LeaseState { hub: boolean; mine: boolean; holder: LeaseHolder | null; taken_over_from?: LeaseHolder }

export function useLease(itemId?: string) {
  const [lease, setLease] = useState<LeaseState | null>(null);
  const idRef = useRef(itemId);
  idRef.current = itemId;

  const take = useCallback(async (force = false) => {
    if (!itemId) return;
    try {
      const r = await call<LeaseState>("item.lease", { id: itemId, force });
      if (idRef.current === itemId) setLease(r);
    } catch {
      /* hub unreachable: the next heartbeat tries again */
    }
  }, [itemId]);

  useEffect(() => {
    if (!itemId) return;
    void take();
    const beat = window.setInterval(() => void take(), 30_000);
    const off = onEngineEvent((ev) => {
      if (ev.event === "lease.update" && ev.data.item_id === itemId) void take();
    });
    return () => {
      window.clearInterval(beat);
      off();
      void call("item.release", { id: itemId }).catch(() => {});
    };
  }, [itemId, take]);

  return { lease, readOnly: !!lease && lease.hub && !lease.mine, takeOver: () => take(true) };
}

export function LeaseBanner({ lease, onTakeOver }: { lease: LeaseState | null; onTakeOver: () => void }) {
  const [confirm, setConfirm] = useState(false);
  if (!lease?.hub) return null;
  if (lease.mine && lease.taken_over_from) {
    return (
      <div role="status" className="rounded-lg bg-accent-soft px-4 py-2.5 text-[13px]">
        {tr("You took this item over from {v0}. Tell them, so they do not keep working on it.", { v0: who(lease.taken_over_from) })}
      </div>
    );
  }
  if (lease.mine || !lease.holder) return null;
  return (
    <div role="status" className="flex flex-wrap items-center gap-3 rounded-lg bg-[#FFF4DB] px-4 py-2.5 text-[13px] text-[#5A4410]">
      <span className="mr-auto">
        {tr("Being edited at {v0} since {v1}. You can look at it; changes wait until they close it.", { v0: who(lease.holder), v1: new Date(lease.holder.since).toLocaleTimeString() })}
      </span>
      <Button variant={confirm ? "danger" : "secondary"} className="!h-8" onClick={() => (confirm ? onTakeOver() : setConfirm(true))}>
        {confirm ? tr("Take over — click again to confirm") : tr("Take it over")}
      </Button>
    </div>
  );
}

function who(h: LeaseHolder) {
  return h.operator ? tr("{v0} by {v1}", { v0: h.station, v1: h.operator }) : h.station;
}

/** Library: which items another station is working on right now (hub only), kept live. */
export function useLeases(enabled: boolean) {
  const [map, setMap] = useState<Record<string, { station: string; operator: string | null; mine: boolean }>>({});
  useEffect(() => {
    if (!enabled) return;
    const load = () => call<Array<{ item_id: string; station: string; operator: string | null; mine: boolean }>>("item.leases")
      .then((ls) => setMap(Object.fromEntries(ls.map((l) => [l.item_id, l])))).catch(() => {});
    void load();
    const t = window.setInterval(load, 60_000);
    const off = onEngineEvent((ev) => { if (ev.event === "lease.update") void load(); });
    return () => { window.clearInterval(t); off(); };
  }, [enabled]);
  return map;
}

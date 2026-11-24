// Shows the AI cost BEFORE a job ("uses about 3 credits · 1,180 left") and what it really cost after.
import { useState } from "react";
import { call } from "../lib/engine";
import { tr } from "../i18n";

export interface AiCharge { credits_charged?: number | null; credits_left?: number | null; provider?: string }

export function useAiConfirm() {
  const [pending, setPending] = useState<{ credits: number; left: number | null; run: () => Promise<void> } | null>(null);
  const ask = async (task: string, id: string, run: () => Promise<void>, pages?: number[]) => {
    const est = await call<{ credits: number; provider: string }>("ai.estimate", { task, id, pages });
    if (est.provider !== "lexi") return run();                       // own Gemini key: nothing is counted
    const bal = await call<{ credits_left?: number }>("ai.credits").catch(() => ({} as { credits_left?: number }));
    setPending({ credits: est.credits, left: bal.credits_left ?? null, run });
  };
  return { pending, ask, clear: () => setPending(null) };
}

export function AiConfirm({ pending, clear }: { pending: ReturnType<typeof useAiConfirm>["pending"]; clear: () => void }) {
  if (!pending) return null;
  const low = pending.left !== null && pending.left < pending.credits;
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-[10px] border border-[#C9D6F5] bg-white px-3 py-2 text-[13px]">
      <span className="mr-auto">
        {pending.left === null
          ? tr("Uses about {v0} AI credits.", { v0: pending.credits })
          : tr("Uses about {v0} AI credits · {v1} left this month.", { v0: pending.credits, v1: Math.floor(pending.left).toLocaleString() })}
        {low && <> {tr("Not enough credits — buy a top-up in Settings → AI.")}</>}
      </span>
      <button className="h-8 rounded-lg bg-accent px-3 text-xs font-semibold text-white disabled:opacity-50" disabled={low}
        onClick={() => { const r = pending.run; clear(); void r(); }}>{tr("Go ahead")}</button>
      <button className="h-8 px-2 text-xs text-muted" onClick={clear}>{tr("Cancel")}</button>
    </div>
  );
}

export function AiCharged({ r }: { r: AiCharge | null }) {
  if (!r || r.credits_charged == null) return null;
  return <span className="text-xs text-muted">{tr("Used {v0} AI credits · {v1} left", { v0: r.credits_charged.toLocaleString(undefined, { maximumFractionDigits: 2 }), v1: Math.floor(r.credits_left ?? 0).toLocaleString() })}</span>;
}

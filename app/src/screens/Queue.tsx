import { tr } from "../i18n";
import { useEffect, useState } from "react";
import type { Route } from "../App";
import { Badge, Button } from "../components/ui";
import { call, onEngineEvent } from "../lib/engine";
import { TYPE_LABEL, type ItemType } from "../lib/types";

export interface Job {
  id: number;
  batch: string;
  item_id: string;
  kind: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  done: number;
  total: number;
  message: string | null;
  error: string | null;
  title: string | null;
  accession: string;
  type: ItemType;
  created_at: string;
}

const STEP: Record<string, string> = { enhance: tr("Enhance"), ocr: tr("OCR → PDF"), pdf: tr("Image PDF"), coverage: "3D coverage", reconstruct: tr("Build 3D"), clean: tr("Clean 3D") };
const TONE = { queued: "plain", running: "accent", done: "ok", failed: "bad", cancelled: "plain" } as const;

export default function Queue({ go, aiEnabled = false }: { go: (r: Route) => void; aiEnabled?: boolean }) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const load = () => call<Job[]>("jobs.list").then((js) => setJobs([...js].sort((a, b) => a.id - b.id))); // run order
  useEffect(() => {
    void load();
    const t = setInterval(load, 4000);
    const off = onEngineEvent((e) => {
      if (e.event !== "job.update") return;
      const d = e.data;
      setJobs((js) => js.map((j) => (j.id === d.id ? { ...j, status: d.status ?? j.status, done: d.done ?? j.done, total: d.total ?? j.total, message: d.msg ?? j.message, error: d.error ?? j.error } : j)));
      if (d.status && d.status !== "running") void load();
    });
    return () => {
      clearInterval(t);
      off();
    };
  }, []);

  const active = jobs.filter((j) => j.status === "queued" || j.status === "running").length;
  return (
    <div className="flex flex-col gap-5 px-8 py-7">
      <header className="flex flex-wrap items-center gap-3">
        <div className="mr-auto flex flex-col gap-1">
          <h1 className="m-0 text-[26px] font-bold">{tr("Processing queue")}</h1>
          <span className="text-sm text-muted">{active ? tr("{v0} waiting or running · one job at a time, keeps going if the app restarts", { v0: active }) : tr("Nothing running")}</span>
        </div>
        <Button variant="secondary" onClick={async () => { await call("jobs.clear"); void load(); }}>{tr("Clear finished")}</Button>
      </header>
      {jobs.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[#C9CED8] bg-white p-10 text-center text-sm text-muted">
          {tr("No jobs yet. In the library, select items and choose “Enhance + OCR”.")}
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-line bg-white">
          <table className="w-full min-w-[820px] border-collapse text-[13px]">
            <thead>
              <tr className="bg-[#FAFAFB] text-left text-muted">
                <th className="px-5 py-2.5 font-semibold">{tr("Item")}</th>
                <th className="px-3 py-2.5 font-semibold">{tr("Step")}</th>
                <th className="px-3 py-2.5 font-semibold">{tr("Status")}</th>
                <th className="w-[34%] px-3 py-2.5 font-semibold">{tr("Progress")}</th>
                <th className="px-5 py-2.5"><span className="sr-only">{tr("Actions")}</span></th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((j) => (
                <tr key={j.id} className="border-t border-[#EEF0F3] align-top">
                  <td className="px-5 py-3">
                    <button className="text-left font-medium hover:text-accent" onClick={() => go({ name: "item", itemId: j.item_id })}>{j.title || tr("Untitled")}</button>
                    <div className="text-xs text-muted">{j.accession} · {TYPE_LABEL[j.type]}</div>
                  </td>
                  <td className="px-3 py-3">{STEP[j.kind] ?? j.kind}</td>
                  <td className="px-3 py-3"><Badge tone={TONE[j.status]}>{j.status}</Badge></td>
                  <td className="px-3 py-3">
                    {j.status === "running" && j.total > 0 && (
                      <div className="mb-1 h-1.5 rounded bg-[#E7EAF0]"><div className="h-1.5 rounded bg-accent" style={{ width: `${(100 * j.done) / j.total}%` }} /></div>
                    )}
                    <span className={j.error ? "text-bad" : "text-muted"}>{j.error ?? j.message ?? ""}</span>
                  </td>
                  <td className="px-5 py-3 text-right whitespace-nowrap">
                    {(j.status === "queued" || j.status === "running") && <Button variant="ghost" className="!h-8" onClick={() => call("jobs.cancel", { id: j.id }).then(load)}>{tr("Cancel")}</Button>}
                    {(j.status === "failed" || j.status === "cancelled") && <Button variant="secondary" className="!h-8" onClick={() => call("jobs.retry", { id: j.id }).then(load)}>{tr("Retry")}</Button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {aiEnabled && <OvernightAi go={go} />}
    </div>
  );
}

/** Overnight AI checks (Gemini Batch through the Lexi AI service): half the credits, results within a day. */
function OvernightAi({ go }: { go: (r: Route) => void }) {
  type B = { id: string; task: string; status: string; created: string; done?: string; pages: number; requests: number; kinds: string[]; to_review: number; items: string[]; titles: Record<string, string>; credits_charged?: number | null; error?: string | null };
  type R = { item_id: string; title: string | null; kinds: string[]; suggested_title?: string };
  const [list, setList] = useState<B[]>([]);
  const [review, setReview] = useState<R[]>([]);
  const [busy, setBusy] = useState(false);
  const load = () => {
    call<B[]>("ai.batches").then(setList).catch(() => {});
    call<R[]>("ai.batch_review").then(setReview).catch(() => {});
  };
  useEffect(() => { void load(); return onEngineEvent((e) => { if (e.event === "ai.batch") void load(); }); }, []);
  if (!list.length) return null;
  const label: Record<string, string> = { pending: tr("waiting for the AI"), done: tr("ready to review"), failed: tr("failed — nothing was charged"), cancelled: tr("cancelled") };
  return (
    <section className="flex flex-col gap-2 rounded-xl border border-line bg-white p-4 text-sm">
      <div className="flex items-center gap-2">
        <span className="mr-auto font-semibold">{tr("Overnight AI jobs")}</span>
        <Button variant="secondary" className="!h-8" disabled={busy} onClick={async () => { setBusy(true); try { await call("ai.batch_poll"); await load(); } finally { setBusy(false); } }}>{busy ? tr("Checking…") : tr("Check now")}</Button>
      </div>
      <span className="text-xs text-muted">{tr("Half the usual credits; results usually come back within a day. Open an item to review its pages.")}</span>
      {review.length > 0 && (
        <div className="flex flex-col gap-1 rounded-lg bg-[#F1F5FE] p-3">
          <span className="font-semibold">{tr("Metadata suggestions to review · {v0} items", { v0: review.length })}</span>
          {review.slice(0, 30).map((x) => (
            <div key={x.item_id} className="flex flex-wrap items-center gap-2">
              <button className="text-accent underline" onClick={() => go({ name: "item", itemId: x.item_id })}>{x.title || tr("Untitled item")}</button>
              {x.suggested_title && x.suggested_title !== x.title && <span className="text-xs text-muted">→ {x.suggested_title}</span>}
              <span className="text-xs text-muted">· {x.kinds.map((k) => (k === "metadata" ? tr("metadata") : tr("summary"))).join(" + ")}</span>
            </div>
          ))}
          {review.length > 30 && <span className="text-xs text-muted">{tr("+{v0} more", { v0: review.length - 30 })}</span>}
        </div>
      )}
      {list.slice(0, 20).map((b) => (
        <div key={b.id} className="flex flex-wrap items-center gap-2 border-t border-line pt-2">
          <span className="mr-auto">
            {b.items.slice(0, 3).map((id, i) => <span key={id}>{i ? ", " : ""}<button className="text-accent underline" onClick={() => go({ name: "item", itemId: id })}>{b.titles[id] ?? id}</button></span>)}
            {b.items.length > 3 && <span className="text-muted"> {tr("+{v0} more", { v0: b.items.length - 3 })}</span>}
            <span className="text-xs text-muted"> · {b.task === "catalogue" ? tr("{v0} items · {v1}", { v0: b.items.length, v1: b.kinds.map((k) => (k === "metadata" ? tr("metadata") : tr("summary"))).join(" + ") }) : tr("{v0} pages", { v0: b.pages })} · {new Date(b.created).toLocaleString()} · {label[b.status] ?? b.status}
              {b.credits_charged != null && <> · {tr("{v0} credits", { v0: b.credits_charged.toLocaleString(undefined, { maximumFractionDigits: 2 }) })}</>}</span>
          </span>
          {b.status === "pending" && <Button variant="ghost" className="!h-8" onClick={async () => { await call("ai.batch_cancel", { id: b.id }); void load(); }}>{tr("Cancel")}</Button>}
        </div>
      ))}
    </section>
  );
}

import { tr } from "../i18n";
import { useEffect, useState } from "react";
import type { Route } from "../App";
import { Badge } from "../components/ui";
import { StatusBadge } from "../components/Governance";
import { call } from "../lib/engine";
import { TYPE_LABEL, type ItemType } from "../lib/types";

interface Row { id: string; accession: string; title: string | null; type: ItemType; status: string; submitted_by: string | null; submitted_at: string | null; reason: string | null; errors: number; warnings: number }

const TABS = [
  { s: "qc", label: tr("Waiting review") },
  { s: "draft", label: tr("Drafts") },
  { s: "approved", label: tr("Approved") },
  { s: "published", label: tr("Published") },
] as const;

export default function Review({ go }: { go: (r: Route) => void }) {
  const [tab, setTab] = useState<(typeof TABS)[number]["s"]>("qc");
  const [rows, setRows] = useState<Row[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  useEffect(() => {
    void call<Row[]>("qc.queue", { status: tab }).then(setRows);
    void Promise.all(TABS.map((t) => call<Row[]>("qc.queue", { status: t.s }).then((r) => [t.s, r.length] as const))).then((x) => setCounts(Object.fromEntries(x)));
  }, [tab]);
  return (
    <div className="flex flex-col gap-5 px-8 py-7">
      <header className="flex flex-col gap-1">
        <h1 className="m-0 text-[26px] font-bold">{tr("Quality control")}</h1>
        <span className="text-sm text-muted">{tr("Draft → submitted for QC → approved by a second person → published to the eLibrary. Every step is in the item's History.")}</span>
      </header>
      <div role="tablist" className="flex gap-1 border-b border-line">
        {TABS.map((t) => (
          <button key={t.s} role="tab" aria-selected={tab === t.s} onClick={() => setTab(t.s)}
            className={`h-11 border-b-[3px] px-3.5 text-sm ${tab === t.s ? "border-accent font-semibold" : "border-transparent text-muted"}`}>
            {t.label} <span className="ml-1 rounded-full bg-[#EEF0F3] px-1.5 text-xs">{counts[t.s] ?? 0}</span>
          </button>
        ))}
      </div>
      {rows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[#C9CED8] bg-white p-10 text-center text-sm text-muted">{tr("Nothing here.")}</div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-line bg-white">
          <table className="w-full min-w-[760px] border-collapse text-[13px]">
            <thead><tr className="bg-[#F7F8FA] text-left text-xs text-muted"><th className="px-4 py-2.5">{tr("Item")}</th><th>{tr("Type")}</th><th>{tr("Status")}</th><th>{tr("Automated checks")}</th><th>{tr("Submitted")}</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="cursor-pointer border-t border-line hover:bg-[#F7F8FA]" onClick={() => go({ name: "item", itemId: r.id })}>
                  <td className="px-4 py-3"><div className="font-semibold">{r.title || tr("Untitled")}</div><div className="text-xs text-muted">{r.accession}</div></td>
                  <td>{TYPE_LABEL[r.type]}</td>
                  <td><StatusBadge status={r.status} /></td>
                  <td>{r.errors ? <Badge tone="bad">{r.errors}{" "}{tr("error")}{r.errors > 1 ? "s" : ""}</Badge> : null} {r.warnings ? <Badge tone="plain">{r.warnings}{" "}{tr("warning")}{r.warnings > 1 ? "s" : ""}</Badge> : null} {!r.errors && !r.warnings && r.submitted_at ? <Badge tone="ok">{tr("pass")}</Badge> : null}</td>
                  <td className="text-muted">{r.submitted_by ?? "—"}<br />{r.submitted_at?.slice(0, 16).replace("T", " ")}{r.reason ? <div className="text-xs text-[#8A5A00]">{tr("note:")}{" "}{r.reason}</div> : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

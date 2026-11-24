import { getLang, tr } from "../i18n";
import { checkLabel, trMsg } from "../i18n/messages";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Route } from "../App";
import { Button, inputCls } from "../components/ui";
import { type Actor, can } from "../components/Governance";
import { call, onEngineEvent, pickSavePath, reveal } from "../lib/engine";

interface Day { day: string; pages: number; items: number; ocr: number; submitted: number; approved: number; rejected: number }
interface Op { name: string; pages: number; items: number; ocr: number; submitted: number; reviews: number; approved: number; rejected: number; rejected_own: number }
interface Report {
  period: { from: string; to: string; days: number };
  totals: { pages: number; items: number; ocr: number; submitted: number; approved: number; rejected: number; exported: number; pages_per_day: number; active_days: number; first_time_rate: number | null };
  per_day: Day[];
  per_operator: Op[];
  sources: Record<string, number>;
  qc: {
    wait_hours: { median: number | null; p90: number | null; max: number | null; reviews: number };
    waiting_now: { id: string; accession: string; title: string | null; submitted_by: string | null; hours: number | null }[];
    waiting_count: number;
    top_issues: { check: string; submissions: number; severity: string; example: string }[];
    reject_reasons: { reason: string; count: number }[];
  };
  backlog: Record<"draft" | "qc" | "approved" | "published", number>;
}

const PERIODS = [7, 30, 90, 365] as const;
const BAR = "#1E4FB8"; // accent, validated against the white chart surface (contrast ≥ 3:1)

/** "36 h" or "2.5 days" — QC waits are hours for a busy team and days for a slow one */
function dur(h: number | null | undefined): string {
  if (h == null) return "—";
  if (h < 1) return tr("{v0} min", { v0: Math.max(1, Math.round(h * 60)) });
  if (h < 48) return tr("{v0} h", { v0: Math.round(h * 10) / 10 });
  return tr("{v0} days", { v0: Math.round((h / 24) * 10) / 10 });
}

// Khmer dates are built here: several Chromium builds (and so some webviews) ship without Khmer locale data
const KM_MONTH = ["មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា", "កក្កដា", "សីហា", "កញ្ញា", "តុលា", "វិច្ឆិកា", "ធ្នូ"];
const KM_DAY = ["អាទិត្យ", "ចន្ទ", "អង្គារ", "ពុធ", "ព្រហស្បតិ៍", "សុក្រ", "សៅរ៍"];
const dayLabel = (d: string, long = false) => {
  const dt = new Date(d + "T12:00:00");
  if (getLang() === "km") return `${long ? KM_DAY[dt.getDay()] + " " : ""}${dt.getDate()} ${KM_MONTH[dt.getMonth()]}`;
  return dt.toLocaleDateString("en-GB", long ? { weekday: "short", day: "numeric", month: "short" } : { day: "numeric", month: "short" });
};

function Tile({ label, value, sub }: { label: string; value: string | number; sub?: string }) {
  return (
    <div className="flex min-w-[150px] flex-1 flex-col gap-1 rounded-xl border border-line bg-white px-4 py-3.5">
      <span className="text-xs text-muted">{label}</span>
      <span className="text-[26px] font-bold leading-tight tabular-nums">{value}</span>
      {sub ? <span className="text-xs text-muted">{sub}</span> : null}
    </div>
  );
}

/** Pages per day: one series, so no legend — the card title names it. Hover (or focus) a bar for the day's numbers. */
function PagesChart({ days }: { days: Day[] }) {
  const [hover, setHover] = useState<number | null>(null);
  // drawn at the container's real width, so text stays 11 px on any window size
  const box = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(760);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(320, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const H = 200, L = 36, B = 24, T = 10;
  const max = Math.max(1, ...days.map((d) => d.pages));
  const step = Math.pow(10, Math.floor(Math.log10(max)));
  const nice = [1, 2, 5, 10].map((k) => k * step).find((s) => max / s <= 4) ?? step * 10;
  const top = Math.ceil(max / nice) * nice;
  const ticks = Array.from({ length: Math.round(top / nice) + 1 }, (_, i) => i * nice);
  const slot = (W - L) / days.length;
  const bw = Math.max(1, Math.min(28, slot - 2)); // 2 px surface gap between bars
  const y = (v: number) => T + (H - T - B) * (1 - v / top);
  const every = Math.ceil(days.length / Math.max(2, Math.floor(W / 70)));
  const h = hover != null ? days[hover] : null;
  return (
    <div className="relative" ref={box}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="block" role="img" aria-label={tr("Pages per day")} onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={L} x2={W} y1={y(t)} y2={y(t)} stroke="#E6E9EE" strokeWidth={1} />
            <text x={L - 6} y={y(t) + 4} textAnchor="end" fontSize={11} fill="#6B7383">{t}</text>
          </g>
        ))}
        {days.map((d, i) => {
          const x = L + i * slot + (slot - bw) / 2;
          const hh = Math.max(0, y(0) - y(d.pages));
          const r = Math.min(4, bw / 2, hh);
          return (
            <g key={d.day}>
              {/* hit target: the whole column, taller and wider than the bar */}
              <rect x={L + i * slot} y={T} width={slot} height={H - T - B} fill="transparent"
                tabIndex={0} aria-label={`${dayLabel(d.day, true)}: ${tr("{v0} pages", { v0: d.pages })}`}
                onMouseEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(null)} />
              {d.pages > 0 && (
                <path pointerEvents="none" fill={BAR} opacity={hover == null || hover === i ? 1 : 0.55}
                  d={`M${x},${y(0)} V${y(0) - hh + r} Q${x},${y(0) - hh} ${x + r},${y(0) - hh} H${x + bw - r} Q${x + bw},${y(0) - hh} ${x + bw},${y(0) - hh + r} V${y(0)} Z`} />
              )}
              {i % every === 0 && <text x={L + i * slot + slot / 2} y={H - 6} textAnchor="middle" fontSize={11} fill="#6B7383">{dayLabel(d.day)}</text>}
            </g>
          );
        })}
        <line x1={L} x2={W} y1={y(0)} y2={y(0)} stroke="#C9CED8" strokeWidth={1} />
      </svg>
      {h && hover != null && (
        <div className="pointer-events-none absolute top-0 z-10 rounded-lg border border-line bg-white px-3 py-2 text-xs shadow-md"
          style={{ left: `${Math.min(78, Math.max(0, ((L + hover * slot) / W) * 100))}%` }}>
          <div className="mb-1 font-semibold">{dayLabel(h.day, true)}</div>
          <div className="grid grid-cols-[auto_auto] gap-x-3 tabular-nums">
            <span className="text-muted">{tr("Pages")}</span><span className="text-right font-semibold">{h.pages}</span>
            <span className="text-muted">{tr("New items")}</span><span className="text-right">{h.items}</span>
            <span className="text-muted">{tr("OCR runs")}</span><span className="text-right">{h.ocr}</span>
            <span className="text-muted">{tr("Approved")}</span><span className="text-right">{h.approved}</span>
            <span className="text-muted">{tr("Rejected")}</span><span className="text-right">{h.rejected}</span>
          </div>
        </div>
      )}
    </div>
  );
}

/** v1.26: one calendar month as a PDF (to print or send) or a CSV (to open in Excel), English or Khmer */
function MonthlyReport() {
  const months = useMemo(() => {
    const now = new Date();
    return Array.from({ length: 13 }, (_, k) => {
      const d = new Date(now.getFullYear(), now.getMonth() - k, 1);
      const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
      const name = getLang() === "km" ? `${KM_MONTH[d.getMonth()]} ${d.getFullYear()}` : d.toLocaleDateString("en-GB", { month: "long", year: "numeric" });
      return { key, label: k === 0 ? tr("{v0} (so far)", { v0: name }) : name };
    });
  }, []);
  const [month, setMonth] = useState(months[1].key); // last month: the one a supervisor reports on
  const [lang, setLang] = useState<"en" | "km">(getLang() === "km" ? "km" : "en");
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const save = async (format: "pdf" | "csv") => {
    setBusy(format); setMsg(null);
    try {
      const dest = await pickSavePath(`statistics-${month}-${lang}.${format}`, format);
      const r = await call<{ path: string }>("stats.export", { month, format, lang, tz_offset_min: -new Date().getTimezoneOffset(), dest: dest ?? undefined });
      setMsg({ ok: true, text: tr("Saved to {v0}", { v0: r.path }) });
      void reveal(r.path);
    } catch (e: any) {
      setMsg({ ok: false, text: trMsg(String(e?.message ?? e)) });
    } finally { setBusy(""); }
  };
  return (
    <section className="rounded-xl border border-line bg-white p-5">
      <h2 className="m-0 mb-1 text-base font-semibold">{tr("Monthly report")}</h2>
      <p className="mb-4 mt-0 text-xs text-muted">{tr("The same numbers for one calendar month, to print or send on: a PDF, or a CSV for Excel.")}</p>
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-xs text-muted">{tr("Month")}
          <select className={`${inputCls} !h-10 min-w-[190px]`} value={month} onChange={(e) => setMonth(e.target.value)}>
            {months.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-muted">{tr("Language of the report")}
          <select className={`${inputCls} !h-10 min-w-[150px]`} value={lang} onChange={(e) => setLang(e.target.value as "en" | "km")}>
            <option value="en">English</option>
            <option value="km">ខ្មែរ</option>
          </select>
        </label>
        <Button className="!h-10" disabled={!!busy} onClick={() => save("pdf")}>{busy === "pdf" ? tr("Saving…") : tr("Save PDF")}</Button>
        <Button variant="secondary" className="!h-10" disabled={!!busy} onClick={() => save("csv")}>{busy === "csv" ? tr("Saving…") : tr("Save CSV")}</Button>
      </div>
      {msg && <p className={`mb-0 mt-3 break-all text-xs ${msg.ok ? "text-muted" : "text-[#9B1C1C]"}`} role="status">{msg.text}</p>}
      <AutoReport monthName={(key) => months.find((m) => m.key === key)?.label.replace(/ \(.*\)$/, "") ?? key} />
    </section>
  );
}

type AutoState = { enabled: boolean; last: { month: string; at: string; files: string[] } | null; folder: string; next: string };

/** v1.28: the app saves last month's report by itself on the 1st (English + Khmer, PDF + CSV) */
function AutoReport({ monthName }: { monthName: (key: string) => string }) {
  const [st, setSt] = useState<AutoState | null>(null);
  const [admin, setAdmin] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    call<AutoState>("stats.monthly").then(setSt).catch(() => setSt(null));
    call<{ me: Actor | null; managed: boolean }>("session.whoami").then((w) => setAdmin(can(w.me, w.managed, "admin"))).catch(() => {});
    return onEngineEvent((e) => { if (e.event === "stats.monthly_report") call<AutoState>("stats.monthly").then(setSt).catch(() => {}); });
  }, []);
  if (!st) return null;
  const toggle = async (on: boolean) => {
    setErr("");
    try { setSt(await call<AutoState>("stats.monthly", { enabled: on })); } catch (e: any) { setErr(trMsg(String(e?.message ?? e))); }
  };
  const next = new Date(`${st.next}T00:00:00`);
  const nextLabel = getLang() === "km" ? `${next.getDate()} ${KM_MONTH[next.getMonth()]} ${next.getFullYear()}` : next.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
  return (
    <div className="mt-4 border-t border-line pt-4">
      <label className={`flex items-start gap-3 text-sm ${admin ? "cursor-pointer" : ""}`}>
        <input type="checkbox" className="mt-1 h-4 w-4" checked={st.enabled} disabled={!admin} onChange={(e) => toggle(e.target.checked)} />
        <span>
          <span className="font-medium">{tr("Save last month's report automatically on the 1st of each month")}</span>
          <span className="block text-xs text-muted">{tr("English and Khmer, PDF and CSV, in the archive's exports folder.")}{!admin && ` ${tr("Only an admin can turn this off.")}`}</span>
        </span>
      </label>
      {st.enabled && (
        <p className="mb-0 mt-3 text-xs text-muted">
          {st.last ? tr("Last saved: {v0}.", { v0: monthName(st.last.month) }) : tr("None saved yet.")} {tr("Next: {v0}.", { v0: nextLabel })}
        </p>
      )}
      {st.last && (
        <div className="mt-2 flex flex-wrap gap-2">
          {st.last.files.map((f) => (
            <button key={f} type="button" className="rounded-md border border-line px-2.5 py-1 text-xs hover:bg-paper" onClick={() => void reveal(f)}>
              {f.split(/[\\/]/).pop()}
            </button>
          ))}
        </div>
      )}
      {err && <p className="mb-0 mt-2 text-xs text-[#9B1C1C]" role="alert">{err}</p>}
    </div>
  );
}

const th = "px-4 py-2.5 text-left font-normal";
const td = "px-4 py-2.5 tabular-nums";

export default function Stats({ go }: { go: (r: Route) => void }) {
  const [days, setDays] = useState<(typeof PERIODS)[number]>(30);
  const [r, setR] = useState<Report | null>(null);
  const [err, setErr] = useState("");
  const [asTable, setAsTable] = useState(false);
  useEffect(() => {
    setErr("");
    call<Report>("stats.report", { days, tz_offset_min: -new Date().getTimezoneOffset() })
      .then(setR).catch((e) => setErr(trMsg(String(e?.message ?? e))));
  }, [days]);
  const shown = useMemo(() => (r ? [...r.per_day].reverse().filter((d) => d.pages || d.items || d.ocr || d.submitted || d.approved || d.rejected) : []), [r]);

  return (
    <div className="flex flex-col gap-5 px-8 py-7">
      <header className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="m-0 text-[26px] font-bold">{tr("Statistics")}</h1>
          <span className="text-sm text-muted">{tr("Counted from the audit trail (PREMIS): every capture, OCR run and QC decision. Nothing here can be edited.")}</span>
        </div>
        <div role="group" aria-label={tr("Period")} className="ml-auto flex gap-1 rounded-lg border border-line bg-white p-1">
          {PERIODS.map((p) => (
            <button key={p} aria-pressed={days === p} onClick={() => setDays(p)}
              className={`h-9 rounded-md px-3 text-sm ${days === p ? "bg-ink font-semibold text-white" : "text-muted hover:bg-[#F2F4F7]"}`}>
              {p === 365 ? tr("1 year") : tr("{v0} days", { v0: p })}
            </button>
          ))}
        </div>
      </header>
      {err && <div className="rounded-xl border border-[#F0C2C2] bg-[#FDF2F2] p-4 text-sm text-[#9B1C1C]">{err}</div>}
      {r && (
        <>
          <span className="-mt-2 text-xs text-muted">{dayLabel(r.period.from, true)} – {dayLabel(r.period.to, true)}</span>
          <div className="flex flex-wrap gap-3">
            <Tile label={tr("Pages")} value={r.totals.pages.toLocaleString()}
              sub={tr("{v0} a working day · {v1} working days", { v0: r.totals.pages_per_day, v1: r.totals.active_days })} />
            <Tile label={tr("New items")} value={r.totals.items} sub={tr("{v0} OCR runs", { v0: r.totals.ocr })} />
            <Tile label={tr("Approved")} value={r.totals.approved} sub={tr("{v0} rejected", { v0: r.totals.rejected })} />
            <Tile label={tr("Approved the first time")} value={r.totals.first_time_rate == null ? "—" : `${r.totals.first_time_rate}%`}
              sub={tr("of items reviewed in this period")} />
            <Tile label={tr("Typical wait for QC")} value={dur(r.qc.wait_hours.median)}
              sub={r.qc.wait_hours.reviews ? tr("1 in 10 waited over {v0}", { v0: dur(r.qc.wait_hours.p90) }) : tr("no reviews yet")} />
          </div>

          <section className="rounded-xl border border-line bg-white p-5">
            <div className="mb-3 flex items-center gap-3">
              <h2 className="m-0 text-base font-semibold">{tr("Pages per day")}</h2>
              <button className="ml-auto text-sm text-accent underline" onClick={() => setAsTable((v) => !v)}>
                {asTable ? tr("Show chart") : tr("Show as table")}
              </button>
            </div>
            {asTable ? (
              shown.length === 0 ? <p className="text-sm text-muted">{tr("Nothing in this period.")}</p> : (
                <div className="max-h-[320px] overflow-auto">
                  <table className="w-full border-collapse text-[13px]">
                    <thead className="sticky top-0 bg-white text-xs text-muted"><tr>
                      <th className={th}>{tr("Day")}</th><th className={th}>{tr("Pages")}</th><th className={th}>{tr("New items")}</th>
                      <th className={th}>{tr("OCR runs")}</th><th className={th}>{tr("Submitted")}</th><th className={th}>{tr("Approved")}</th><th className={th}>{tr("Rejected")}</th>
                    </tr></thead>
                    <tbody>{shown.map((d) => (
                      <tr key={d.day} className="border-t border-line">
                        <td className="px-4 py-2.5">{dayLabel(d.day, true)}</td><td className={td}>{d.pages}</td><td className={td}>{d.items}</td>
                        <td className={td}>{d.ocr}</td><td className={td}>{d.submitted}</td><td className={td}>{d.approved}</td><td className={td}>{d.rejected}</td>
                      </tr>))}
                    </tbody>
                  </table>
                </div>
              )
            ) : <PagesChart days={r.per_day} />}
            {(r.sources.captured || r.sources.imported) ? (
              <p className="mb-0 mt-3 text-xs text-muted">
                {tr("{v0} pages photographed at a scan station, {v1} imported from files", { v0: r.sources.captured ?? 0, v1: r.sources.imported ?? 0 })}
                {r.sources.sent_late ? ` · ${tr("{v0} taken while the Lexi Hub was unreachable", { v0: r.sources.sent_late })}` : ""}
              </p>
            ) : null}
          </section>

          <section className="overflow-x-auto rounded-xl border border-line bg-white">
            <h2 className="m-0 px-5 pt-4 text-base font-semibold">{tr("By operator")}</h2>
            {r.per_operator.length === 0 ? <p className="px-5 pb-4 text-sm text-muted">{tr("Nothing in this period.")}</p> : (
              <table className="mt-2 w-full min-w-[720px] border-collapse text-[13px]">
                <thead className="text-xs text-muted"><tr>
                  <th className={th}>{tr("Operator")}</th><th className={th}>{tr("Pages")}</th><th className={th}>{tr("New items")}</th><th className={th}>{tr("OCR runs")}</th>
                  <th className={th}>{tr("Submitted")}</th><th className={th}>{tr("Sent back")}</th><th className={th}>{tr("Reviews done")}</th>
                </tr></thead>
                <tbody>{r.per_operator.map((o) => (
                  <tr key={o.name} className="border-t border-line">
                    <td className="px-4 py-2.5 font-semibold">{o.name === "unassigned" ? tr("No one logged in") : o.name}</td>
                    <td className={td}>{o.pages}</td><td className={td}>{o.items}</td><td className={td}>{o.ocr}</td><td className={td}>{o.submitted}</td>
                    <td className={td}>{o.rejected_own || "—"}</td>
                    <td className={td}>{o.reviews ? tr("{v0} ({v1} approved, {v2} rejected)", { v0: o.reviews, v1: o.approved, v2: o.rejected }) : "—"}</td>
                  </tr>))}
                </tbody>
              </table>
            )}
          </section>

          <div className="grid gap-5 lg:grid-cols-2">
            <section className="rounded-xl border border-line bg-white p-5">
              <h2 className="m-0 mb-1 text-base font-semibold">{tr("Most common QC problems")}</h2>
              <p className="mt-0 text-xs text-muted">{tr("Found by the automated checks when items were submitted.")}</p>
              {r.qc.top_issues.length === 0 ? <p className="text-sm text-muted">{tr("No problems found in this period.")}</p> : (
                <ul className="m-0 flex list-none flex-col gap-2 p-0">
                  {r.qc.top_issues.map((i) => (
                    <li key={i.check} className="flex items-start gap-3 text-sm">
                      <span className={`mt-0.5 rounded px-1.5 text-xs font-semibold ${i.severity === "error" ? "bg-[#FDECEC] text-[#9B1C1C]" : "bg-[#FFF4DC] text-[#7A4B00]"}`}>
                        {i.severity === "error" ? tr("error") : tr("warning")}
                      </span>
                      <span className="flex-1"><b>{checkLabel(i.check)}</b><br /><span className="text-xs text-muted">{trMsg(i.example)}</span></span>
                      <span className="tabular-nums text-muted">{tr("{v0} submissions", { v0: i.submissions })}</span>
                    </li>
                  ))}
                </ul>
              )}
              {r.qc.reject_reasons.length > 0 && (
                <>
                  <h3 className="mb-1 mt-4 text-sm font-semibold">{tr("Reasons given for sending items back")}</h3>
                  <ul className="m-0 flex flex-col gap-1 pl-4 text-sm">
                    {r.qc.reject_reasons.map((x) => <li key={x.reason}>{x.reason}{x.count > 1 ? <span className="text-muted"> × {x.count}</span> : null}</li>)}
                  </ul>
                </>
              )}
            </section>
            <section className="rounded-xl border border-line bg-white p-5">
              <h2 className="m-0 mb-1 text-base font-semibold">{tr("Waiting for QC now")}</h2>
              <p className="mt-0 text-xs text-muted">
                {tr("{v0} drafts · {v1} waiting · {v2} approved · {v3} published", { v0: r.backlog.draft, v1: r.backlog.qc, v2: r.backlog.approved, v3: r.backlog.published })}
              </p>
              {r.qc.waiting_now.length === 0 ? <p className="text-sm text-muted">{tr("Nothing is waiting.")}</p> : (
                <ul className="m-0 flex list-none flex-col p-0">
                  {r.qc.waiting_now.slice(0, 8).map((w) => (
                    <li key={w.id}>
                      <button onClick={() => go({ name: "item", itemId: w.id })} className="flex w-full items-center gap-3 border-t border-line py-2.5 text-left text-sm hover:bg-[#F7F8FA]">
                        <span className="flex-1"><b>{w.title || tr("Untitled")}</b><br /><span className="text-xs text-muted">{w.accession}{w.submitted_by ? ` · ${w.submitted_by}` : ""}</span></span>
                        <span className="tabular-nums text-muted">{dur(w.hours)}</span>
                      </button>
                    </li>
                  ))}
                  {r.qc.waiting_count > 8 && <li className="border-t border-line pt-2 text-xs text-muted">{tr("and {v0} more in Quality control", { v0: r.qc.waiting_count - 8 })}</li>}
                </ul>
              )}
            </section>
          </div>
          <MonthlyReport />
        </>
      )}
    </div>
  );
}

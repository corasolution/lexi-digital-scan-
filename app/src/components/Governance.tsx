import { tr } from "../i18n";
// Archive governance UI: operator login, QC panel, PREMIS history, capture session (colour target + ppi),
// operators admin, integrity (fixity / validation) and QC settings.
import { useEffect, useRef, useState } from "react";
import { Badge, Button, Field, inputCls } from "./ui";
import { call, fileUrl, pickFolder } from "../lib/engine";
import { getLang, roleLabel, setLang } from "../i18n";
import { checkLabel, trMsg } from "../i18n/messages";
import type { Item } from "../lib/types";

export interface Actor { id: string; name: string; role: "operator" | "cataloguer" | "approver" | "admin" }
export const RANK = { operator: 0, cataloguer: 1, approver: 2, admin: 3 } as const;
export const can = (me: Actor | null, managed: boolean, role: keyof typeof RANK) => !managed || (!!me && RANK[me.role] >= RANK[role]);

export const STATUS_TONE = { draft: "plain", qc: "accent", approved: "ok", published: "ok" } as const;
export const STATUS_LABEL: Record<string, string> = { draft: tr("Draft"), qc: tr("Waiting QC"), approved: tr("Approved"), published: tr("Published") };
export function StatusBadge({ status }: { status?: string }) {
  const s = (status ?? "draft") as keyof typeof STATUS_TONE;
  return <Badge tone={STATUS_TONE[s] ?? "plain"}>{STATUS_LABEL[s] ?? s}</Badge>;
}

// ------------------------------------------------------------------ login
export function Login({ onIn }: { onIn: (a: Actor) => void }) {
  const [ops, setOps] = useState<{ id: string; name: string; role: string; active: boolean }[]>([]);
  const [sel, setSel] = useState<string>("");
  const [pin, setPin] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    call<any>("operators.list").then((r) => {
      const a = r.operators.filter((o: any) => o.active);
      setOps(a);
      setSel(a[0]?.id ?? "");
    });
  }, []);
  const go = async () => {
    try {
      setErr(null);
      onIn(await call<Actor>("session.login", { id: sel, pin }));
    } catch (e: any) {
      setErr(String(e?.message ?? e).split("\n")[0]);
      setPin("");
    }
  };
  return (
    <div className="flex h-full items-center justify-center bg-[#F4F5F7]">
      <form onSubmit={(e) => { e.preventDefault(); void go(); }} className="flex w-[380px] flex-col gap-4 rounded-2xl border border-line bg-white p-7 shadow-sm">
        <LanguageSwitch />
        <div>
          <h1 className="m-0 text-[22px] font-bold">{tr("Who is working?")}</h1>
          <p className="mt-1 mb-0 text-sm text-muted">{tr("This archive records who captures, edits and approves every item.")}</p>
        </div>
        <div className="flex flex-col gap-1.5" role="radiogroup" aria-label={tr("Operator")}>
          {ops.map((o) => (
            <button type="button" key={o.id} role="radio" aria-checked={sel === o.id} onClick={() => setSel(o.id)}
              className={`flex items-center justify-between rounded-lg border px-3 py-2.5 text-left text-sm ${sel === o.id ? "border-accent bg-accent-soft font-semibold" : "border-line"}`}>
              <span>{o.name}</span><span className="text-xs text-muted">{roleLabel(o.role)}</span>
            </button>
          ))}
        </div>
        <Field label={tr("PIN")}>
          <input className={inputCls} type="password" inputMode="numeric" autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value)} autoFocus />
        </Field>
        {err && <div role="alert" className="text-sm text-bad">{err}</div>}
        <Button type="submit" disabled={!sel || pin.length < 4}>{tr("Log in")}</Button>
      </form>
    </div>
  );
}

// ------------------------------------------------------------------ QC panel (item)
export function QcPanel({ item, me, managed, onChanged }: { item: Item; me: Actor | null; managed: boolean; onChanged: () => void }) {
  const [q, setQ] = useState<any>(null);
  const [expected, setExpected] = useState<string>("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const load = () => call<any>("qc.get", { id: item.id }).then((r) => { setQ(r); setExpected(r.expected_pages ? String(r.expected_pages) : ""); });
  useEffect(() => { void load(); }, [item.id]);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await fn(); await load(); onChanged(); } catch (e: any) { setErr(String(e?.message ?? e).split("\n")[0]); } finally { setBusy(false); }
  };
  if (!q) return null;
  const checks = q.checks ?? {};
  const mine = managed && me && (me.id === q.submitted_by || me.name === q.submitted_by);
  return (
    <div className="flex flex-col gap-4 text-sm">
      <div className="flex items-center gap-2"><span className="font-semibold">{tr("Status")}</span><StatusBadge status={q.status} />
        {q.decision === "rejected" && q.status === "draft" && <span className="text-xs text-bad">{tr("Rejected:")}{" "}{q.reason}</span>}
      </div>
      {item.type !== "object" && (
        <Field label={tr("Expected pages (from the catalogue record or colophon)")}>
          <div className="flex gap-2">
            <input className={`${inputCls} w-28`} type="number" min={1} value={expected} onChange={(e) => setExpected(e.target.value)} disabled={q.status !== "draft"} />
            <Button variant="secondary" className="!h-[42px]" disabled={busy || q.status !== "draft"} onClick={() => act(() => call("qc.set_expected", { id: item.id, pages: expected ? Number(expected) : null }))}>{tr("Save")}</Button>
          </div>
        </Field>
      )}
      <div className="flex items-center gap-2">
        <span className="mr-auto font-semibold">{tr("Automated checks")}</span>
        <Button variant="secondary" className="!h-9" disabled={busy} onClick={() => act(() => call("qc.check", { id: item.id }))}>{tr("Run checks")}</Button>
      </div>
      {checks.issues ? (
        checks.issues.length === 0 ? <div className="rounded-lg bg-ok-soft px-3 py-2 text-ok">{tr("All checks pass ·")}{" "}{checks.pages}{" "}{tr("pages")}</div> : (
          <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
            {checks.issues.map((i: any, k: number) => (
              <li key={k} className={`rounded-lg px-3 py-2 ${i.severity === "error" ? "bg-bad-soft text-bad" : "bg-[#FFF6E5] text-[#8A5A00]"}`}>
                <span className="font-semibold">{checkLabel(i.check)}</span> · {trMsg(i.message)}
              </li>
            ))}
          </ul>
        )
      ) : <span className="text-muted">{tr("Not checked yet.")}</span>}

      {q.status === "draft" && (
        <div className="flex flex-col gap-2 border-t border-line pt-4">
          <Field label={tr("Note to the reviewer (required if errors remain)")}>
            <textarea className={`${inputCls} h-16 py-2`} value={note} onChange={(e) => setNote(e.target.value)} />
          </Field>
          <Button disabled={busy || !can(me, managed, "operator")} onClick={() => act(() => call("qc.submit", { id: item.id, override_note: note || null }))}>{tr("Submit for QC review")}</Button>
        </div>
      )}
      {q.status === "qc" && (
        <div className="flex flex-col gap-2 border-t border-line pt-4">
          <span className="text-muted">{tr("Submitted by")}{" "}{q.submitted_by_name ?? "—"} · {q.submitted_at?.slice(0, 16).replace("T", " ")}{q.reason ? tr(" · note: {v0}", { v0: q.reason }) : ""}</span>
          {mine ? <span className="text-[#8A5A00]">{tr("You submitted this item — another approver must review it.")}</span> : !can(me, managed, "approver") ? <span className="text-muted">{tr("Needs an approver.")}</span> : (
            <>
              <Field label={tr("Reason (required to reject)")}>
                <textarea className={`${inputCls} h-16 py-2`} value={note} onChange={(e) => setNote(e.target.value)} />
              </Field>
              <div className="flex gap-2">
                <Button className="flex-1" disabled={busy} onClick={() => act(() => call("qc.approve", { id: item.id, note: note || null }))}>{tr("Approve")}</Button>
                <Button variant="secondary" className="flex-1" disabled={busy || !note.trim()} onClick={() => act(() => call("qc.reject", { id: item.id, reason: note }))}>{tr("Reject → draft")}</Button>
              </div>
            </>
          )}
        </div>
      )}
      {(q.status === "approved" || q.status === "published") && (
        <div className="flex flex-col gap-2 border-t border-line pt-4">
          <span className="text-muted">{tr("Reviewed by")}{" "}{q.reviewed_by_name} · {q.reviewed_at?.slice(0, 16).replace("T", " ")}</span>
          {can(me, managed, "approver") && (
            <div className="flex gap-2">
              <input className={`${inputCls} flex-1`} placeholder={tr("Why it needs changes")} value={note} onChange={(e) => setNote(e.target.value)} />
              <Button variant="secondary" disabled={busy || !note.trim()} onClick={() => act(() => call("qc.reopen", { id: item.id, reason: note }))}>{tr("Reopen")}</Button>
            </div>
          )}
        </div>
      )}
      {err && <div role="alert" className="text-bad">{err}</div>}
    </div>
  );
}

// ------------------------------------------------------------------ PREMIS history (item)
const EV_TONE: Record<string, string> = { success: "text-ok", failure: "text-bad", warning: "text-[#8A5A00]" };
export function HistoryPanel({ item }: { item: Item }) {
  const [evs, setEvs] = useState<any[]>([]);
  useEffect(() => { call<any[]>("premis.events", { id: item.id }).then(setEvs); }, [item.id]);
  return (
    <div className="flex flex-col gap-2 text-[13px]">
      <span className="text-xs text-muted">{tr("PREMIS 3 event log · append-only · exported as premis.xml in every package")}</span>
      <ol className="m-0 flex list-none flex-col p-0">
        {[...evs].reverse().map((e) => (
          <li key={e.id} className="flex gap-3 border-b border-line py-2.5">
            <span className="w-[86px] shrink-0 text-xs text-muted">{e.datetime.slice(0, 10)}<br />{e.datetime.slice(11, 16)}</span>
            <div className="flex min-w-0 flex-col gap-0.5">
              <span><span className="font-semibold capitalize">{e.type}</span> <span className={EV_TONE[e.outcome] ?? ""}>· {e.outcome}</span></span>
              <span className="break-words text-[#4A5263]">{e.detail}</span>
              <span className="text-xs text-muted">{e.actor_name}{e.actor_role ? ` (${e.actor_role})` : ""}</span>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

// ------------------------------------------------------------------ capture session (scan station)
export function SessionPanel({ grab, onChange, tethered = false }: { grab: () => string | null; onChange?: (s: any) => void; tethered?: boolean }) {
  const [s, setS] = useState<any>(null);
  const [chart, setChart] = useState<"classic" | "sg140">("classic");
  const [cgats, setCgats] = useState<{ name: string; text: string } | null>(null);
  const [device, setDevice] = useState("");
  const [lighting, setLighting] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [ppiMode, setPpiMode] = useState<{ img: string; pts: [number, number][]; w: number; h: number } | null>(null);
  const [mm, setMm] = useState("100");
  const imgRef = useRef<HTMLImageElement>(null);
  const load = () => call<any>("session.current").then((r) => { setS(r); onChange?.(r); });
  useEffect(() => { void load(); }, []);
  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); await load(); } catch (e: any) { setErr(String(e?.message ?? e).split("\n")[0]); } };
  const t = s?.target ?? {};
  const grade = s && t.stars >= 3 && s.ppi ? "master" : "access";

  if (!s)
    return (
      <div className="flex flex-col gap-2 rounded-xl bg-[#1C212C] p-3 text-xs text-[#C9CFDA]">
        <span className="text-sm font-semibold text-white">{tr("Capture session")}</span>
        <span>{tr("Start one per setup (camera, lens, lights). Without it, captures are access-grade only.")}</span>
        <input className="h-9 rounded-md bg-ink-3 px-2 text-white" placeholder={tr("Camera + lens")} value={device} onChange={(e) => setDevice(e.target.value)} />
        <input className="h-9 rounded-md bg-ink-3 px-2 text-white" placeholder={tr("Lighting (e.g. 2× 5000K CRI95 at 45°)")} value={lighting} onChange={(e) => setLighting(e.target.value)} />
        <Button className="!h-9" onClick={() => act(() => call("session.start", { device, lighting }))}>{tr("Start session")}</Button>
        {err && <span className="text-[#FF9C9C]">{err}</span>}
      </div>
    );
  return (
    <div className="flex flex-col gap-2 rounded-xl bg-[#1C212C] p-3 text-xs text-[#C9CFDA]">
      <div className="flex items-center gap-2">
        <span className="mr-auto text-sm font-semibold text-white">{tr("Session")}</span>
        <span className={`rounded px-1.5 py-0.5 font-semibold ${grade === "master" ? "bg-[#1F5135] text-[#9BE3B5]" : "bg-[#4E3B12] text-[#F4C76A]"}`}>{grade === "master" ? tr("Master grade") : tr("Access grade")}</span>
      </div>
      <span className="truncate">{s.device || "camera"} · {s.lighting || tr("lighting not noted")}</span>
      <div className="flex items-center gap-2">
        <span className="mr-auto">{tr("Colour target:")}{" "}{t.found ? <b className="text-white">{"★".repeat(t.stars)}{"☆".repeat(4 - t.stars)} ΔE {t.metrics.mean_de2000}</b> : t.verdict ? <span className="text-[#FF9C9C]">{tr("not found")}</span> : tr("not shot")}</span>
        <button className="rounded bg-ink-3 px-2 py-1 text-white" disabled={chart === "sg140" && !cgats} onClick={() => {
          const ref = { chart, reference_cgats: cgats?.text };
          if (tethered) { void act(() => call("tether.target", { session: s.id, ...ref })); return; }
          const f = grab(); if (f) void act(() => call("session.target", { id: s.id, image_b64: f, ...ref }));
        }}>{tr("Shoot target")}</button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label={tr("Colour chart")} className="h-8 rounded-md bg-ink-3 px-1.5 text-white" value={chart} onChange={(e) => setChart(e.target.value as "classic" | "sg140")}>
          <option value="classic">{tr("ColorChecker Classic (24)")}</option>
          <option value="sg140">{tr("ColorChecker Digital SG (140)")}</option>
        </select>
        <label className="cursor-pointer text-[#A3ABBA] underline">
          {cgats ? tr("Reference: {v0}", { v0: cgats.name }) : chart === "sg140" ? tr("Load the chart's reference file (CGATS) — required") : tr("Own reference (CGATS)…")}
          <input type="file" accept=".txt,.cgats,.cie,.it8" className="hidden" onChange={async (e) => { const f = e.target.files?.[0]; if (f) setCgats({ name: f.name, text: await f.text() }); e.target.value = ""; }} />
        </label>
      </div>
      {t.found === false && t.verdict && <span className="text-[#F4C76A]">• {trMsg(t.verdict)}</span>}
      {t.advice?.map((a: string) => <span key={a} className="text-[#F4C76A]">• {trMsg(a)}</span>)}
      <div className="flex items-center gap-2">
        <span className="mr-auto">{tr("Resolution:")}{" "}{s.ppi ? <b className="text-white">{Math.round(s.ppi)}{" "}{tr("ppi measured")}</b> : tr("not measured")}</span>
        <button className="rounded bg-ink-3 px-2 py-1 text-white" onClick={() => {
          if (tethered) { void act(async () => { const fr = await call<any>("tether.frame"); setPpiMode({ img: fr.image, pts: [], w: fr.width, h: fr.height }); }); return; }
          const f = grab(); if (f) setPpiMode({ img: f, pts: [], w: 0, h: 0 });
        }}>{tr("Measure ruler")}</button>
      </div>
      <button className="self-start text-[#A3ABBA] underline" onClick={() => act(() => call("session.end", { id: s.id }))}>{tr("End session")}</button>
      {err && <span className="text-[#FF9C9C]">{err}</span>}

      {ppiMode && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6" role="dialog" aria-label={tr("Measure resolution")}>
          <div className="flex max-h-full max-w-[1000px] flex-col gap-3 rounded-xl bg-white p-4 text-sm text-ink">
            <span className="font-semibold">{tr("Click two marks on the ruler (")}{ppiMode.pts.length}{tr("/2), then enter their distance.")}</span>
            <div className="relative">
              <img ref={imgRef} src={ppiMode.img} alt={tr("Frame with ruler")} className="block max-h-[60vh] max-w-full cursor-crosshair"
                onLoad={(e) => { const i = e.currentTarget; setPpiMode((m) => m && (m.w ? m : { ...m, w: i.naturalWidth, h: i.naturalHeight })); }}
                onClick={(e) => {
                  const r = e.currentTarget.getBoundingClientRect();
                  const p: [number, number] = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
                  setPpiMode((m) => m && { ...m, pts: m.pts.length >= 2 ? [p] : [...m.pts, p] });
                }} />
              <svg className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1 1" preserveAspectRatio="none">
                {ppiMode.pts.length === 2 && <line x1={ppiMode.pts[0][0]} y1={ppiMode.pts[0][1]} x2={ppiMode.pts[1][0]} y2={ppiMode.pts[1][1]} stroke="#E0533D" strokeWidth={0.004} />}
              </svg>
              {ppiMode.pts.map((p, i) => <span key={i} className="pointer-events-none absolute h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-[#E0533D]" style={{ left: `${p[0] * 100}%`, top: `${p[1] * 100}%` }} />)}
            </div>
            <div className="flex items-center gap-2">
              <input className={`${inputCls} w-28`} type="number" value={mm} onChange={(e) => setMm(e.target.value)} aria-label={tr("Distance in millimetres")} />{" "}{tr("mm")}
              <Button className="ml-auto" disabled={ppiMode.pts.length !== 2} onClick={() => { const m = ppiMode; setPpiMode(null); void act(() => call("session.ppi", { id: s.id, p1: m.pts[0], p2: m.pts[1], mm: Number(mm), width: m.w, height: m.h })); }}>{tr("Save resolution")}</Button>
              <Button variant="secondary" onClick={() => setPpiMode(null)}>{tr("Cancel")}</Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ settings sections
export function OperatorsAdmin({ me, onChanged }: { me: Actor | null; onChanged: () => void }) {
  const [list, setList] = useState<any>(null);
  const [name, setName] = useState("");
  const [role, setRole] = useState("operator");
  const [pin, setPin] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const load = () => call<any>("operators.list").then(setList);
  useEffect(() => { void load(); }, []);
  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); await load(); onChanged(); } catch (e: any) { setErr(String(e?.message ?? e).split("\n")[0]); } };
  if (!list) return null;
  const admin = !list.managed || me?.role === "admin";
  return (
    <div className="flex flex-col gap-3 text-sm">
      {!list.managed && <p className="m-0 rounded-lg bg-[#FFF6E5] px-3 py-2 text-[#8A5A00]">{tr("Single-user mode: nobody logs in and actions are recorded as “unassigned”. Add the first operator (they become admin) to switch on logins, roles and four-eyes QC.")}</p>}
      {list.operators.length > 0 && (
        <table className="w-full border-collapse text-[13px]">
          <thead><tr className="text-left text-xs text-muted"><th className="py-1.5">{tr("Name")}</th><th>{tr("Role")}</th><th>{tr("Active")}</th></tr></thead>
          <tbody>
            {list.operators.map((o: any) => (
              <tr key={o.id} className="border-t border-line">
                <td className="py-2">{o.name}</td>
                <td>{admin ? <select className="rounded border border-line px-1 py-0.5" value={o.role} onChange={(e) => act(() => call("operators.update", { id: o.id, role: e.target.value }))}>{Object.keys(RANK).map((r) => <option key={r} value={r}>{roleLabel(r)}</option>)}</select> : roleLabel(o.role)}</td>
                <td>{admin ? <input type="checkbox" checked={o.active} onChange={(e) => act(() => call("operators.update", { id: o.id, active: e.target.checked }))} aria-label={tr("{v0} active", { v0: o.name })} /> : o.active ? "yes" : "no"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {admin && (
        <div className="flex flex-wrap items-end gap-2">
          <Field label={tr("Name")}><input className={`${inputCls} w-44`} value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Field label={tr("Role")}><select className={inputCls} value={role} onChange={(e) => setRole(e.target.value)}>{Object.keys(RANK).map((r) => <option key={r} value={r}>{roleLabel(r)}</option>)}</select></Field>
          <Field label={tr("PIN (4+ digits)")}><input className={`${inputCls} w-28`} type="password" value={pin} onChange={(e) => setPin(e.target.value)} /></Field>
          <Button disabled={!name || pin.length < 4} onClick={() => act(async () => { await call("operators.create", { name, role, pin }); setName(""); setPin(""); })}>{tr("Add operator")}</Button>
        </div>
      )}
      {err && <div role="alert" className="text-bad">{err}</div>}
    </div>
  );
}

export function IntegrityPanel({ me, managed }: { me: Actor | null; managed: boolean }) {
  const [fx, setFx] = useState<any>(null);
  const [qs, setQs] = useState<any>(null);
  const [tools, setTools] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const load = () => { void call("fixity.status").then(setFx); void call("qc.settings").then(setQs); void call("validate.tools").then(setTools); };
  useEffect(load, []);
  const admin = !managed || me?.role === "admin";
  return (
    <div className="flex flex-col gap-3 text-sm">
      {fx && (
        <div className={`rounded-lg px-3 py-2 ${fx.failed.length ? "bg-bad-soft text-bad" : "bg-ok-soft text-ok"}`}>
          {fx.failed.length ? tr("{v0} item(s) FAILED fixity: {v1} — restore from backup", { v0: fx.failed.length, v1: fx.failed.map((f: any) => f.accession).join(", ") }) : fx.checked ? tr("Fixity OK · {v0} of {v1} items re-checked · last {v2}", { v0: fx.checked, v1: fx.items, v2: fx.last.slice(0, 16).replace("T", " ") }) : tr("{v0} items checksummed at capture · no scheduled re-check due yet", { v0: fx.items })}
          <div className="text-xs opacity-80">{tr("Every item is re-hashed (SHA-256) every")}{" "}{fx.every_days}{" "}{tr("days in the background.")}</div>
        </div>
      )}
      <div className="flex gap-2">
        <Button variant="secondary" onClick={async () => { const r = await call<any>("fixity.run"); setMsg(tr("{v0} fixity checks queued", { v0: r.jobs.length })); }}>{tr("Check all files now")}</Button>
        {msg && <span className="self-center text-muted">{msg}</span>}
      </div>
      {tools && (
        <div className="flex flex-col gap-1 text-xs text-muted">
          {/* v1.25: Siegfried ships with the app; JHOVE / veraPDF stay optional installs */}
          <span>
            {tools.siegfried_info?.version
              ? tr("Format identification: Siegfried {v0} · PRONOM {v1}", { v0: tools.siegfried_info.version, v1: tools.siegfried_info.pronom || tools.siegfried_info.signature_date || "?" })
                + (tools.siegfried_info.bundled ? ` ${tr("(included with the app)")}` : ` ${tr("(installed on this PC)")}`)
              : tr("Format identification: built-in check (no PRONOM IDs — Siegfried is not in this installation)")}
          </span>
          <span>
            {tr("Format tools: Siegfried")}{" "}{tools.siegfried ? "✓" : "—"}{" "}{tr("· JHOVE")}{" "}{tools.jhove ? "✓" : "—"}{" "}{tr("· veraPDF")}{" "}{tools.verapdf ? "✓" : "—"}
            {!(tools.jhove && tools.verapdf) && tr(" (built-in checks where JHOVE or veraPDF are missing; install them on PATH for full validation)")}
          </span>
        </div>
      )}
      {qs && (
        <div className="flex flex-col gap-2 border-t border-line pt-3">
          <label className="flex items-center gap-2"><input type="checkbox" disabled={!admin} checked={qs.qc_required} onChange={async (e) => setQs(await call("qc.settings", { qc_required: e.target.checked }))} />{" "}{tr("Only approved items can be exported or pushed")}</label>
          <label className="flex items-center gap-2"><input type="checkbox" disabled={!admin} checked={qs.require_masters} onChange={async (e) => setQs(await call("qc.settings", { require_masters: e.target.checked }))} />{" "}{tr("QC requires master-grade originals (colour target + measured ppi)")}</label>
        </div>
      )}
    </div>
  );
}

export { fileUrl };

// ------------------------------------------------------------------ OAIS storage (settings)
export function StoragePanel({ me, managed }: { me: Actor | null; managed: boolean }) {
  const [st, setSt] = useState<any>(null);
  const [kind, setKind] = useState<"folder" | "s3">("folder");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [media, setMedia] = useState("nas");
  const [offsite, setOffsite] = useState(false);
  const [s3, setS3] = useState({ endpoint: "", bucket: "", prefix: "", region: "us-east-1", access_key: "", secret_key: "", lock_days: 0, lock_mode: "GOVERNANCE" });
  const [keysFor, setKeysFor] = useState<{ id: string; access_key: string; secret_key: string } | null>(null);
  const [drill, setDrill] = useState<{ target: string; dest: string } | null>(null);
  const [ret, setRet] = useState<{ keep: number; age: number } | null>(null);
  const [prunePlan, setPrunePlan] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => call<any>("storage.status").then((s) => { setSt(s); setRet((r) => r ?? { keep: s.retention.keep_versions ?? 0, age: s.retention.min_age_days }); });
  useEffect(() => { void load(); }, []);
  const act = async (fn: () => Promise<unknown>) => { setErr(null); setMsg(null); try { await fn(); await load(); } catch (e: any) { setErr(String(e?.message ?? e).split("\n")[0]); } };
  const admin = !managed || me?.role === "admin";
  if (!st) return null;
  const pol = st.policy;
  const where = (t: any) => t.kind === "s3" ? `s3://${t.bucket}${t.prefix ? "/" + t.prefix : ""} · ${t.endpoint}` : t.path;
  return (
    <div className="flex flex-col gap-3 text-sm">
      <div className={`rounded-lg px-3 py-2 ${pol.met ? "bg-ok-soft text-ok" : "bg-[#FFF6E5] text-[#8A5A00]"}`}>
        <b>{tr("3-2-1 rule")}{" "}{pol.met ? tr("met") : tr("not met")}</b>{" "}{tr("— every item needs 3 copies (this archive + 2 replicas), on 2 kinds of media, 1 off-site.")}
        {!pol.met && st.items > 0 && <div className="text-xs">{pol.below_count}{" "}{tr("of")}{" "}{st.items}{" "}{tr("items below policy")}{pol.below[0] ? tr(" (e.g. {v0}: {v1} copies{v2})", { v0: pol.below[0].accession, v1: pol.below[0].copies, v2: pol.below[0].offsite ? "" : tr(", none off-site") }) : ""}.</div>}
      </div>
      {st.drill?.due && (
        <div role="status" className="rounded-lg bg-[#FFF6E5] px-3 py-2 text-[#8A5A00]">
          <b>{st.drill.last ? tr("Restore drill overdue") : tr("No restore drill yet")}</b>{" "}
          {st.drill.last ? tr("— the last one was {v0} days ago. Run one at least every {v1} days.", { v0: st.drill.age_days, v1: st.drill.every_days }) : tr("— prove the replicas can rebuild the archive: Restore drill…")}
        </div>
      )}
      {st.drill?.last && !st.drill.due && <div className="text-xs text-muted">{tr("Last restore drill: {v0} days ago, {v1}", { v0: st.drill.age_days, v1: st.drill.last.ok ? tr("passed") : tr("FAILED") })}</div>}
      {st.targets.length > 0 && (
        <table className="w-full border-collapse text-[13px]">
          <thead><tr className="text-left text-xs text-muted"><th className="py-1.5">{tr("Replica")}</th><th>{tr("Media")}</th><th>{tr("Current")}</th><th>{tr("Stale")}</th><th>{tr("Damaged")}</th><th>{tr("Missing")}</th><th>{tr("Size")}</th></tr></thead>
          <tbody>
            {st.targets.map((t: any) => (
              <tr key={t.id} className="border-t border-line align-top">
                <td className="py-2">
                  <div className="font-medium">{t.name}{t.offsite ? tr(" · off-site") : ""}{t.lock_days ? tr(" · locked {v0} d", { v0: t.lock_days }) : ""}</div>
                  <div className="max-w-[300px] truncate text-xs text-muted">{t.reachable ? where(t) : (t.problem ? t.problem : tr("NOT REACHABLE — {v0}", { v0: where(t) }))}</div>
                  {t.kind === "s3" && !t.reachable && admin && <button className="text-xs text-accent underline" onClick={() => setKeysFor({ id: t.id, access_key: "", secret_key: "" })}>{tr("Enter keys for this computer…")}</button>}
                </td>
                <td>{t.media}</td>
                <td className="text-ok">{t.current}</td><td>{t.stale}</td>
                <td className={t.damaged ? "font-semibold text-bad" : ""}>{t.damaged}</td><td>{t.missing}</td>
                <td>{(t.bytes / 1e9).toFixed(2)}{" "}{tr("GB")}{t.free_bytes != null ? <div className="text-xs text-muted">{(t.free_bytes / 1e9).toFixed(0)}{" "}{tr("GB free")}</div> : null}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {keysFor && (
        <div className="flex flex-wrap items-end gap-2 rounded-lg border border-line p-3">
          <Field label={tr("Access key")}><input className={`${inputCls} w-48`} value={keysFor.access_key} onChange={(e) => setKeysFor({ ...keysFor, access_key: e.target.value })} /></Field>
          <Field label={tr("Secret key")}><input type="password" className={`${inputCls} w-56`} value={keysFor.secret_key} onChange={(e) => setKeysFor({ ...keysFor, secret_key: e.target.value })} /></Field>
          <Button disabled={!keysFor.access_key || !keysFor.secret_key} onClick={() => act(async () => { await call("storage.credentials", keysFor); setKeysFor(null); setMsg(tr("Keys saved on this computer")); })}>{tr("Save keys")}</Button>
          <Button variant="ghost" onClick={() => setKeysFor(null)}>{tr("Cancel")}</Button>
        </div>
      )}
      {st.targets.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => act(async () => { const r = await call<any>("storage.run"); setMsg(r.jobs.length ? tr("{v0} AIP copies queued", { v0: r.jobs.length }) : tr("All replicas are current")); })}>{tr("Replicate now")}</Button>
          <Button variant="secondary" onClick={() => act(async () => { const r = await call<any>("storage.verify"); setMsg(tr("{v0} replica checks queued", { v0: r.jobs.length })); })}>{tr("Verify replicas")}</Button>
          {admin && <Button variant="secondary" onClick={() => setDrill({ target: st.targets[0].id, dest: "" })}>{tr("Restore drill…")}</Button>}
        </div>
      )}
      {drill && (
        <div className="flex flex-col gap-2 rounded-lg border border-line p-3">
          <span className="text-xs text-muted">{tr("Rebuilds a complete archive from ONE replica into an empty folder and re-checks every checksum. Do this at least once a year (OAIS / 3-2-1 practice).")}</span>
          <div className="flex flex-wrap items-end gap-2">
            <Field label={tr("From replica")}><select className={inputCls} value={drill.target} onChange={(e) => setDrill({ ...drill, target: e.target.value })}>{st.targets.map((t: any) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></Field>
            <Field label={tr("Into empty folder")}><div className="flex gap-2"><input className={`${inputCls} w-72`} value={drill.dest} onChange={(e) => setDrill({ ...drill, dest: e.target.value })} /><Button variant="secondary" className="!h-[42px]" onClick={async () => { const p = await pickFolder(); if (p) setDrill({ ...drill, dest: p }); }}>{tr("Choose…")}</Button></div></Field>
            <Button disabled={!drill.dest} onClick={() => act(async () => { const r = await call<any>("storage.recover", { target: drill.target, dest: drill.dest }); setDrill(null); setMsg(r.ok ? tr("Restore drill passed: {v0} items, {v1} files, all checksums match", { v0: r.items, v1: r.files }) : tr("Restore drill FAILED: {v0}", { v0: JSON.stringify({ bad: r.bad_aips, fixity: r.fixity_failed }) })); })}>{tr("Run drill")}</Button>
          </div>
        </div>
      )}
      {admin && st.targets.length > 0 && ret && (
        <div className="flex flex-col gap-2 border-t border-line pt-3">
          <span className="text-xs text-muted">{tr("Retention: every change makes a new AIP version. Keep all (OAIS default), or keep only the newest few. Versions under S3 Object Lock are never deleted before their date.")}</span>
          <div className="flex flex-wrap items-end gap-2">
            <Field label={tr("Keep versions (0 = all)")}><input type="number" min={0} className={`${inputCls} w-28`} value={ret.keep} onChange={(e) => setRet({ ...ret, keep: Number(e.target.value) })} /></Field>
            <Field label={tr("Never prune younger than (days)")}><input type="number" min={0} className={`${inputCls} w-28`} value={ret.age} onChange={(e) => setRet({ ...ret, age: Number(e.target.value) })} /></Field>
            <Button variant="secondary" onClick={() => act(async () => { await call("storage.policy", { keep_versions: ret.keep, min_age_days: ret.age }); setPrunePlan(await call("storage.prune", { dry_run: true })); })}>{tr("Save + preview pruning")}</Button>
          </div>
          {prunePlan && (
            <div className="rounded-lg border border-line p-3">
              {prunePlan.note ? <span className="text-muted">{tr("Nothing to prune: every AIP version is kept.")}</span> : prunePlan.candidates.length === 0 ? <span className="text-muted">{tr("Nothing to prune.")}</span> : (
                <>
                  <div>{tr("{v0} old AIP version(s) would be deleted:", { v0: prunePlan.candidates.length })}</div>
                  <ul className="m-0 max-h-32 overflow-auto pl-4 text-xs">{prunePlan.candidates.slice(0, 30).map((c: any, i: number) => <li key={i}>{c.accession} v{c.aip_version} · {c.target} · {c.bagged}</li>)}</ul>
                  <Button variant="danger" className="mt-2" onClick={() => act(async () => { const r = await call<any>("storage.prune", { dry_run: false }); setPrunePlan(null); setMsg(tr("{v0} deleted, {v1} kept by Object Lock", { v0: r.deleted.length, v1: r.locked.length })); })}>{tr("Delete these versions")}</Button>
                </>
              )}
            </div>
          )}
        </div>
      )}
      {admin && (
        <div className="flex flex-col gap-2 border-t border-line pt-3">
          <div className="flex gap-3" role="radiogroup" aria-label={tr("Replica type")}>
            <label className="flex items-center gap-1.5"><input type="radio" checked={kind === "folder"} onChange={() => setKind("folder")} />{" "}{tr("Folder (disk, NAS, USB)")}</label>
            <label className="flex items-center gap-1.5"><input type="radio" checked={kind === "s3"} onChange={() => { setKind("s3"); setMedia("cloud"); setOffsite(true); }} />{" "}{tr("S3 bucket (cloud or on-prem)")}</label>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <Field label={tr("Replica name")}><input className={`${inputCls} w-40`} value={name} onChange={(e) => setName(e.target.value)} placeholder={tr("NAS, USB off-site…")} /></Field>
            {kind === "folder" ? (
              <Field label={tr("Folder")}><div className="flex gap-2"><input className={`${inputCls} w-64`} value={path} onChange={(e) => setPath(e.target.value)} /><Button variant="secondary" className="!h-[42px]" onClick={async () => { const p = await pickFolder(); if (p) setPath(p); }}>{tr("Choose…")}</Button></div></Field>
            ) : (
              <>
                <Field label={tr("Endpoint")}><input className={`${inputCls} w-64`} value={s3.endpoint} onChange={(e) => setS3({ ...s3, endpoint: e.target.value })} placeholder="https://s3.ap-southeast-1.amazonaws.com" /></Field>
                <Field label={tr("Bucket")}><input className={`${inputCls} w-40`} value={s3.bucket} onChange={(e) => setS3({ ...s3, bucket: e.target.value })} /></Field>
                <Field label={tr("Folder in bucket")}><input className={`${inputCls} w-32`} value={s3.prefix} onChange={(e) => setS3({ ...s3, prefix: e.target.value })} /></Field>
                <Field label={tr("Region")}><input className={`${inputCls} w-36`} value={s3.region} onChange={(e) => setS3({ ...s3, region: e.target.value })} /></Field>
                <Field label={tr("Access key")}><input className={`${inputCls} w-44`} value={s3.access_key} onChange={(e) => setS3({ ...s3, access_key: e.target.value })} /></Field>
                <Field label={tr("Secret key")}><input type="password" className={`${inputCls} w-52`} value={s3.secret_key} onChange={(e) => setS3({ ...s3, secret_key: e.target.value })} /></Field>
                <Field label={tr("Object Lock (days, 0 = off)")}><input type="number" min={0} className={`${inputCls} w-28`} value={s3.lock_days} onChange={(e) => setS3({ ...s3, lock_days: Number(e.target.value) })} /></Field>
                <Field label={tr("Lock mode")}><select className={inputCls} value={s3.lock_mode} onChange={(e) => setS3({ ...s3, lock_mode: e.target.value })}><option value="GOVERNANCE">{tr("Governance (admins can override)")}</option><option value="COMPLIANCE">{tr("Compliance (nobody can delete)")}</option></select></Field>
              </>
            )}
            <Field label={tr("Media")}><select className={inputCls} value={media} onChange={(e) => setMedia(e.target.value)}>{["disk", "nas", "usb-disk", "lto-tape", "cloud"].map((m) => <option key={m}>{m}</option>)}</select></Field>
            <label className="flex h-[42px] items-center gap-2"><input type="checkbox" checked={offsite} onChange={(e) => setOffsite(e.target.checked)} />{" "}{tr("Off-site")}</label>
            <Button disabled={kind === "folder" ? !path : !(s3.endpoint && s3.bucket && s3.access_key && s3.secret_key)}
              onClick={() => act(async () => { await call("storage.add_target", kind === "folder" ? { name, path, media, offsite } : { name, kind, media, offsite, s3 }); setName(""); setPath(""); setS3({ ...s3, access_key: "", secret_key: "" }); })}>{tr("Add replica")}</Button>
          </div>
          {kind === "s3" && <span className="text-xs text-muted">{tr("Keys are saved on this computer only (never in the archive). Object Lock must be switched on when the bucket is created.")}</span>}
        </div>
      )}
      {msg && <div role="status" className="text-ok">{msg}</div>}
      {err && <div role="alert" className="text-bad">{trMsg(err)}</div>}
    </div>
  );
}

// ------------------------------------------------------------------ persistent identifiers (settings)
export function ArkSettings() {
  const [s, setS] = useState<{ naan: string | null; shoulder: string } | null>(null);
  const [naan, setNaan] = useState("");
  const [shoulder, setShoulder] = useState("l1");
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { void call<any>("ark.settings").then((r) => { setS(r); setNaan(r.naan ?? ""); setShoulder(r.shoulder); }); }, []);
  if (!s) return null;
  return (
    <div className="flex flex-col gap-2 text-sm">
      <span className="text-xs text-muted">{tr("ARKs are permanent identifiers (ark:/NAAN/shoulder+accession), minted on first export and written to dc:identifier, MARC 024 and IIIF. Request a free NAAN for Lexi Core / the Ministry at arks.org.")}</span>
      <div className="flex flex-wrap items-end gap-2">
        <Field label={tr("NAAN (5 digits)")}><input className={`${inputCls} w-28`} value={naan} onChange={(e) => setNaan(e.target.value)} /></Field>
        <Field label={tr("Shoulder")}><input className={`${inputCls} w-24`} value={shoulder} onChange={(e) => setShoulder(e.target.value)} /></Field>
        <Button variant="secondary" onClick={async () => { try { setS(await call("ark.settings", { naan, shoulder })); setMsg(tr("Saved")); } catch (e: any) { setMsg(String(e?.message ?? e).split("\n")[0]); } }}>{tr("Save")}</Button>
        {naan && <span className="font-mono text-xs text-muted">{tr("e.g. ark:/")}{naan}/{shoulder}{tr("lds2026000001")}</span>}
      </div>
      {msg && <span className="text-xs">{msg}</span>}
    </div>
  );
}

// ------------------------------------------------------------------ interface language
export function LanguageSwitch({ compact = false }: { compact?: boolean }) {
  const cur = getLang();
  const opts = [["en", "English"], ["km", "ខ្មែរ"]] as const;
  return (
    <div role="radiogroup" aria-label="Language / ភាសា" className={`flex gap-1 ${compact ? "" : "max-w-xs"}`}>
      {opts.map(([code, name]) => (
        <button key={code} role="radio" aria-checked={cur === code} onClick={() => cur !== code && setLang(code)}
          className={compact
            ? `h-8 flex-1 rounded-md text-xs ${cur === code ? "bg-ink-3 font-semibold text-white" : "text-[#A3ABBA] hover:bg-ink-2"}`
            : `h-10 flex-1 rounded-lg border text-sm ${cur === code ? "border-accent bg-accent-soft font-semibold text-accent" : "border-line"}`}>
          {name}
        </button>
      ))}
    </div>
  );
}

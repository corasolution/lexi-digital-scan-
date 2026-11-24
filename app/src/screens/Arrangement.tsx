import { tr } from "../i18n";
import { useCallback, useEffect, useState } from "react";
import type { Route } from "../App";
import { Badge, Button, Field, inputCls } from "../components/ui";
import { StatusBadge } from "../components/Governance";
import { call, pickSavePath, reveal } from "../lib/engine";
import { TYPE_LABEL, type ItemType } from "../lib/types";

interface Node { id: string; level: string; code: string; title: string; reference_code: string; items: number; total_items: number; missing: string[]; children: Node[] }
interface Unit { id: string; parent_id: string | null; level: string; code: string; title: string; fields: Record<string, string>; reference_code: string; path: { id: string; level: string; code: string; title: string }[]; items: { id: string; accession: string; title: string | null; type: ItemType; status: string }[]; missing: string[] }
interface Meta { levels: string[]; children: Record<string, string[]>; fields: Record<string, string>; mandatory: string[]; repository: { country_code: string; repository_code: string; repository_name: string } }

const LEVEL_LABEL: Record<string, string> = { fonds: tr("Fonds"), subfonds: tr("Sub-fonds"), series: tr("Series"), subseries: tr("Sub-series"), file: tr("File") };
const GROUPS: [string, string[]][] = [
  [tr("Identity"), ["dates", "extent"]],
  [tr("Context"), ["creator", "admin_history", "custodial_history", "acquisition"]],
  [tr("Content and structure"), ["scope_content", "appraisal", "accruals", "arrangement"]],
  [tr("Access and use"), ["access_conditions", "reproduction_conditions", "language", "physical_characteristics", "finding_aids"]],
  [tr("Allied materials and notes"), ["originals_location", "copies_location", "related_units", "notes", "archivist_note", "rules", "description_dates"]],
];
const LONG = new Set(["admin_history", "custodial_history", "scope_content", "appraisal", "arrangement", "notes", "archivist_note"]);

export default function Arrangement({ go }: { go: (r: Route) => void }) {
  const [tree, setTree] = useState<{ units: Node[]; unassigned_items: number } | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [unit, setUnit] = useState<Unit | null>(null);
  const [adding, setAdding] = useState<{ parent: string | null; level: string } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    setTree(await call("unit.tree"));
    setMeta(await call("unit.fields"));
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { if (sel) void call<Unit>("unit.get", { id: sel }).then(setUnit); else setUnit(null); }, [sel]);
  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    setErr(null); setMsg(null);
    try { await fn(); await load(); if (sel) setUnit(await call("unit.get", { id: sel })); if (ok) setMsg(ok); } catch (e: any) { setErr(String(e?.message ?? e).split("\n")[0]); }
  };

  const allowed = (lvl: string | null) => meta?.children[String(lvl)] ?? [];

  return (
    <div className="flex min-h-0 flex-1">
      <aside aria-label={tr("Fonds tree")} className="flex w-[340px] shrink-0 flex-col gap-3 overflow-y-auto border-r border-line bg-white px-4 py-6">
        <div className="flex items-center gap-2 px-1">
          <h1 className="m-0 mr-auto text-[22px] font-bold">{tr("Arrangement")}</h1>
          <Button className="!h-9" onClick={() => setAdding({ parent: null, level: "fonds" })}>{tr("+ Fonds")}</Button>
        </div>
        <span className="px-1 text-xs text-muted">{tr("ISAD(G) ·")}{" "}{meta?.repository.country_code}-{meta?.repository.repository_code} · {tree?.unassigned_items ?? 0}{" "}{tr("items not yet arranged")}</span>
        {tree?.units.length === 0 && <p className="rounded-lg border border-dashed border-line p-4 text-sm text-muted">{tr("Start with a fonds — the records of one creator (a ministry, a department, a family).")}</p>}
        <ul className="m-0 list-none p-0" role="tree">{tree?.units.map((n) => <TreeNode key={n.id} n={n} depth={0} sel={sel} onSel={setSel} />)}</ul>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col gap-5 overflow-y-auto px-8 py-7">
        {msg && <div role="status" className="rounded-lg bg-ok-soft px-4 py-2 text-sm text-ok">{msg}</div>}
        {err && <div role="alert" className="rounded-lg bg-bad-soft px-4 py-2 text-sm text-bad">{err}</div>}
        {adding && meta && <NewUnit parentLevel={adding.parent ? unit?.level ?? null : null} levels={allowed(adding.parent ? unit?.level ?? null : null)} initial={adding.level}
          onCancel={() => setAdding(null)} onCreate={(level, code, title) => act(async () => { const u = await call<Unit>("unit.create", { level, code, title, parent_id: adding.parent }); setAdding(null); setSel(u.id); })} />}
        {!unit && !adding && <div className="rounded-xl border border-dashed border-[#C9CED8] bg-white p-10 text-center text-sm text-muted">{tr("Select a unit on the left, or create a fonds.")}</div>}
        {unit && meta && !adding && (
          <>
            <header className="flex flex-wrap items-start gap-3">
              <div className="mr-auto flex min-w-0 flex-col gap-1">
                <span className="text-xs text-muted">{unit.path.slice(0, -1).map((p) => `${LEVEL_LABEL[p.level]} ${p.code}`).join(" › ") || tr("Top level")}</span>
                <span className="text-[22px] font-bold">{LEVEL_LABEL[unit.level]} {unit.code} · {unit.title}</span>
                <span className="font-mono text-sm text-accent">{unit.reference_code}</span>
              </div>
              {allowed(unit.level).length > 0 && <Button variant="secondary" onClick={() => setAdding({ parent: unit.id, level: allowed(unit.level)[0] })}>{tr("+ Sub-unit")}</Button>}
              <Button variant="secondary" onClick={() => act(async () => {
                const ids = unit.items.map((i) => i.id);
                const r = await call<any>("labels.pdf", { unit_ids: [unit.id], item_ids: ids, dest: (await pickSavePath(`labels-${unit.code}.pdf`, "pdf")) ?? undefined });
                void reveal(r.path); setMsg(tr("{v0} labels on {v1} A4 sheet(s) → {v2}", { v0: r.labels, v1: r.pages, v2: r.path }));
              })}>{tr("Print labels")}</Button>
              {!unit.parent_id && <Button onClick={() => act(async () => {
                const r = await call<any>("ead.export", { id: unit.id, dest: (await pickSavePath(`ead-${unit.code}.xml`, "xml")) ?? undefined });
                void reveal(r.path); setMsg(tr("EAD3 finding aid saved → {v0}", { v0: r.path }));
              })}>{tr("Export EAD3")}</Button>}
            </header>
            <UnitForm key={unit.id} unit={unit} meta={meta} onSave={(title, code, fields) => act(() => call("unit.update", { id: unit.id, title, code, fields }), "Saved")} />
            <section className="flex flex-col gap-2 rounded-xl border border-line bg-white p-5">
              <h2 className="m-0 text-base font-semibold">{tr("Items in this")}{" "}{LEVEL_LABEL[unit.level].toLowerCase()} · {unit.items.length}</h2>
              <span className="text-xs text-muted">{tr("Place items here from the Library (select → “Place in…”). Items inherit creator, custodial history and access conditions from their units in MARC (561/541/773) and EAD.")}</span>
              {unit.items.map((i) => (
                <button key={i.id} onClick={() => go({ name: "item", itemId: i.id })} className="flex items-center gap-3 rounded-lg border border-line px-3 py-2 text-left text-sm hover:bg-[#F7F8FA]">
                  <span className="font-mono text-xs text-muted">{i.accession}</span><span className="mr-auto font-medium">{i.title || tr("Untitled")}</span>
                  <span className="text-xs text-muted">{TYPE_LABEL[i.type]}</span><StatusBadge status={i.status} />
                </button>
              ))}
              {unit.items.length === 0 && (
                <Button variant="ghost" className="self-start !h-9 text-bad" onClick={() => act(async () => { await call("unit.delete", { id: unit.id }); setSel(unit.parent_id); }, "Unit deleted")}>{tr("Delete this unit")}</Button>
              )}
            </section>
          </>
        )}
      </section>
    </div>
  );
}

function TreeNode({ n, depth, sel, onSel }: { n: Node; depth: number; sel: string | null; onSel: (id: string) => void }) {
  const [open, setOpen] = useState(depth < 2);
  return (
    <li role="treeitem" aria-expanded={n.children.length ? open : undefined} aria-selected={sel === n.id}>
      <div className={`flex items-center gap-1 rounded-lg pr-2 ${sel === n.id ? "bg-accent-soft" : "hover:bg-[#F1F3F6]"}`} style={{ paddingLeft: depth * 16 }}>
        <button aria-label={open ? tr("Collapse") : tr("Expand")} className={`h-8 w-6 text-muted ${n.children.length ? "" : "invisible"}`} onClick={() => setOpen((o) => !o)}>{open ? "▾" : "▸"}</button>
        <button className="flex min-h-10 min-w-0 flex-1 items-center gap-2 text-left text-sm" onClick={() => onSel(n.id)}>
          <span className="w-[54px] shrink-0 text-[10px] font-semibold uppercase text-muted">{LEVEL_LABEL[n.level]}</span>
          <span className="truncate"><b className="font-mono font-semibold">{n.code}</b> {n.title}</span>
          <span className="ml-auto shrink-0 text-xs text-muted">{n.total_items || ""}</span>
          {n.missing.length > 0 && <span title={tr("Missing: {v0}", { v0: n.missing.join(", ") })} className="h-2 w-2 shrink-0 rounded-full bg-[#E0A13D]" />}
        </button>
      </div>
      {open && n.children.length > 0 && <ul className="m-0 list-none p-0">{n.children.map((c) => <TreeNode key={c.id} n={c} depth={depth + 1} sel={sel} onSel={onSel} />)}</ul>}
    </li>
  );
}

function NewUnit({ levels, initial, onCancel, onCreate }: { parentLevel: string | null; levels: string[]; initial: string; onCancel: () => void; onCreate: (level: string, code: string, title: string) => void }) {
  const [level, setLevel] = useState(levels.includes(initial) ? initial : levels[0]);
  const [code, setCode] = useState("");
  const [title, setTitle] = useState("");
  return (
    <form onSubmit={(e) => { e.preventDefault(); onCreate(level, code, title); }} className="flex flex-wrap items-end gap-3 rounded-xl border border-line bg-white p-5">
      <Field label={tr("Level")}><select className={inputCls} value={level} onChange={(e) => setLevel(e.target.value)}>{levels.map((l) => <option key={l} value={l}>{LEVEL_LABEL[l]}</option>)}</select></Field>
      <Field label={tr("Code (e.g. F01, S02, 003)")}><input className={`${inputCls} w-36`} value={code} onChange={(e) => setCode(e.target.value)} autoFocus /></Field>
      <Field label={tr("Title")}><input className={`${inputCls} w-80`} value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      <Button type="submit" disabled={!code || !title}>{tr("Create")}</Button>
      <Button type="button" variant="ghost" onClick={onCancel}>{tr("Cancel")}</Button>
    </form>
  );
}

function UnitForm({ unit, meta, onSave }: { unit: Unit; meta: Meta; onSave: (title: string, code: string, fields: Record<string, string>) => void }) {
  const [title, setTitle] = useState(unit.title);
  const [code, setCode] = useState(unit.code);
  const [f, setF] = useState<Record<string, string>>(unit.fields);
  return (
    <form onSubmit={(e) => { e.preventDefault(); onSave(title, code, f); }} className="flex flex-col gap-5 rounded-xl border border-line bg-white p-5">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="m-0 mr-auto text-base font-semibold">{tr("ISAD(G) description")}</h2>
        {unit.missing.length ? <Badge tone="bad">{tr("Missing for exchange:")}{" "}{unit.missing.join(", ")}</Badge> : <Badge tone="ok">{tr("Six mandatory elements complete")}</Badge>}
      </div>
      <div className="grid grid-cols-[140px_1fr] gap-3">
        <Field label={tr("3.1.1 Code")}><input className={inputCls} value={code} onChange={(e) => setCode(e.target.value)} /></Field>
        <Field label={tr("3.1.2 Title")}><input className={inputCls} value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      </div>
      {GROUPS.map(([g, keys]) => (
        <fieldset key={g} className="m-0 flex flex-col gap-3 border-0 border-t border-line p-0 pt-4">
          <legend className="pr-2 text-[13px] font-semibold text-ink">{g}</legend>
          <div className="grid grid-cols-2 gap-3">
            {keys.map((k) => (
              <div key={k} className={LONG.has(k) ? "col-span-2" : ""}>
                <Field label={`${tr(meta.fields[k])}${meta.mandatory.includes(k) ? " *" : ""}`}>
                  {LONG.has(k) ? <textarea className={`${inputCls} h-20 py-2`} value={f[k] ?? ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} />
                    : <input className={inputCls} value={f[k] ?? ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} />}
                </Field>
              </div>
            ))}
          </div>
        </fieldset>
      ))}
      <Button type="submit" className="self-start">{tr("Save description")}</Button>
    </form>
  );
}

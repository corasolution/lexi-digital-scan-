import { tr, versionLabel } from "../i18n";
import "@google/model-viewer";
import { useEffect, useRef, useState } from "react";
import { Badge, Button, Field, Icon, inputCls } from "../components/ui";
import { call, fileUrl } from "../lib/engine";
import type { FileRec, Item, Version } from "../lib/types";

// <model-viewer> is a web component; tell TSX about it.
declare module "react" {
  namespace JSX {
    interface IntrinsicElements {
      "model-viewer": React.DetailedHTMLProps<React.HTMLAttributes<HTMLElement>, HTMLElement> & Record<string, any>;
    }
  }
}

const accessModel = (v: Version): FileRec | undefined => v.derivatives.find((d) => d.role === "model" && d.extra?.access);
const mm = (m: number) => (m >= 1 ? `${(m * 100).toFixed(1)} cm` : `${(m * 1000).toFixed(0)} mm`);

interface Backends { apple: boolean; colmap: boolean; preview: boolean; auto: string }
interface Coverage { verdict: "good" | "ok" | "reshoot"; reasons: string[]; registered: number; total: number; largest_gaps_deg?: number[]; unregistered?: number[] }

export default function ObjectViewer({ item, onChanged }: { item: Item; onChanged: () => Promise<any> }) {
  const withModel = item.versions.filter((v) => accessModel(v));
  const [vn, setVn] = useState<number>(withModel.at(-1)?.number ?? 1);
  useEffect(() => setVn(withModel.at(-1)?.number ?? 1), [item.versions.length]);
  const v = item.versions.find((x) => x.number === vn) ?? item.versions[0];
  const model = accessModel(v);
  const st = v.params?.model;
  const photos = item.versions[0].pages;
  const sheet = v.derivatives.find((d) => d.role === "preview" && d.extra?.view === "sheet");
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const run = async (label: string, fn: () => Promise<any>) => {
    setBusy(label);
    setErr(null);
    try {
      await fn();
      await onChanged();
    } catch (e: any) {
      setErr(String(e?.message ?? e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-3.5">
      <div className="flex flex-wrap items-center gap-2.5 text-sm">
        {withModel.length > 0 && (
          <label className="flex items-center gap-2 text-muted">
            {tr("Version")}
            <select value={vn} onChange={(e) => setVn(+e.target.value)} className="h-9 rounded-lg border border-[#D5D9E0] bg-white px-2 text-ink">
              {withModel.map((x) => (
                <option key={x.number} value={x.number}>v{x.number} · {x.kind === "original" ? tr("Original scan") : versionLabel(x.label)}</option>
              ))}
            </select>
          </label>
        )}
        {v.kind === "original" ? <Badge tone="orig">{Icon.lock()}{" "}{tr("Original · locked")}</Badge> : <Badge tone="accent">{versionLabel(v.label)}</Badge>}
        {v.params?.reconstruction?.backend === "preview" && <Badge tone="bad">{tr("Coarse preview — not archival")}</Badge>}
        {busy && <span className="ml-auto text-muted">{busy}</span>}
      </div>
      {err && <div role="alert" className="rounded-lg border border-[#F3CFCF] bg-[#FFF7F7] px-3 py-2 text-sm text-[#7E1F1F]">{err}</div>}

      {model ? (
        <div className="grid grid-cols-[1fr_260px] gap-4">
          <Viewer src={fileUrl(model.path)!} alt={tr("3D model of {v0}", { v0: item.title ?? item.accession })} />
          <dl className="m-0 flex flex-col gap-2.5 rounded-xl border border-line bg-white p-4 text-[13px]">
            <Stat k="Size (W × H × D)" val={st?.extents ? st.extents.map(mm).join(" × ") : "—"} />
            <Stat k="Faces" val={st?.faces?.toLocaleString() ?? "—"} />
            <Stat k="Vertices" val={st?.vertices?.toLocaleString() ?? "—"} />
            <Stat k="Surface" val={st?.textured ? "Textured" : st?.vertex_colors ? "Vertex colours" : "No colour"} />
            <Stat k="Watertight" val={st?.watertight ? "Yes (3D-printable)" : "No"} />
            <Stat k="File" val={`${(model.bytes / 1e6).toFixed(1)} MB GLB`} />
            {v.params?.report?.floater_faces_removed > 0 && <Stat k="Fragments removed" val={`${v.params.report.floater_faces_removed} faces`} />}
            <p className="m-0 mt-1 text-xs leading-relaxed text-muted">{tr("Drag to orbit, scroll to zoom. Sizes assume metres — set the real size below if the scan app used other units.")}</p>
          </dl>
        </div>
      ) : (
        <div className="flex h-[260px] items-center justify-center rounded-xl border border-dashed border-[#C9CED8] bg-white text-sm text-muted">
          {photos.length ? tr("{v0} photos — build the 3D model below.", { v0: photos.length }) : tr("No model yet. Import a scan, or photograph the object in the Scan station.")}
        </div>
      )}
      {sheet && <img src={fileUrl(sheet.path)} alt={tr("Front, right, top and angled views")} className="w-full rounded-xl border border-line bg-white" />}

      {photos.length > 0 && <Photogrammetry item={item} busy={!!busy} run={run} />}
      {model && <CleanPanel item={item} version={v} busy={!!busy} run={run} />}
    </div>
  );
}

type P3 = { x: number; y: number; z: number };

/** <model-viewer> + a point-to-point measuring tape (model units: GLB metres). */
function Viewer({ src, alt }: { src: string; alt: string }) {
  const mv = useRef<any>(null);
  const [measuring, setMeasuring] = useState(false);
  const [pts, setPts] = useState<P3[]>([]);
  const dist = pts.length === 2 ? Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y, pts[0].z - pts[1].z) : null;

  const onClick = (e: React.MouseEvent) => {
    if (!measuring || !mv.current) return;
    const hit = mv.current.positionAndNormalFromPoint(e.clientX, e.clientY);
    if (!hit) return;
    const p = { x: hit.position.x, y: hit.position.y, z: hit.position.z };
    setPts((cur) => (cur.length >= 2 ? [p] : [...cur, p]));
  };
  const fmt = (m: number) => (m >= 1 ? `${m.toFixed(2)} m` : m >= 0.1 ? `${(m * 100).toFixed(1)} cm` : `${(m * 1000).toFixed(1)} mm`);

  return (
    <div className="relative h-[520px] overflow-hidden rounded-xl bg-[#E7EAF0]">
      <model-viewer
        ref={mv}
        src={src}
        alt={alt}
        camera-controls=""
        auto-rotate={measuring ? undefined : ""}
        shadow-intensity="1"
        exposure="1"
        environment-image="neutral"
        interaction-prompt="none"
        onClick={onClick}
        style={{ width: "100%", height: "100%", background: "#E7EAF0", cursor: measuring ? "crosshair" : "grab" }}
      >
        {pts.map((p, i) => (
          <button key={i} slot={`hotspot-m${i}`} data-position={`${p.x}m ${p.y}m ${p.z}m`} data-normal="0m 1m 0m"
            aria-label={tr("Measure point {v0}", { v0: i + 1 })} className="h-3.5 w-3.5 rounded-full border-2 border-white bg-[#E8590C] shadow" />
        ))}
      </model-viewer>
      <div className="absolute top-3 left-3 flex items-center gap-2">
        <Button variant={measuring ? "dark" : "secondary"} className="!h-9" aria-pressed={measuring}
          onClick={() => { setMeasuring((m) => !m); setPts([]); }}>
          {measuring ? tr("Done measuring") : tr("Measure")}
        </Button>
        {measuring && (
          <span className="rounded-md bg-white/90 px-2.5 py-1.5 text-[13px] shadow">
            {dist !== null ? <>{tr("Distance")}{" "}<b>{fmt(dist)}</b></> : pts.length === 1 ? tr("Click the second point") : tr("Click two points on the model")}
          </span>
        )}
      </div>
    </div>
  );
}

function Stat({ k, val }: { k: string; val: string }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-muted">{k}</dt>
      <dd className="m-0 font-medium">{val}</dd>
    </div>
  );
}

function Photogrammetry({ item, busy, run }: { item: Item; busy: boolean; run: (l: string, f: () => Promise<any>) => void }) {
  const photos = item.versions[0].pages;
  const [be, setBe] = useState<Backends | null>(null);
  const [backend, setBackend] = useState("auto");
  const [quality, setQuality] = useState("medium");
  const cov: Coverage | undefined = item.versions[0].params?.coverage;
  useEffect(() => {
    call<Backends>("object.backends").then(setBe);
  }, []);
  const label = { apple: tr("Apple Object Capture (Mac)"), colmap: tr("COLMAP + NVIDIA GPU"), preview: tr("Quick preview (any PC, coarse)") } as Record<string, string>;
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-line bg-white p-4">
      <div className="flex flex-wrap items-center gap-2.5">
        <span className="mr-auto text-[15px] font-semibold">{tr("Build 3D model from")}{" "}{photos.length}{" "}{tr("photos")}</span>
        <Button variant="secondary" className="!h-10" disabled={busy} onClick={() => run(tr("Checking photo coverage… (a few minutes)"), () => call("object.coverage", { id: item.id }))}>
          {tr("Check coverage")}
        </Button>
      </div>
      {cov && (
        <div className={`rounded-lg px-3 py-2.5 text-[13px] ${cov.verdict === "good" ? "bg-ok-soft text-ok" : cov.verdict === "ok" ? "bg-[#FFF4E5] text-orig" : "bg-bad-soft text-bad"}`}>
          <b>{cov.verdict === "good" ? tr("Good coverage") : cov.verdict === "ok" ? tr("Usable, could be better") : tr("Reshoot recommended")}</b> · {cov.registered}/{cov.total}{" "}{tr("photos fit")}
          {cov.largest_gaps_deg?.length ? tr(" · largest gap {v0}°", { v0: cov.largest_gaps_deg[0] }) : ""}
          {cov.reasons.map((r) => <div key={r}>• {r}</div>)}
          {cov.unregistered?.length ? <div>{tr("Photos that didn't fit:")}{" "}{cov.unregistered.join(", ")}</div> : null}
        </div>
      )}
      <div className="flex flex-wrap items-end gap-2.5">
        <Field label={tr("Method")}>
          <select className={inputCls} value={backend} onChange={(e) => setBackend(e.target.value)}>
            <option value="auto">{tr("Best available")}{be ? ` — ${label[be.auto]}` : ""}</option>
            {(["apple", "colmap", "preview"] as const).map((b) => (
              <option key={b} value={b} disabled={be ? !be[b] : false}>{label[b]}{be && !be[b] ? tr(" — not on this computer") : ""}</option>
            ))}
          </select>
        </Field>
        <Field label={tr("Detail")}>
          <select className={inputCls} value={quality} onChange={(e) => setQuality(e.target.value)}>
            <option value="low">{tr("Low (fast)")}</option>
            <option value="medium">{tr("Medium")}</option>
            <option value="high">{tr("High (slow)")}</option>
          </select>
        </Field>
        <Button variant="dark" disabled={busy} onClick={() => run(tr("Building 3D model… this can take a while"), () => call("object.reconstruct", { id: item.id, backend, quality }))}>
          {tr("Build 3D model")}
        </Button>
      </div>
      <p className="m-0 text-xs leading-relaxed text-muted">
        {tr("The photos stay as the original (v1); each build is a new version. Archival quality needs a Mac with Apple Silicon or a PC with an NVIDIA GPU; the quick preview runs anywhere and is good for cataloguing.")}
      </p>
    </div>
  );
}

function CleanPanel({ item, version, busy, run }: { item: Item; version: Version; busy: boolean; run: (l: string, f: () => Promise<any>) => void }) {
  const [floaters, setFloaters] = useState(true);
  const [holes, setHoles] = useState(false);
  const [target, setTarget] = useState(0);
  const [rotate, setRotate] = useState<[string, number][]>([]);
  const [size, setSize] = useState("");
  const rot = (axis: string) => setRotate((r) => [...r, [axis, 90]]);
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-line bg-white p-4">
      <div className="flex flex-wrap items-center gap-2.5">
        <span className="mr-auto text-[15px] font-semibold">{tr("Clean up v")}{version.number}{" "}{tr("→ new version")}</span>
        <Button
          variant="dark"
          className="!h-10"
          disabled={busy}
          onClick={() =>
            run(tr("Cleaning 3D model…"), () =>
              call("object.clean", {
                id: item.id,
                from_version: version.number,
                options: { remove_floaters: floaters, close_holes: holes, target_faces: target || 0, rotate, real_size_mm: size ? +size : undefined },
              }),
            )
          }
        >
          {tr("Create v")}{item.versions.length + 1}
        </Button>
      </div>
      <div className="flex flex-wrap gap-2 text-[13px]">
        <button aria-pressed={floaters} onClick={() => setFloaters(!floaters)} className={`rounded-lg border px-3 py-2 ${floaters ? "border-accent bg-accent-soft text-accent" : "border-[#D5D9E0]"}`}>{tr("Remove floating fragments")}</button>
        <button aria-pressed={holes} onClick={() => setHoles(!holes)} className={`rounded-lg border px-3 py-2 ${holes ? "border-accent bg-accent-soft text-accent" : "border-[#D5D9E0]"}`}>{tr("Fill small holes")}</button>
        <label className="flex items-center gap-2 rounded-lg border border-[#D5D9E0] px-3">
          {tr("Simplify to")}
          <select value={target} onChange={(e) => setTarget(+e.target.value)} className="h-9 bg-transparent">
            <option value={0}>{tr("keep all faces")}</option>
            <option value={500000}>{tr("500k (detail)")}</option>
            <option value={200000}>{tr("200k (web)")}</option>
            <option value={50000}>{tr("50k (mobile)")}</option>
          </select>
        </label>
      </div>
      <div className="flex flex-wrap items-end gap-2.5 text-[13px]">
        <div className="flex items-center gap-2">
          <span className="text-muted">{tr("Turn upright")}</span>
          {["x", "y", "z"].map((a) => <Button key={a} variant="secondary" className="!h-9 !px-3" onClick={() => rot(a)}>{a.toUpperCase()} +90°</Button>)}
          {rotate.length > 0 && <button className="text-xs text-muted underline" onClick={() => setRotate([])}>{tr("reset (")}{rotate.map(([a]) => a).join(" ")})</button>}
        </div>
        <Field label={tr("Real height/length of the largest side (mm)")}>
          <input className={`${inputCls} w-40`} inputMode="numeric" value={size} onChange={(e) => setSize(e.target.value.replace(/[^\d.]/g, ""))} placeholder={tr("e.g. 240")} />
        </Field>
      </div>
      <p className="m-0 text-xs text-muted">{tr("Simplifying keeps the texture. The original scan file is never changed.")}</p>
    </div>
  );
}

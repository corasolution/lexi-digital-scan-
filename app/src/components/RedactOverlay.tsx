import { tr } from "../i18n";
import { useRef, useState } from "react";

export type Box = [number, number, number, number]; // x, y, w, h in 0..1

/** Drag to draw boxes over an image; click a box to remove it. "redact" = solid black boxes (burned in);
 *  "outline" = see-through boxes marking areas to fill (finger removal). */
export default function RedactOverlay({ boxes, onChange, variant = "redact" }: { boxes: Box[]; onChange: (b: Box[]) => void; variant?: "redact" | "outline" }) {
  const outline = variant === "outline";
  const ref = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const pos = (e: React.PointerEvent) => {
    const r = ref.current!.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))];
  };
  const norm = (d: NonNullable<typeof draft>): Box => [Math.min(d.x0, d.x1), Math.min(d.y0, d.y1), Math.abs(d.x1 - d.x0), Math.abs(d.y1 - d.y0)];
  return (
    <div
      ref={ref}
      className="absolute inset-0 cursor-crosshair touch-none"
      aria-label={outline ? tr("Draw boxes over fingers") : tr("Draw redaction boxes")}
      onPointerDown={(e) => { if ((e.target as HTMLElement).dataset.box) return; const [x, y] = pos(e); (e.target as HTMLElement).setPointerCapture(e.pointerId); setDraft({ x0: x, y0: y, x1: x, y1: y }); }}
      onPointerMove={(e) => { if (!draft) return; const [x, y] = pos(e); setDraft({ ...draft, x1: x, y1: y }); }}
      onPointerUp={() => { if (draft) { const b = norm(draft); if (b[2] > 0.005 && b[3] > 0.005) onChange([...boxes, b]); setDraft(null); } }}
    >
      {boxes.map((b, i) => (
        <button key={i} data-box="1" aria-label={outline ? tr("Remove box {v0}", { v0: i + 1 }) : tr("Remove redaction box {v0}", { v0: i + 1 })} title={tr("Click to remove")}
          className={outline ? "absolute bg-[#1E4FB8]/15 outline outline-2 outline-[#1E4FB8]" : "absolute bg-black/85 outline outline-2 outline-[#E0533D]"}
          style={{ left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${b[2] * 100}%`, height: `${b[3] * 100}%` }}
          onClick={() => onChange(boxes.filter((_, k) => k !== i))} />
      ))}
      {draft && (() => { const b = norm(draft); return <div className={outline ? "absolute border-2 border-dashed border-[#1E4FB8] bg-[#1E4FB8]/10" : "absolute border-2 border-dashed border-[#E0533D] bg-black/50"} style={{ left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${b[2] * 100}%`, height: `${b[3] * 100}%` }} />; })()}
    </div>
  );
}

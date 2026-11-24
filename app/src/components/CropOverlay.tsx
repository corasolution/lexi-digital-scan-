import { tr } from "../i18n";
import { useRef } from "react";

export type Corners = [number, number][]; // tl, tr, br, bl — normalised 0..1 of the displayed image

const NAMES = ["top-left", "top-right", "bottom-right", "bottom-left"];
const clamp = (v: number) => Math.min(1, Math.max(0, v));

/**
 * Four draggable corner handles over an image. The parent must wrap the <img> in a
 * `relative inline-block` box that shrink-wraps it, so 0..1 maps exactly onto the picture.
 * Handles are real buttons: drag with mouse/touch/pen, or focus + arrow keys
 * (Shift = 5× step) for precise work.
 */
export default function CropOverlay({ corners, onChange }: { corners: Corners; onChange: (c: Corners) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const dragging = useRef<number | null>(null);

  const move = (i: number, x: number, y: number) => {
    const next = corners.map((c) => [...c]) as Corners;
    next[i] = [clamp(x), clamp(y)];
    onChange(next);
  };

  const onPointerMove = (e: React.PointerEvent) => {
    if (dragging.current === null || !box.current) return;
    const r = box.current.getBoundingClientRect();
    move(dragging.current, (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
  };

  const onKey = (i: number) => (e: React.KeyboardEvent) => {
    const step = e.shiftKey ? 0.025 : 0.005;
    const d: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    const v = d[e.key];
    if (!v) return;
    e.preventDefault();
    move(i, corners[i][0] + v[0], corners[i][1] + v[1]);
  };

  const pts = corners.map(([x, y]) => `${x},${y}`).join(" ");
  return (
    <div
      ref={box}
      className="absolute inset-0 touch-none select-none"
      onPointerMove={onPointerMove}
      onPointerUp={() => (dragging.current = null)}
      onPointerLeave={() => (dragging.current = null)}
    >
      <svg className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
        {/* dim everything outside the crop */}
        <path d={`M0,0 H1 V1 H0 Z M${corners.map(([x, y]) => `${x},${y}`).join(" L")} Z`} fill="rgba(15,18,24,0.6)" fillRule="evenodd" />
        <polygon points={pts} fill="none" stroke="#4C9BFF" strokeWidth={2} vectorEffect="non-scaling-stroke" />
      </svg>
      {corners.map(([x, y], i) => (
        <button
          key={i}
          type="button"
          aria-label={tr("Crop corner {v0} — drag, or use arrow keys", { v0: NAMES[i] })}
          onPointerDown={(e) => {
            dragging.current = i;
            (e.target as HTMLElement).setPointerCapture(e.pointerId);
          }}
          onPointerMove={onPointerMove}
          onPointerUp={() => (dragging.current = null)}
          onKeyDown={onKey(i)}
          className="absolute h-11 w-11 -translate-x-1/2 -translate-y-1/2 cursor-grab rounded-full active:cursor-grabbing"
          style={{ left: `${x * 100}%`, top: `${y * 100}%` }}
        >
          <span className="pointer-events-none absolute top-1/2 left-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-[3px] border-white bg-[#4C9BFF] shadow-[0_0_0_1px_rgba(0,0,0,.35)]" />
        </button>
      ))}
    </div>
  );
}

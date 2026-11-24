import { tr } from "../i18n";
import { trMsg } from "../i18n/messages";
import { LeaseBanner, useLease } from "../components/Lease";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Route } from "../App";
import { SessionPanel } from "../components/Governance";
import { Button, Icon } from "../components/ui";
import { call, thumbUrl, hubMode, onEngineEvent, type Settings } from "../lib/engine";
import { TYPE_LABEL, type FileRec, type Item, type PhoneSession, type Profile } from "../lib/types";

type Source = "usb" | "phone" | "tether";
type Corners = [number, number][] | null;

const PROFILES: { id: Profile; label: string; hint: string }[] = [
  { id: "book", label: tr("Book"), hint: tr("Crop · deskew · OCR") },
  { id: "photo", label: tr("Photo"), hint: tr("Restore colour · dust") },
  { id: "map", label: tr("Map"), hint: tr("Flatten · keep colour") },
  { id: "document", label: tr("Document"), hint: tr("Shadow removal · OCR") },
];

export default function Scan({ go, itemId, settings }: { go: (r: Route) => void; itemId?: string; settings: Settings | null }) {
  const [item, setItem] = useState<Item | null>(null);
  const [source, setSource] = useState<Source>("usb");
  const { lease, takeOver } = useLease(itemId);
  // hub stations: phone / tethered shots that could not reach the hub yet (kept on this PC, sent later)
  const [hubPending, setHubPending] = useState<{ pending: number; message?: string } | null>(null);
  useEffect(() => {
    if (!hubMode) return;
    return onEngineEvent((ev) => {
      if (ev.event === "hub.capture_pending") {
        setHubPending(ev.data.pending ? ev.data : null);
        if (itemId?.startsWith("prov-")) onCapturedRef.current?.();   // a provisional item's pages are the spool
      }
      if (ev.event === "hub.capture_sent" && ev.data.item_id === itemId) onCapturedRef.current?.();
      if (ev.event === "hub.provisional_synced" && ev.data.provisional_id === itemId) go({ name: "scan", itemId: ev.data.item_id });
    });
  }, [itemId]);
  const onCapturedRef = useRef<(() => void) | null>(null);
  const [profile, setProfile] = useState<Profile>("book");
  const [autoEnhance, setAutoEnhance] = useState(true);
  const [autoOcr, setAutoOcr] = useState(true);
  const [autoCapture, setAutoCapture] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const grabRef = useRef<() => string | null>(() => null);

  const reload = useCallback(async () => {
    if (!itemId) return;
    try {
      setItem(await call<Item>("item.get", { id: itemId }));
    } catch (e: any) {
      if (!hubMode) throw e;   // hub unreachable: keep what is shown; the shots wait in the spool
    }
  }, [itemId]);
  onCapturedRef.current = reload;

  useEffect(() => {
    void reload();
  }, [reload]);
  useEffect(() => {
    if (item && item.type !== "object") setProfile(item.type === "pdf" ? "document" : (item.type as Profile));
  }, [item?.type]);
  const isObject = item?.type === "object";

  const pages: FileRec[] = item?.versions[0]?.pages ?? [];

  const provisional = !!itemId?.startsWith("prov-");
  const finish = async () => {
    if (!item) return go({ name: "library" });
    // capture-only mode: enhancement and OCR run once the pages are on the hub
    if (provisional) return go({ name: "library" });
    setErr(null);
    try {
      if (pages.length && autoEnhance && item.type !== "object") {
        setBusy(tr("Enhancing pages…"));
        await call("enhance.run", { id: item.id, profile });
        if (autoOcr && profile !== "photo" && profile !== "map") {
          setBusy(tr("Running OCR (Khmer + English)…"));
          await call("ocr.run", { id: item.id, langs: settings?.ocrLangs || "khm+eng" });
        }
      }
      go({ name: "item", itemId: item.id });
    } catch (e: any) {
      setErr(String(e?.message ?? e));
      setBusy(null);
    }
  };

  if (!itemId) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4 bg-[#0F1218] text-[#E7EAF0]">
        <p className="m-0">{tr("Create an item first, then scan its pages into it.")}</p>
        <Button onClick={() => go({ name: "library" })}>{tr("Go to library → New scan")}</Button>
      </div>
    );
  }

  return (
    <div className="flex min-h-full flex-col bg-[#0F1218] text-[#E7EAF0]">
      <header className="flex flex-wrap items-center gap-3.5 border-b border-[#232937] px-6 py-3.5">
        <button aria-label={tr("Back to library")} onClick={() => go({ name: "library" })} className="flex h-11 w-11 items-center justify-center rounded-[10px] bg-[#1B202B]">
          {Icon.back()}
        </button>
        <div className="mr-auto flex flex-col gap-0.5">
          <span className="text-xs text-[#8F98A8]">{item ? `${provisional ? tr("Provisional · no accession number yet") : item.accession} · ${TYPE_LABEL[item.type]}` : "…"}</span>
          <span className="text-[17px] font-semibold">{item?.title || tr("Untitled item")}</span>
        </div>
        <div role="radiogroup" aria-label={tr("Camera source")} className="flex gap-1 rounded-[10px] bg-[#1B202B] p-1">
          {(["usb", "tether", "phone"] as Source[]).map((s) => (
            <button
              key={s}
              role="radio"
              aria-checked={source === s}
              onClick={() => setSource(s)}
              className={`h-[38px] rounded-lg px-3.5 text-[13px] ${source === s ? "bg-accent font-semibold text-white" : "text-[#C9CFDA]"}`}
            >
              {s === "usb" ? tr("USB camera") : s === "tether" ? tr("Tethered camera (RAW)") : tr("Phone over Wi-Fi")}
            </button>
          ))}
        </div>
        <Button variant="secondary" className="!border-0 !bg-[#E7EAF0]" onClick={finish} disabled={!!busy}>
          {busy ?? tr("Finish · {v0} {v1}", { v0: pages.length, v1: tr(isObject ? (pages.length === 1 ? "photo" : "photos") : pages.length === 1 ? "page" : "pages") })}
        </Button>
      </header>
      {err && <div role="alert" className="bg-[#3A1D1D] px-6 py-2 text-sm text-[#FFB4B4]">{err}</div>}

      <div className="flex min-h-0 flex-1">
        <aside aria-label={tr("Captured pages")} className="flex w-[170px] shrink-0 flex-col gap-3 overflow-y-auto border-r border-[#232937] p-4">
          <span className="text-xs text-[#8F98A8]">{isObject ? tr("Photos") : tr("Pages")} · {pages.length}</span>
          {pages.map((p) => (
            <figure key={p.id} className="m-0 flex flex-col gap-1.5">
              <img src={thumbUrl(p.display_path ?? p.path, 360)} alt={tr("Page {v0}", { v0: p.seq })} className="h-[150px] w-full rounded-lg border-2 border-[#3A4150] object-cover" loading="lazy" />
              <figcaption className="text-xs text-[#C9CFDA]">{isObject ? tr("Photo") : tr("Page")} {p.seq}</figcaption>
            </figure>
          ))}
          <div className="flex h-[150px] items-center justify-center rounded-lg border-2 border-dashed border-[#3A4150] text-xs text-[#8F98A8]">{isObject ? tr("Next photo") : tr("Next page")}</div>
        </aside>

        <section aria-label={tr("Camera")} className="flex min-w-0 flex-1 flex-col items-center gap-4 p-6">
          {lease?.hub && (lease.taken_over_from || !lease.mine) && <div className="w-full max-w-[820px]"><LeaseBanner lease={lease} onTakeOver={takeOver} /></div>}
          {provisional && (
            <div role="status" className="w-full max-w-[820px] rounded-lg bg-[#3A2E12] px-4 py-2.5 text-[13px] text-[#F5D58A]">
              {tr("Capture-only mode: these pages wait on this PC. When the Lexi Hub is back, the item is created there with its accession number and the pages follow, in order. Enhancement and OCR run then.")}
            </div>
          )}
          {hubPending && !provisional && (
            <div role="status" className="w-full max-w-[820px] rounded-lg bg-[#3A2E12] px-4 py-2.5 text-[13px] text-[#F5D58A]">
              {tr("{v0} shot(s) waiting to be sent to the Lexi Hub. They are kept on this PC and sent as soon as the hub is reachable again.", { v0: hubPending.pending })}
              {hubPending.message ? <span className="ml-1 text-[#C9B58A]">({trMsg(hubPending.message)})</span> : null}
            </div>
          )}
          {source === "usb" ? (
            <UsbCamera grabRef={grabRef} itemId={itemId} autoCapture={autoCapture && !isObject} objectMode={isObject} onCaptured={reload} />
          ) : source === "tether" ? (
            <TetherCamera itemId={itemId} lastPage={pages[pages.length - 1]} onCaptured={reload} />
          ) : (
            <PhoneCamera itemId={itemId} profile={profile} port={settings?.phonePort} onCaptured={reload} />
          )}
        </section>

        <aside aria-label={tr("Capture settings")} className="flex w-[330px] shrink-0 flex-col gap-5 overflow-y-auto border-l border-[#232937] p-5">
          {provisional ? (
            <div className="rounded-xl bg-[#1C212C] p-3 text-xs text-[#F4C76A]">{tr("Capture sessions and colour targets are kept on the hub, so pages taken in capture-only mode are access-grade. Shoot preservation masters with the hub online.")}</div>
          ) : source !== "phone" ? <SessionPanel grab={() => grabRef.current()} tethered={source === "tether"} key={source} /> : (
            <div className="rounded-xl bg-[#1C212C] p-3 text-xs text-[#F4C76A]">{tr("Phone captures are access-grade (the phone's camera app compresses and auto-adjusts). Use a USB/tethered camera with a capture session for preservation masters.")}</div>
          )}
          {isObject ? <ObjectGuide count={pages.length} /> : (
          <>
          <div className="flex flex-col gap-2">
            <span className="text-[13px] text-[#C9CFDA]">{tr("Material type")}</span>
            <div className="grid grid-cols-2 gap-2">
              {PROFILES.map((p) => (
                <button
                  key={p.id}
                  onClick={() => setProfile(p.id)}
                  aria-pressed={profile === p.id}
                  className={`flex min-h-14 flex-col gap-0.5 rounded-[10px] px-3 py-2 text-left text-[13px] ${profile === p.id ? "border-2 border-[#4C9BFF] bg-[#16233D] text-white" : "border border-[#3A4150] bg-[#1B202B]"}`}
                >
                  <span className="font-semibold">{p.label}</span>
                  <span className={`text-[11px] ${profile === p.id ? "text-[#A9BEE6]" : "text-[#8F98A8]"}`}>{p.hint}</span>
                </button>
              ))}
            </div>
          </div>
          <fieldset className="m-0 flex flex-col gap-2.5 border-0 p-0 text-[13px]">
            <legend className="mb-2 text-[#C9CFDA]">{tr("After capture")}</legend>
            <Check label={tr("Auto-capture when the page is steady")} checked={autoCapture} onChange={setAutoCapture} disabled={source === "phone"} />
            <Check label={tr("Make enhanced version on Finish (original kept)")} checked={autoEnhance} onChange={setAutoEnhance} disabled={provisional} />
            <Check label={tr("OCR Khmer + English → searchable PDF")} checked={autoOcr} onChange={setAutoOcr} disabled={profile === "photo" || profile === "map" || provisional} />
          </fieldset>
          </>
          )}
          <div className="mt-auto rounded-[10px] bg-[#1B202B] px-3.5 py-3 text-xs leading-relaxed text-[#A3ABBA]">
            {tr("Every capture is stored untouched as")}{" "}<b className="text-[#FFC37A]">v1</b>{" "}{tr("with a SHA-256 checksum. Enhancement is saved as a new version.")}
          </div>
        </aside>
      </div>
    </div>
  );
}

function Check({ label, checked, onChange, disabled }: { label: string; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <label className={`flex min-h-8 items-center gap-2.5 ${disabled ? "opacity-40" : ""}`}>
      <input type="checkbox" className="h-[18px] w-[18px]" checked={checked && !disabled} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

// ---------------------------------------------------------------- USB / built-in camera

function UsbCamera({ itemId, autoCapture, objectMode, onCaptured, grabRef }: { itemId: string; autoCapture: boolean; objectMode: boolean; onCaptured: () => void; grabRef?: React.MutableRefObject<() => string | null> }) {
  const video = useRef<HTMLVideoElement>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState<string>("");
  const [corners, setCorners] = useState<Corners>(null);
  const [status, setStatus] = useState<{ blurry: boolean; found: boolean } | null>(null);
  const [camErr, setCamErr] = useState<string | null>(null);
  const [flash, setFlash] = useState(false);
  const [rotation, setRotation] = useState(0);
  const stable = useRef<{ last: Corners; count: number; armed: boolean }>({ last: null, count: 0, armed: true });
  const [intervalSec, setIntervalSec] = useState(0); // 3D turntable: capture every N s while sharp
  const blurry = useRef(false);
  const capturing = useRef(false);

  useEffect(() => {
    let stream: MediaStream | null = null;
    (async () => {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: { deviceId: deviceId ? { exact: deviceId } : undefined, width: { ideal: 4096 }, height: { ideal: 3072 } },
          audio: false,
        });
        if (video.current) video.current.srcObject = stream;
        const all = await navigator.mediaDevices.enumerateDevices();
        setDevices(all.filter((d) => d.kind === "videoinput"));
        setCamErr(null);
      } catch (e: any) {
        setCamErr(e?.name === "NotFoundError" || e?.name === "OverconstrainedError" ? "No camera found. Plug in a USB document camera, or switch to Phone over Wi-Fi." : `Camera unavailable: ${e?.message ?? e}`);
      }
    })();
    return () => stream?.getTracks().forEach((t) => t.stop());
  }, [deviceId]);

  // full-resolution captures are PNG (lossless) → stored as TIFF masters; previews stay JPEG
  const frame = (maxSide?: number, quality = 0.95, lossless = false) => {
    const v = video.current;
    if (!v || !v.videoWidth) return null;
    const s = maxSide ? Math.min(1, maxSide / Math.max(v.videoWidth, v.videoHeight)) : 1;
    const c = document.createElement("canvas");
    const rot = rotation % 180 !== 0;
    const w = Math.round(v.videoWidth * s), h = Math.round(v.videoHeight * s);
    c.width = rot ? h : w;
    c.height = rot ? w : h;
    const ctx = c.getContext("2d")!;
    ctx.translate(c.width / 2, c.height / 2);
    ctx.rotate((rotation * Math.PI) / 180);
    ctx.drawImage(v, -w / 2, -h / 2, w, h);
    return lossless ? c.toDataURL("image/png") : c.toDataURL("image/jpeg", quality);
  };
  if (grabRef) grabRef.current = () => frame(undefined, 0, true);

  const capture = useCallback(async () => {
    if (capturing.current) return;
    const data = frame(undefined, 0, true);
    if (!data) return;
    capturing.current = true;
    setFlash(true);
    setTimeout(() => setFlash(false), 150);
    try {
      await call("scan.capture", { id: itemId, image_b64: data });
      onCaptured();
    } finally {
      capturing.current = false;
    }
  }, [itemId, rotation, onCaptured]);

  // live page detection for the overlay + steady-page auto-capture
  useEffect(() => {
    if (camErr) return;
    let alive = true;
    const tick = async () => {
      const small = frame(640, 0.6);
      if (small) {
        try {
          const d = await call<{ found: boolean; corners: Corners; blurry: boolean }>("scan.detect", { image_b64: small });
          if (!alive) return;
          setCorners(objectMode ? null : d.corners);  // 3D: no page outline, only the blur check
          setStatus({ blurry: d.blurry, found: d.found });
          blurry.current = d.blurry;
          const st = stable.current;
          const moved = !d.corners || !st.last || d.corners.some(([x, y], i) => Math.hypot(x - st.last![i][0], y - st.last![i][1]) > 0.012);
          if (moved) {
            // a big move (page turned) re-arms auto-capture
            if (d.corners && st.last && d.corners.some(([x, y], i) => Math.hypot(x - st.last![i][0], y - st.last![i][1]) > 0.05)) st.armed = true;
            st.count = 0;
          } else st.count += 1;
          st.last = d.corners;
          if (autoCapture && st.armed && d.found && !d.blurry && st.count >= 3) {
            st.armed = false;
            void capture();
          }
        } catch {
          /* detection is best-effort */
        }
      }
      if (alive) setTimeout(tick, 600);
    };
    const t = setTimeout(tick, 600);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [camErr, autoCapture, capture, rotation]);

  // turntable mode: shoot every N seconds, skipping blurry frames (the table is still moving)
  useEffect(() => {
    if (!objectMode || !intervalSec || camErr) return;
    const t = setInterval(() => { if (!blurry.current) void capture(); }, intervalSec * 1000);
    return () => clearInterval(t);
  }, [objectMode, intervalSec, camErr, capture]);

  const label = !status ? tr("Starting camera…") : objectMode ? (status.blurry ? tr("Hold steady — image is blurry") : tr("Sharp · capture, then move ~15° around the object")) : !status.found ? tr("Place the page inside the frame") : status.blurry ? tr("Hold steady — image is blurry") : autoCapture ? tr("Page found · capturing when steady") : tr("Page edges found · press capture");

  return (
    <>
      {devices.length > 1 && (
        <select aria-label={tr("Camera")} value={deviceId} onChange={(e) => setDeviceId(e.target.value)} className="h-10 self-end rounded-lg border border-[#3A4150] bg-[#1B202B] px-2 text-sm">
          {devices.map((d) => (
            <option key={d.deviceId} value={d.deviceId}>{d.label || tr("Camera")}</option>
          ))}
        </select>
      )}
      <div className="relative w-full max-w-[820px] overflow-hidden rounded-2xl bg-[#2A2620]">
        {camErr ? (
          <div className="flex h-[520px] items-center justify-center p-10 text-center text-[#C9CFDA]">{camErr}</div>
        ) : (
          <>
            <video ref={video} autoPlay playsInline muted className="block w-full" style={{ transform: `rotate(${rotation}deg)` }} />
            {corners && (
              <svg className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
                <polygon points={corners.map((c) => c.join(",")).join(" ")} fill="rgba(76,155,255,0.12)" stroke="#4C9BFF" strokeWidth="0.004" />
              </svg>
            )}
            <span className={`absolute top-4 left-4 rounded-md bg-[rgba(15,18,24,0.8)] px-2.5 py-1 text-xs ${(objectMode || status?.found) && !status?.blurry ? "text-[#9FE3B5]" : "text-[#FFD27A]"}`}>{label}</span>
            {flash && <div className="absolute inset-0 bg-white/70" />}
          </>
        )}
      </div>
      <div className="flex items-center gap-3.5">
        <button aria-label={tr("Rotate 90°")} onClick={() => setRotation((r) => (r + 90) % 360)} className="flex h-12 w-12 items-center justify-center rounded-full border border-[#3A4150] bg-[#1B202B]">
          {Icon.rotate()}
        </button>
        <button aria-label={tr("Capture page")} onClick={() => void capture()} disabled={!!camErr} className="h-[76px] w-[76px] rounded-full border-4 border-[#E7EAF0] bg-accent" />
        <span className="w-12 text-center text-xs text-[#8F98A8]">{tr("Space")}</span>
      </div>
      {objectMode && (
        <label className="flex items-center gap-2 text-[13px] text-[#C9CFDA]">
          {tr("Turntable auto-capture")}
          <select value={intervalSec} onChange={(e) => setIntervalSec(+e.target.value)} className="h-9 rounded-lg border border-[#3A4150] bg-[#1B202B] px-2">
            <option value={0}>{tr("Off")}</option>
            <option value={2}>{tr("every 2 s")}</option>
            <option value={3}>{tr("every 3 s")}</option>
            <option value={5}>{tr("every 5 s")}</option>
          </select>
          {intervalSec > 0 && <span className="text-[#9FE3B5]">{tr("capturing… set the turntable to ~15° per step")}</span>}
        </label>
      )}
      <SpaceToCapture onCapture={capture} />
    </>
  );
}

function SpaceToCapture({ onCapture }: { onCapture: () => void }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (e.code === "Space" && tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
        e.preventDefault();
        onCapture();
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onCapture]);
  return null;
}

// ---------------------------------------------------------------- tethered DSLR / mirrorless (gphoto2)

function TetherCamera({ itemId, lastPage, onCaptured }: { itemId: string; lastPage?: { path: string; display_path?: string | null; seq: number | null }; onCaptured: () => void }) {
  const [st, setSt] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const refresh = () => call<any>("tether.status").then(setSt).catch((e) => setErr(String(e?.message ?? e)));
  useEffect(() => { void refresh(); }, []);
  const shoot = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await call<any>("tether.capture", { id: itemId });
      setMsg(tr("Page {v0} saved · {v1} · {v2}", { v0: r.seq, v1: r.kept, v2: r.grade === "master" ? tr("Master grade") : tr("Access grade") }));
      onCaptured();
    } catch (e: any) { setErr(trMsg(String(e?.message ?? e).split("\n")[0])); } finally { setBusy(false); }
  };
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.code === "Space" && !busy && st?.camera && (e.target as HTMLElement)?.tagName !== "INPUT") { e.preventDefault(); void shoot(); } };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  });
  return (
    <div className="flex w-full max-w-[820px] flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3 rounded-2xl bg-[#1B202B] p-5">
        <div className="mr-auto flex flex-col gap-1">
          <span className="text-base font-bold">{st?.camera ?? (st ? tr("No camera") : "…")}</span>
          <span className="text-xs text-[#A3ABBA]">{st?.camera ? Object.entries(st.settings ?? {}).map(([k, v]) => `${k} ${v}`).join(" · ") : st?.reason ? trMsg(st.reason) : ""}</span>
        </div>
        <Button variant="secondary" className="!border-0 !bg-[#2A3140] !text-white" onClick={refresh}>{tr("Check camera")}</Button>
        <Button disabled={!st?.camera || busy} onClick={shoot}>{busy ? tr("Shooting…") : tr("Shoot page (Space)")}</Button>
      </div>
      {st?.warnings?.length > 0 && (
        <ul className="m-0 flex flex-col gap-1 rounded-xl bg-[#3A2E12] p-3 pl-7 text-[13px] text-[#F4C76A]">
          {st.warnings.map((w: string) => <li key={w}>{trMsg(w)}</li>)}
        </ul>
      )}
      {msg && <div role="status" className="text-sm text-[#9FE3B5]">{msg}</div>}
      {err && <div role="alert" className="text-sm text-[#FF9C9C]">{err}</div>}
      {lastPage && <img src={thumbUrl(lastPage.display_path ?? lastPage.path, 1200)} alt={tr("Page {v0}", { v0: lastPage.seq })} className="max-h-[60vh] self-center rounded-lg" />}
      <span className="text-xs leading-relaxed text-[#A3ABBA]">{tr("Set the camera to manual exposure, fixed ISO, a fixed white balance and manual focus, then shoot the colour target and measure the ruler. RAW files are kept byte-for-byte as masters. Windows: use the camera maker's tethering app into a folder and import from there.")}</span>
    </div>
  );
}

// ---------------------------------------------------------------- phone over Wi-Fi

function PhoneCamera({ itemId, profile, port, onCaptured }: { itemId: string; profile: Profile; port?: number; onCaptured: () => void }) {
  const [session, setSession] = useState<PhoneSession | null>(null);
  const [last, setLast] = useState<{ thumb: string; seq: number } | null>(null);
  const [live, setLive] = useState<{ frame: string; corners: number[][] | null; blurry: boolean; at: number } | null>(null);
  const [mode, setMode] = useState<"basic" | "live">("basic");
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let stop = false;
    call<PhoneSession>("phone.start", { id: itemId, profile, port: port ?? 8790 })
      .then((s) => !stop && setSession(s))
      .catch((e) => setErr(String(e?.message ?? e)));
    const off = onEngineEvent((ev) => {
      if (ev.event === "phone.capture" && ev.data.item_id === itemId) {
        setLast({ thumb: ev.data.thumb, seq: ev.data.seq });
        onCaptured();
      }
      if (ev.event === "phone.preview") setLive({ ...ev.data, at: Date.now() });
    });
    return () => {
      stop = true;
      off();
      void call("phone.stop").catch(() => {});
    };
  }, [itemId]);

  useEffect(() => {
    if (session) void call("phone.bind", { id: itemId, profile });
  }, [profile]);

  return (
    <div className="flex w-full max-w-[820px] flex-wrap items-start justify-center gap-6">
      <div className="flex w-[340px] flex-col items-center gap-3 rounded-2xl bg-white p-6 text-ink">
        <span className="self-start text-base font-bold">{tr("Pair your phone")}</span>
        <span className="self-start text-[13px] leading-relaxed text-[#4A5263]">
          {tr("Scan this code with the phone camera. Phone and computer must be on the same Wi-Fi. Nothing to install.")}
          <br />
          <span className="font-khmer">ស្កេនកូដនេះដោយកាមេរ៉ាទូរស័ព្ទ</span>
        </span>
        {err ? (
          <p className="text-sm text-bad">{err}</p>
        ) : session ? (
          <>
            {session.live_url && (
              <div className="flex self-stretch rounded-lg bg-[#F1F3F6] p-1 text-[13px]" role="tablist">
                {(["basic", "live"] as const).map((m) => (
                  <button key={m} role="tab" aria-selected={mode === m} className={`h-8 flex-1 rounded-md ${mode === m ? "bg-white font-semibold shadow-sm" : "text-muted"}`} onClick={() => setMode(m)}>
                    {m === "basic" ? tr("Camera app") : tr("Live camera")}
                  </button>
                ))}
              </div>
            )}
            {mode === "live" && session.live_url ? (
              <>
                <div role="img" aria-label={tr("Live camera QR code")} className="h-[200px] w-[200px] [&>svg]:h-full [&>svg]:w-full" dangerouslySetInnerHTML={{ __html: session.live_qr_svg! }} />
                <code className="rounded-md bg-[#F1F3F6] px-2.5 py-1.5 text-[12px] break-all">{session.live_url}</code>
                <details className="self-stretch text-xs text-[#4A5263]">
                  <summary className="cursor-pointer font-semibold">{tr("First time on this phone: install the station certificate")}</summary>
                  <div className="mt-2 flex flex-col items-center gap-2">
                    <div role="img" aria-label={tr("Certificate QR code")} className="h-[140px] w-[140px] [&>svg]:h-full [&>svg]:w-full" dangerouslySetInnerHTML={{ __html: session.ca_qr_svg! }} />
                    <span>{tr("Android: open it, name it “Lexi Scan”, use for VPN and apps / Wi-Fi → then Settings → Security → Encryption & credentials → Install a certificate → CA certificate.")}</span>
                    <span>{tr("iPhone: open it → Allow → Settings → Profile Downloaded → Install; then Settings → General → About → Certificate Trust Settings → turn on “Lexi Digital Scan station CA”.")}</span>
                    <span className="break-all font-mono text-[10px] text-muted">SHA-256 {session.ca_sha256}</span>
                    <span>{tr("This certificate only works for local network addresses — it cannot be used for any website.")}</span>
                  </div>
                </details>
              </>
            ) : (
              <>
                <div role="img" aria-label={tr("Pairing QR code")} className="h-[220px] w-[220px] [&>svg]:h-full [&>svg]:w-full" dangerouslySetInnerHTML={{ __html: session.qr_svg }} />
                <code className="rounded-md bg-[#F1F3F6] px-2.5 py-1.5 text-[13px] break-all">{session.url}</code>
              </>
            )}
            <span className="self-start text-xs text-muted">
              {tr("If the phone can't open it, allow Lexi Digital Scan through the firewall for private networks (port")}{" "}{session.port}{session.https_port ? `, ${session.https_port}` : ""}).
            </span>
            {session.live_error && <span className="self-start text-xs text-muted">{trMsg(session.live_error)}</span>}
          </>
        ) : (
          <div className="h-[220px] w-[220px] animate-pulse rounded-lg bg-[#EEF0F3]" />
        )}
      </div>
      <div className="flex w-[340px] flex-col gap-3 rounded-2xl bg-[#1B202B] p-6">
        {live && Date.now() - live.at < 3000 && (
          <div className="relative">
            <span className="mb-1 block font-semibold">{tr("Phone view (live)")}</span>
            <img src={live.frame} alt={tr("What the phone camera sees")} className="w-full rounded-lg" />
            {live.corners && (
              <svg className="pointer-events-none absolute inset-x-0 bottom-0 top-6 h-[calc(100%-24px)] w-full" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
                <polygon points={live.corners.map((c) => c.join(",")).join(" ")} fill="rgba(30,79,184,.15)" stroke={live.blurry ? "#E5484D" : "#4C8DFF"} strokeWidth={0.006} />
              </svg>
            )}
          </div>
        )}
        <span className="font-semibold">{tr("Latest from phone")}</span>
        {last ? (
          <>
            <img src={last.thumb} alt={tr("Page {v0} from phone", { v0: last.seq })} className="w-full rounded-lg" />
            <span className="text-sm text-[#9FE3B5]">{tr("Page")}{" "}{last.seq}{" "}{tr("received")}</span>
          </>
        ) : (
          <div className="flex h-[260px] items-center justify-center rounded-lg border-2 border-dashed border-[#3A4150] text-center text-sm text-[#8F98A8]">
            {tr("Waiting for the first photo…")}
          </div>
        )}
        <span className="text-xs leading-relaxed text-[#A3ABBA]">
          {tr("Photos arrive at full camera resolution. Lay the page flat and avoid shadows from the phone. On iPhone, set Camera → Formats → Most Compatible.")}
        </span>
      </div>
    </div>
  );
}


/** 3D photo-set capture: progress towards a good orbit set + the rules that matter. */
function ObjectGuide({ count }: { count: number }) {
  const rings = [
    { name: tr("Low ring (camera at table height)"), from: 0, to: 24 },
    { name: tr("Middle ring (~30° above)"), from: 24, to: 48 },
    { name: tr("High ring (~60° above)"), from: 48, to: 72 },
  ];
  return (
    <div className="flex flex-col gap-3 text-[13px]">
      <span className="text-[#C9CFDA]">{tr("3D object · photo set")}</span>
      <div className="rounded-[10px] bg-[#1B202B] p-3.5">
        <div className="mb-2 flex justify-between"><span className="font-semibold">{count}{" "}{tr("photos")}</span><span className="text-[#8F98A8]">{tr("aim for 40–120")}</span></div>
        {rings.map((r) => {
          const n = Math.max(0, Math.min(24, count - r.from));
          return (
            <div key={r.name} className="mb-2">
              <div className="mb-1 flex justify-between text-xs text-[#A3ABBA]"><span>{r.name}</span><span>{n}/24</span></div>
              <div className="h-1.5 rounded bg-[#2E3442]"><div className="h-1.5 rounded bg-[#4C9BFF]" style={{ width: `${(100 * n) / 24}%` }} /></div>
            </div>
          );
        })}
      </div>
      <ul className="m-0 flex list-disc flex-col gap-1.5 pl-4 text-xs leading-relaxed text-[#C9CFDA]">
        <li>{tr("Walk around the object (or turn it on a turntable) about 15° between photos: 24 per ring.")}</li>
        <li>{tr("Fill most of the frame; keep the whole object in view and in focus.")}</li>
        <li>{tr("Soft, even light. No flash. Shiny objects: a light dusting spray or cross-polarised light.")}</li>
        <li>{tr("Don't move the object during a ring. For the underside, flip it and shoot another set.")}</li>
        <li>{tr("Use a plain background or a textured mat, not people walking past.")}</li>
      </ul>
    </div>
  );
}

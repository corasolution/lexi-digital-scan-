import { trMsg } from "../i18n/messages";
// One client for the engine, three transports:
//  - inside Tauri: invoke("engine_call") -> Rust -> lexi-engine stdio JSON-RPC, or — when the
//    station is paired with a Lexi Hub — Rust -> the hub over pinned HTTPS (src-tauri/src/hub.rs:
//    uploads, downloads and events are handled there, so screens do not change)
//  - in a plain browser (dev / screenshots): HTTP to `python -m lexi_engine.devbridge`, or to a hub
//    (localStorage "lds-hub" = {url, session}; development only, no certificate pinning)
import { convertFileSrc } from "@tauri-apps/api/core";
import type { EngineEvent } from "./types";

export const isTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
const BRIDGE = (import.meta.env.VITE_ENGINE_BRIDGE as string | undefined) ?? "http://127.0.0.1:8765";

/** Paired with a Lexi Hub (set from the settings at start-up, see loadSettings). */
export let hubMode = false;
let hubRoot = "";
const browserHub = (): { url: string; session: string } | null => {
  try { return isTauri ? null : JSON.parse(localStorage.getItem("lds-hub") || "null"); } catch { return null; }
};

export async function call<T = any>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  if (isTauri) {
    const { invoke } = await import("@tauri-apps/api/core");
    try {
      return await invoke<T>("engine_call", { method, params });
    } catch (e: any) {
      throw new Error(trMsg(String(e?.message ?? e))); // engine errors shown in the UI language
    }
  }
  const bh = browserHub();
  const r = await fetch(`${bh ? bh.url : BRIDGE}/rpc`, {
    method: "POST",
    headers: { "content-type": "application/json", ...(bh ? { authorization: `Bearer ${bh.session}` } : {}) },
    body: JSON.stringify({ method, params }),
  });
  const msg = await r.json();
  if (msg.error) throw new Error(trMsg(msg.error.message));
  return msg.result as T;
}

export async function openArchive(root: string, force = false) {
  let r: any;
  if (isTauri) {
    const { invoke } = await import("@tauri-apps/api/core");
    r = await invoke("archive_open", { root, force });
  } else {
    r = await call("archive.open", { root, force });
  }
  if (r?.hub) hubRoot = r.root;
  return r;
}

/** Pair this station with a Lexi Hub using the code from the hub admin. */
export async function hubPair(pairing: string): Promise<{ url: string; station: string }> {
  const { invoke } = await import("@tauri-apps/api/core");
  try {
    return await invoke("hub_pair", { pairing });
  } catch (e: any) {
    throw new Error(trMsg(String(e?.message ?? e)));
  }
}

export async function hubDisconnect() {
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("hub_disconnect");
}

type Listener = (e: EngineEvent) => void;
const listeners = new Set<Listener>();
let wired = false;

async function wire() {
  if (wired) return;
  wired = true;
  if (isTauri) {
    const { listen } = await import("@tauri-apps/api/event");
    await listen<EngineEvent>("engine://event", (e) => listeners.forEach((l) => l(e.payload)));
  } else {
    const bh = browserHub();
    const es = new EventSource(bh ? `${bh.url}/events?s=${encodeURIComponent(bh.session)}` : `${BRIDGE}/events`);
    es.onmessage = (m) => {
      const ev = JSON.parse(m.data) as EngineEvent;
      listeners.forEach((l) => l(ev));
    };
  }
}

export function onEngineEvent(l: Listener): () => void {
  listeners.add(l);
  void wire();
  return () => listeners.delete(l);
}

/** URL the webview can load for a file inside the archive. */
export function fileUrl(path: string | null | undefined): string | undefined {
  if (!path) return undefined;
  if (isTauri) {
    return hubMode ? convertFileSrc(path, "lexihub") : convertFileSrc(path);
  }
  const bh = browserHub();
  if (bh) return `${bh.url}/file?path=${encodeURIComponent(path)}&s=${encodeURIComponent(bh.session)}`;
  return `${BRIDGE}/file?path=${encodeURIComponent(path)}`;
}

/** A downscaled preview of an image (v1.20). On a hub station the hub makes it once and the
 *  station keeps it on disk (src-tauri imgcache.rs), so lists and page strips don't pull full-size
 *  originals over the network. On a desktop the file is local, so it is the file itself. */
export function thumbUrl(path: string | null | undefined, w: 160 | 360 | 720 | 1200 = 360): string | undefined {
  if (!path) return undefined;
  if (isTauri) return hubMode ? `${convertFileSrc(path, "lexihub")}?w=${w}` : convertFileSrc(path);
  const bh = browserHub();
  if (bh) return `${bh.url}/file?path=${encodeURIComponent(path)}&w=${w}&s=${encodeURIComponent(bh.session)}`;
  return `${BRIDGE}/file?path=${encodeURIComponent(path)}`;
}

export async function pickFiles(): Promise<string[]> {
  if (!isTauri) return [];
  const { open } = await import("@tauri-apps/plugin-dialog");
  const res = await open({
    multiple: true,
    filters: [
      { name: "Images, PDF & 3D", extensions: ["jpg", "jpeg", "png", "tif", "tiff", "webp", "heic", "heif", "dng", "cr2", "cr3", "nef", "arw", "raf", "orf", "rw2", "pef", "pdf", "glb", "gltf", "bin", "obj", "mtl", "ply", "stl", "usdz", "zip"] },
    ],
  });
  return (Array.isArray(res) ? res : res ? [res] : []) as string[];
}

export async function pickSavePath(defaultName: string, ext: string): Promise<string | null> {
  if (!isTauri) return null;
  const { save } = await import("@tauri-apps/plugin-dialog");
  return (await save({ defaultPath: defaultName, filters: [{ name: ext.toUpperCase(), extensions: [ext] }] })) as string | null;
}

export async function pickFolder(): Promise<string | null> {
  if (!isTauri) return null;
  const { open } = await import("@tauri-apps/plugin-dialog");
  return (await open({ directory: true })) as string | null;
}

export async function reveal(path: string) {
  if (!isTauri) return;
  const { revealItemInDir } = await import("@tauri-apps/plugin-opener");
  if (hubMode && hubRoot && path.startsWith(hubRoot)) {
    // a file in the hub's archive (e.g. an item's PDF): fetch it into Downloads first
    const { invoke } = await import("@tauri-apps/api/core");
    path = await invoke<string>("hub_download", { path });
  }
  await revealItemInDir(path);
}

export async function loadSettings(): Promise<Settings> {
  if (isTauri) {
    const { invoke } = await import("@tauri-apps/api/core");
    const v = await invoke<Settings>("settings_load");
    hubMode = !!v.hubUrl;
    return v;
  }
  const s = localStorage.getItem("lds-settings");
  const bh = browserHub();
  hubMode = !!bh;
  return { archiveRoot: "", ...(s ? JSON.parse(s) : {}), ...(bh ? { hubUrl: bh.url, hubStation: (bh as any).station } : {}) };
}

export async function saveSettings(s: Settings) {
  if (isTauri) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("settings_save", { settings: s });
    await invoke("engine_restart");
    return;
  }
  localStorage.setItem("lds-settings", JSON.stringify(s));
}

export interface Settings {
  archiveRoot: string;
  geminiApiKey?: string;
  updatePolicy?: "auto" | "notify" | "off";
  ocrLangs?: string;
  phonePort?: number;
  elibraryUrl?: string;
  elibraryToken?: string;
  secretsInKeychain?: boolean;
  marcOrgCode?: string; // MARC organisation code for 003/040 (e.g. from the Library of Congress list)
  publicBaseUrl?: string; // where the eLibrary serves exported files (MARC 856 / BIBFRAME locators)
  hubUrl?: string; // paired Lexi Hub (multi-station); archiveRoot then holds the hub address
  hubStation?: string; // this station's name on the hub
}

/** Open a web page (the Lexi account portal) in the system browser. */
export async function openExternal(url: string) {
  if (!/^https?:\/\//.test(url)) return;
  if (!isTauri) { window.open(url, "_blank", "noopener"); return; }
  const { openUrl } = await import("@tauri-apps/plugin-opener");
  await openUrl(url);
}

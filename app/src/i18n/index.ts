// Interface language. Strings are keyed by their English text: t("Save") → Khmer when the UI is
// Khmer and a translation exists, else the English. Add translations in km.ts (same key).
// {name} placeholders are filled from `vars`. The App remounts on language change (key={lang}).
import km from "./km";

export type Lang = "en" | "km";
const KEY = "lds-lang";
let current: Lang = (() => {
  try {
    return (localStorage.getItem(KEY) as Lang) || "en";
  } catch {
    return "en";
  }
})();
if (typeof document !== "undefined") document.documentElement.lang = current;

export const getLang = () => current;
export function setLang(l: Lang) {
  current = l;
  try { localStorage.setItem(KEY, l); } catch { /* storage unavailable */ }
  document.documentElement.lang = l;
  listeners.forEach((f) => f(l));
  location.reload(); // labels defined at module load (profiles, statuses…) are re-evaluated
}
const listeners = new Set<(l: Lang) => void>();
export const onLang = (f: (l: Lang) => void) => { listeners.add(f); return () => { listeners.delete(f); }; };

const missing = new Set<string>();
export function t(en: string, vars?: Record<string, string | number | null | undefined>): string {
  let s = en;
  if (current === "km") {
    const k = (km as Record<string, string>)[en];
    if (k) s = k;
    else if (import.meta.env.DEV && !missing.has(en)) { missing.add(en); (window as any).__ldsMissing = [...missing]; }
  }
  if (vars) for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(String(v ?? ""));
  return s;
}
export const tr = t; // alias used in components (many have a local variable named `t`)

/** Version labels come from the engine in English ("Enhanced (book)", "Redacted", "AI restored (×2)"). */
export function versionLabel(label: string | null | undefined): string {
  if (!label) return "";
  const m = label.match(/^([^(]+?)\s*\((.+)\)$/);
  return m ? `${t(m[1].trim())} (${t(m[2].trim().replace(/^./, (c) => c.toUpperCase()))})` : t(label);
}
export const roleLabel = (r: string) => t(r[0].toUpperCase() + r.slice(1));

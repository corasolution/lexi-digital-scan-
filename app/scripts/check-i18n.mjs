// Checks the Khmer dictionary: every placeholder in the English key appears in the Khmer text,
// and every tr("…") key used in src/ is either translated or deliberately left in English.
import fs from "fs";
import path from "path";
const src = fs.readFileSync("src/i18n/km.ts", "utf8");
const km = Object.fromEntries([...src.matchAll(/^\s+("(?:[^"\\]|\\.)*"): ("(?:[^"\\]|\\.)*"),$/gm)].map((m) => [JSON.parse(m[1]), JSON.parse(m[2])]));
const KEEP = new Set(["Lexi Digital Scan", "Lexi Core", "OCR:", "OCR", "PIN", "MB", "GB", "mm", "PDF", "MARC21", "BIBFRAME 2.0", "ARK:", "Shoulder",
  " · PDF", "· JHOVE", "· veraPDF", "Real-ESRGAN “", "ISAD(G) ·", "khm+eng", "lds2026000001", "records.mrc", "sk-ant-…", "php artisan scan-import:run <zip>",
  "Cpāpʹ stībī carācaraṇ phlūv gok", "1972 · 1966? · 196X · 1979/1998", "H 24 cm × Ø 17 cm"]);
let bad = 0;
for (const [en, k] of Object.entries(km)) {
  for (const ph of en.match(/\{v\d+\}/g) ?? []) if (!k.includes(ph)) { console.log("placeholder", ph, "missing in:", en); bad++; }
}
const used = new Set();
const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).forEach((e) => e.isDirectory() ? walk(path.join(d, e.name)) : /\.tsx?$/.test(e.name) && fs.readFileSync(path.join(d, e.name), "utf8").replace(/\btr\(("(?:[^"\\]|\\.)*")/g, (_, s) => used.add(JSON.parse(s))));
walk("src");
// engine message templates (src/i18n/messages.ts) need a Khmer translation too
const msgSrc = fs.readFileSync("src/i18n/messages.ts", "utf8");
const tpls = [...msgSrc.slice(msgSrc.indexOf("TEMPLATES"), msgSrc.indexOf("];")).matchAll(/^\s+("(?:[^"\\]|\\.)*"),$/gm)].map((m) => JSON.parse(m[1]));
for (const k of tpls) used.add(k);
const untranslated = [...used].filter((k) => !km[k] && !KEEP.has(k));
if (untranslated.length) { console.log("untranslated:", process.env.I18N_JSON ? JSON.stringify(untranslated) : untranslated); bad += untranslated.length; }
console.log(`${Object.keys(km).length} Khmer strings, ${used.size} keys used, ${bad} problem(s)`);
process.exit(bad ? 1 : 0);

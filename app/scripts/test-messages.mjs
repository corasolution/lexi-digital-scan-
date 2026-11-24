// Renders real engine messages (scripts/engine-messages.json, captured from a running engine) through
// trMsg in Khmer and fails if any is left in English. Run: npm run test:messages
import { execSync } from "child_process";
import fs from "fs";
const out = "/tmp/lds-messages-test.mjs";
execSync(`npx esbuild src/i18n/messages.ts --bundle --platform=node --format=esm --outfile=${out} --define:import.meta.env.DEV=false --log-level=error`);
globalThis.localStorage = { getItem: () => "km", setItem() {} };
globalThis.document = { documentElement: {} };
const { trMsg } = await import(out + "?" + Date.now());
const msgs = JSON.parse(fs.readFileSync("scripts/engine-messages.json", "utf8"));
let bad = 0;
for (const m of msgs) {
  const k = trMsg(m);
  const ok = k !== m && /[ក-៿]/.test(k);
  if (!ok) bad++;
  console.log(ok ? "ok  " : "MISS", m, "\n     →", k);
}
console.log(`${msgs.length - bad}/${msgs.length} engine messages translated`);
process.exit(bad ? 1 : 0);

// v1.31: the SAME Worker (src/index.js) in Cloudflare's own runtime (workerd, via `wrangler dev --local`) with a local
// D1 database built from schema.sql — what `wrangler deploy` will run. The Node suite (npm test) stays the main test:
// it can move the clock and fake ABA; this one proves the things only the real runtime can: the module loads
// (named exports), Web Crypto Ed25519 + PBKDF2 limits, D1 itself, the cron handler and the email binding.
// Gemini is the stand-in from dev-server.mjs, reached over HTTP. Run: npm run test:workerd
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, writeFileSync, readFileSync, existsSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import crypto from "node:crypto";
import { canonical } from "../src/lib.js";

const ROOT = new URL("..", import.meta.url).pathname;
const WRANGLER = join(ROOT, "node_modules", ".bin", "wrangler");
const keyFile = readFileSync(new URL("../../../engine/tests/licence_test_key.py", import.meta.url), "utf8");
const PRIV = keyFile.match(/TEST_PRIVATE = "([^"]+)"/)[1], PUB = keyFile.match(/TEST_PUBLIC = "([^"]+)"/)[1];
const b64u = (b) => Buffer.from(b, "base64").toString("base64url");
const signer = crypto.createPrivateKey({ key: { kty: "OKP", crv: "Ed25519", d: b64u(PRIV), x: b64u(PUB) }, format: "jwk" });
function licence(customer, { id = "LXL-WD-0001", credits = 5000 } = {}) {
  const doc = { lexi_licence: 1, id, issued: "2026-11-24", customer: { id: customer, name: customer.toUpperCase() },
    apps: { "lexi-digital-scan": { plan: "pro", pcs: 2, expires: "2099-12-31", features: ["*"], ai_credits_month: credits } } };
  doc.sig = crypto.sign(null, Buffer.from(canonical(doc)), signer).toString("base64");
  return doc;
}
const wait = async (url, ms = 60000) => {
  const end = Date.now() + ms;
  for (;;) {
    try { const r = await fetch(url); if (r.status < 500) return; } catch {}
    if (Date.now() > end) throw new Error("workerd did not start: " + url);
    await new Promise((r) => setTimeout(r, 500));
  }
};

const have = existsSync(WRANGLER);
test("the Worker in Cloudflare's runtime (workerd) with a local D1", { skip: have ? false : "wrangler not installed (npm install)" }, async () => {
  const dir = mkdtempSync(join(tmpdir(), "lexi-workerd-"));
  const SP = 22500 + Math.floor(Math.random() * 500), WP = SP + 600;
  const STUB = `http://127.0.0.1:${SP}`, BASE = `http://127.0.0.1:${WP}`;
  // dev-server.mjs only serves as the stand-in Gemini here
  const stub = spawn("node", ["--no-warnings", "dev-server.mjs"], { cwd: ROOT, env: { ...process.env, PORT: String(SP) } });
  await new Promise((ok) => stub.stdout.once("data", ok));
  writeFileSync(join(dir, "wrangler.toml"), `name = "lexi-ai-test"
main = "${join(ROOT, "src", "index.js")}"
compatibility_date = "2026-11-01"
[[d1_databases]]
binding = "DB"
database_name = "lexi-ai"
database_id = "00000000-0000-0000-0000-000000000000"
[[send_email]]
name = "EMAIL"
[vars]
LICENCE_PUBKEY = "${PUB}"
GEMINI_KEY = "test"
GEMINI_BASE = "${STUB}/gemini"
PORTAL_URL = "${BASE}"
SETUP_TOKEN = "s3tup"
MODELS = '{"lite": "gemini-3.1-flash-lite", "quality": "gemini-3.6-flash"}'
PRICES = '{"gemini-3.1-flash-lite": {"in": 0.25, "out": 1.50}, "gemini-3.6-flash": {"in": 0.75, "out": 3.75}}'
PLANS = '{"pro": {"month": 20, "year": 240, "ai_credits_month": 5000}}'
TOPUP = '{"usd": 15, "credits": 10000, "days": 365}'
MAIL_FROM = "Lexi Core <account@lexicoretech.com>"
`);
  const cfg = ["--config", join(dir, "wrangler.toml"), "--persist-to", join(dir, "state")];
  const d1 = (sql) => JSON.parse(execFileSync(WRANGLER, ["d1", "execute", "lexi-ai", "--local", ...cfg, "--json", "--command", sql],
    { cwd: dir, env: { ...process.env, WRANGLER_SEND_METRICS: "false" } }).toString())[0].results;
  execFileSync(WRANGLER, ["d1", "execute", "lexi-ai", "--local", ...cfg, "--file", join(ROOT, "schema.sql")],
    { cwd: dir, stdio: "ignore", env: { ...process.env, WRANGLER_SEND_METRICS: "false" } });
  let log = "";
  const wd = spawn(WRANGLER, ["dev", "--local", "--port", String(WP), "--ip", "127.0.0.1", "--test-scheduled", ...cfg],
    { cwd: dir, env: { ...process.env, WRANGLER_SEND_METRICS: "false" } });
  wd.stdout.on("data", (b) => { log += b; });
  wd.stderr.on("data", (b) => { log += b; });
  let cookie = "";
  const go = async (path, { form, headers = {}, method } = {}) => {
    const h = { cookie, ...headers };
    let body;
    if (form) { body = new URLSearchParams(form).toString(); h["content-type"] = "application/x-www-form-urlencoded"; h.origin = BASE; }
    const r = await fetch(BASE + path, { method: method || (form ? "POST" : "GET"), headers: h, body, redirect: "manual" });
    const set = r.headers.get("set-cookie");
    if (set) { const m = set.match(/lx_s=([^;]*)/); if (m) cookie = m[1] ? `lx_s=${m[1]}` : ""; }
    return { status: r.status, location: r.headers.get("location"), text: await r.text(), headers: r.headers };
  };
  try {
    await wait(BASE + "/login");
    assert.ok(!/ERROR/.test(log), log);                                           // the module loaded (exports, imports)

    // portal: first admin, PBKDF2 at the Workers maximum, session cookie
    assert.equal((await go("/setup?token=s3tup", { form: { email: "bora@lexicoretech.com", password: "a-long-admin-pass", name: "Bora" } })).status, 303);
    let r = await go("/login", { form: { email: "bora@lexicoretech.com", password: "a-long-admin-pass" } });
    assert.equal(r.location, "/admin");
    assert.match(r.headers.get("set-cookie"), /HttpOnly; Secure; SameSite=Lax/);
    assert.equal(d1("SELECT COUNT(*) AS n FROM sessions")[0].n, 1);                 // a real D1 row
    r = await go("/admin");
    assert.equal(r.status, 200);
    assert.match(r.headers.get("content-security-policy"), /frame-ancestors 'none'/);

    // licences: Ed25519 verified with Web Crypto inside workerd
    const good = licence("mot");
    await go("/admin", { form: { id: "mot", name: "Ministry" } });
    assert.match((await go("/admin/c/mot/licence", { form: { doc: JSON.stringify(good) } })).text, /Licence LXL-WD-0001 saved/);
    const forged = { ...good, apps: { "lexi-digital-scan": { ...good.apps["lexi-digital-scan"], pcs: 99 } } };
    assert.match((await go("/admin/c/mot/licence", { form: { doc: JSON.stringify(forged) } })).text, /Not a licence signed with the Lexi Core key/);

    // the AI service: licence check, a fetch to Gemini, credits metered into D1
    const auth = (doc) => ({ authorization: "Lexi-Licence " + Buffer.from(JSON.stringify(doc)).toString("base64"), "content-type": "application/json" });
    const gen = (doc) => fetch(`${BASE}/v1/generate`, { method: "POST", headers: auth(doc),
      body: JSON.stringify({ app: "lexi-digital-scan", task: "summary", tier: "quality", parts: [{ text: "Summarise this book." }], json: true }) });
    r = await gen(good);
    assert.equal(r.status, 200);
    const out = await r.json();
    assert.ok(out.credits_charged > 0 && out.credits_left < 10000 && JSON.parse(out.text).summary_en);
    assert.equal((await gen(forged)).status, 403);
    const calls = d1("SELECT customer, task, credits FROM calls");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].customer, "mot");
    assert.equal(calls[0].credits, out.credits_charged);

    // crash reports: no licence needed, grouped in D1, shown to admins
    const crash = { schema: "lexi-scan/crash@1", kind: "engine", install_id: "ab".repeat(16), app_version: "1.31.0", os: "Windows 11",
      exception: "IndexError", message: "list index out of range at C:\\Users\\x\\a.tif",
      frames: [{ module: "lexi_engine/ops.py", line: 9, function: "ocr_page" }] };
    for (let i = 0; i < 2; i++) {
      r = await fetch(`${BASE}/v1/crash-reports/lexi-digital-scan`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(crash) });
      assert.equal(r.status, 202);
    }
    const g = d1("SELECT count, message FROM crash_groups");
    assert.equal(g[0].count, 2);
    assert.match(g[0].message, /<path>/);
    assert.match((await go("/admin/crashes")).text, /lexi_engine\/ops\.py ocr_page/);

    // account sign-in from the app: a wrong password is a clean 401, not a runtime error
    r = await fetch(`${BASE}/v1/account/signin`, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ email: "bora@lexicoretech.com", password: "wrong", app: "lexi-digital-scan", install: "x".repeat(32) }) });
    assert.ok([401, 403].includes(r.status), String(r.status));

    // email: signup sends the confirm link through the EMAIL binding (local mode), logged in mail_log
    cookie = "";
    await go("/signup", { form: { name: "Battambang Library", email: "lib@btb.edu.kh", password: "first-password-1" } });
    const mail = d1("SELECT to_addr, kind, ok, error FROM mail_log");
    assert.equal(mail.length, 1);
    assert.equal(mail[0].kind, "verify");
    assert.equal(mail[0].ok, 1, `the EMAIL binding refused the message: ${mail[0].error}`);

    // the daily cron handler runs in the runtime
    r = await fetch(`${BASE}/__scheduled?cron=0+1+*+*+*`);
    assert.equal(r.status, 200);
    assert.ok(!/Uncaught|ERROR/.test(log), log.slice(-2000));
  } finally {
    wd.kill(); stub.kill();
    rmSync(dir, { recursive: true, force: true });
  }
});

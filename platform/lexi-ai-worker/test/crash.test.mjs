// Crash reports (v1.30): the real Worker under dev-server.mjs. Run: npm test
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";

const PORT = 20500 + Math.floor(Math.random() * 1500);
const BASE = `http://127.0.0.1:${PORT}`;
const srv = spawn("node", ["--no-warnings", "dev-server.mjs"], { cwd: new URL("..", import.meta.url),
  env: { ...process.env, PORT: String(PORT), PORTAL_URL: BASE, SETUP_TOKEN: "s3tup" } });
await new Promise((ok) => srv.stdout.once("data", ok));

const sql = async (q, ...args) => (await fetch(`${BASE}/_test/sql`, { method: "POST", body: JSON.stringify({ sql: q, args }) })).json();
const clock = (iso) => fetch(`${BASE}/_test/clock`, { method: "POST", body: JSON.stringify({ iso }) });
const send = (body, app = "lexi-digital-scan", init = {}) =>
  fetch(`${BASE}/v1/crash-reports/${app}`, { method: "POST", headers: { "content-type": "application/json" },
    body: typeof body === "string" ? body : JSON.stringify(body), ...init });
const report = (over = {}) => ({
  schema: "lexi-scan/crash@1", kind: "engine", at: "2026-11-24T08:00:00+00:00", install_id: "ab".repeat(16),
  app_version: "1.30.0", os: "Windows 11", machine: "AMD64", python: "3.12.7", frozen: true,
  method: "ocr.run", param_names: ["id", "langs"], exception: "IndexError", message: "list index out of range",
  frames: [{ module: "lexi_engine/server.py", line: 120, function: "handle" }, { module: "lexi_engine/ops.py", line: 812, function: "ocr_page" }],
  ...over });

class Browser {
  constructor() { this.cookie = ""; }
  async go(path, { form } = {}) {
    const h = { cookie: this.cookie };
    let body;
    if (form) { body = new URLSearchParams(form).toString(); h["content-type"] = "application/x-www-form-urlencoded"; h.origin = BASE; }
    const r = await fetch(BASE + path, { method: form ? "POST" : "GET", headers: h, body, redirect: "manual" });
    const set = r.headers.get("set-cookie");
    if (set) { const m = set.match(/lx_s=([^;]*)/); if (m) this.cookie = m[1] ? `lx_s=${m[1]}` : ""; }
    return { status: r.status, location: r.headers.get("location"), text: await r.text() };
  }
}

test("crash reports: received, cleaned, grouped, limited, and read by Lexi Core admins", async () => {
  try {
    await clock("2026-11-24T08:00:00Z");
    // what is refused
    assert.equal((await fetch(`${BASE}/v1/crash-reports/lexi-digital-scan`)).status, 405);
    assert.equal((await send(report(), "some-other-app")).status, 404);
    assert.equal((await send("{not json")).status, 400);
    assert.equal((await send({ ...report(), schema: "x" })).status, 400);
    assert.equal((await send({ ...report(), message: "x".repeat(20000) })).status, 413);
    // accepted: no licence or account needed, answers 202 so the app deletes its copy
    let r = await send(report({ secret_extra: "should not be kept", message: "cannot open C:\\Users\\dara\\Desktop\\file.tif for a@b.kh",
      param_names: ["id", "bad name!", "pages"], frames: [...report().frames, { module: "/home/dara/x.py", line: 3, function: "f" }] }));
    assert.equal(r.status, 202);
    const g1 = (await r.json()).group;
    let rows = await sql("SELECT * FROM crash_reports");
    assert.equal(rows.length, 1);
    const row = rows[0];
    assert.equal(row.install.length, 64);                                         // a hash, not the install id
    assert.notEqual(row.install, "ab".repeat(16));
    assert.match(row.message, /cannot open <path> for <email>/);                  // scrubbed again here
    assert.deepEqual(JSON.parse(row.param_names), ["id", "pages"]);
    assert.ok(!JSON.stringify(row).includes("should not be kept") && !JSON.stringify(row).includes("dara"));
    assert.equal(JSON.parse(row.frames).at(-1).module, null);                     // a path-like module is dropped
    // the same bug from a newer version, other line numbers → the same group
    r = await send(report({ app_version: "1.30.1", install_id: "cd".repeat(16),
      frames: [{ module: "lexi_engine/server.py", line: 131, function: "handle" }, { module: "lexi_engine/ops.py", line: 840, function: "ocr_page" }] }));
    assert.equal(r.status, 202);
    const plain = (await send(report())).status;                                  // and once more from the first PC
    assert.equal(plain, 202);
    let groups = await sql("SELECT * FROM crash_groups");
    assert.equal(groups.length, 2);                                               // the extra frame made the first one its own group
    const main = groups.find((g) => g.count === 2);
    assert.ok(main && main.first_version === "1.30.0" && main.last_version === "1.30.1" && main.place === "lexi_engine/ops.py ocr_page");
    assert.notEqual(main.fp.slice(0, 12), g1);
    // the Rust panic hook's shape (at_unix, a file:line module) is accepted too
    r = await send({ schema: "lexi-scan/crash@1", kind: "app", at_unix: 1795600000, app_version: "1.30.0", os: "macos", machine: "aarch64",
      exception: "rust panic", message: "index out of bounds", frames: [{ module: "lib.rs:512", line: null, function: null }] });
    assert.equal(r.status, 202);
    // 50 a day per PC (2 sent above + 48), then 429 (the app keeps the report and tries later); a new day is fine again
    for (let i = 0; i < 48; i++) assert.equal((await send(report({ exception: `E${i}` }))).status, 202);
    assert.equal((await send(report({ exception: "one too many" }))).status, 429);
    assert.equal((await send(report({ exception: "other PC", install_id: "ef".repeat(16) }))).status, 202);
    await clock("2026-11-25T08:00:00Z");
    assert.equal((await send(report({ exception: "next day" }))).status, 202);
    // keep only the last 20 reports of a group
    for (let i = 0; i < 25; i++) await send(report({ install_id: (i + 16).toString(16).padStart(2, "0").repeat(16) }));
    const kept = await sql("SELECT COUNT(*) AS n FROM crash_reports WHERE fp = ?", main.fp);
    assert.equal(kept[0].n, 20);
    assert.equal((await sql("SELECT count FROM crash_groups WHERE fp = ?", main.fp))[0].count, 27);

    // admin pages: Lexi Core admins only
    const admin = new Browser(), anon = new Browser();
    assert.equal((await anon.go("/setup?token=s3tup", { form: { email: "bora@lexicoretech.com", password: "a-long-admin-pass", name: "Bora" } })).status, 303);
    assert.equal((await anon.go("/admin/crashes")).location, "/login");
    await admin.go("/login", { form: { email: "bora@lexicoretech.com", password: "a-long-admin-pass" } });
    let p = await admin.go("/admin");
    assert.match(p.text, /href="\/admin\/crashes">Crash reports<\/a> · <b class="bad">\d+ not fixed/);
    p = await admin.go("/admin/crashes");
    assert.equal(p.status, 200);
    assert.match(p.text, /IndexError/);
    assert.match(p.text, /lexi_engine\/ops\.py ocr_page/);
    p = await admin.go(`/admin/crashes/${main.fp}`);
    assert.match(p.text, /27 reports/);
    assert.match(p.text, /<code>lexi_engine\/ops\.py<\/code>/);
    assert.ok(!p.text.includes("ab".repeat(16)));
    // mark fixed in 1.30.2: an old version reporting it again does not reopen it; 1.30.2 does ("came back")
    assert.equal((await admin.go(`/admin/crashes/${main.fp}`, { form: { action: "resolve", version: "not a version!" } })).status, 200);
    assert.equal((await admin.go(`/admin/crashes/${main.fp}`, { form: { action: "resolve", version: "1.30.2", note: "bounds check" } })).status, 303);
    assert.equal((await sql("SELECT status FROM crash_groups WHERE fp = ?", main.fp))[0].status, "resolved");
    assert.ok(!(await admin.go("/admin/crashes")).text.includes(`/admin/crashes/${main.fp}`));   // hidden from "not fixed"
    assert.ok((await admin.go("/admin/crashes?show=all")).text.includes(`/admin/crashes/${main.fp}`));
    await send(report({ install_id: "99".repeat(16) }));                         // 1.30.0, older than the fix
    assert.equal((await sql("SELECT status FROM crash_groups WHERE fp = ?", main.fp))[0].status, "resolved");
    await send(report({ app_version: "1.30.2", install_id: "98".repeat(16) }));
    assert.equal((await sql("SELECT status FROM crash_groups WHERE fp = ?", main.fp))[0].status, "reopened");
    assert.match((await admin.go(`/admin/crashes/${main.fp}`)).text, /came back/);
    assert.equal((await admin.go(`/admin/crashes/${main.fp}`, { form: { action: "resolve", version: "1.30.3" } })).status, 303);
    assert.equal((await admin.go(`/admin/crashes/${main.fp}`, { form: { action: "reopen" } })).status, 303);
    assert.equal((await sql("SELECT status FROM crash_groups WHERE fp = ?", main.fp))[0].status, "open");
    assert.equal((await admin.go("/admin/crashes/" + "0".repeat(32))).status, 404);
  } finally {
    srv.kill();
  }
});

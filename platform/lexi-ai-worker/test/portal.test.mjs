// End-to-end: the real Worker (src/index.js + src/portal.js) under dev-server.mjs, D1 = Node SQLite with schema.sql,
// stand-in Gemini + ABA PayWay. Run: npm test
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import crypto from "node:crypto";
import { canonical } from "../src/lib.js";
import { abaHash } from "../src/portal.js";

const keyFile = readFileSync(new URL("../../../engine/tests/licence_test_key.py", import.meta.url), "utf8");
const PRIV = keyFile.match(/TEST_PRIVATE = "([^"]+)"/)[1], PUB = keyFile.match(/TEST_PUBLIC = "([^"]+)"/)[1];
const b64u = (b64) => Buffer.from(b64, "base64").toString("base64url");
const signer = crypto.createPrivateKey({ key: { kty: "OKP", crv: "Ed25519", d: b64u(PRIV), x: b64u(PUB) }, format: "jwk" });
function licence(customer, { id = "LXL-2026-0001", pcs = 5, credits = 5000, expires = "2099-12-31", apps } = {}) {
  const doc = { lexi_licence: 1, id, issued: "2026-11-22", customer: { id: customer, name: customer.toUpperCase() },
    apps: apps ?? { "lexi-digital-scan": { plan: "pro", pcs, expires, features: ["*"], ai_credits_month: credits } } };
  doc.sig = crypto.sign(null, Buffer.from(canonical(doc)), signer).toString("base64");
  return doc;
}

const PORT = 18000 + Math.floor(Math.random() * 2000);
const BASE = `http://127.0.0.1:${PORT}`;
const srv = spawn("node", ["--no-warnings", "dev-server.mjs"], { cwd: new URL("..", import.meta.url),
  env: { ...process.env, PORT: String(PORT), LICENCE_PUBKEY: PUB, PORTAL_URL: BASE, SETUP_TOKEN: "s3tup" } });
await new Promise((ok) => srv.stdout.once("data", ok));

class Browser {   // a minimal cookie-keeping client that posts forms like a browser on the portal's origin
  constructor() { this.cookie = ""; }
  async go(path, { form, method, origin = BASE, json, headers = {} } = {}) {
    const h = { cookie: this.cookie, ...headers };
    let body;
    if (form) { body = new URLSearchParams(form).toString(); h["content-type"] = "application/x-www-form-urlencoded"; }
    if (json) { body = JSON.stringify(json); h["content-type"] = "application/json"; }
    if (origin && (form || method === "POST")) h.origin = origin;
    const r = await fetch(BASE + path, { method: method || (form || json ? "POST" : "GET"), headers: h, body, redirect: "manual" });
    const set = r.headers.get("set-cookie");
    if (set) { const m = set.match(/lx_s=([^;]*)/); if (m) this.cookie = m[1] ? `lx_s=${m[1]}` : ""; }
    return { status: r.status, location: r.headers.get("location"), text: await r.text(), headers: r.headers };
  }
}
const sql = async (q, ...args) => (await fetch(`${BASE}/_test/sql`, { method: "POST", body: JSON.stringify({ sql: q, args }) })).json();
const post = async (p, j) => (await fetch(BASE + p, { method: "POST", body: JSON.stringify(j) })).json();

test("portal: setup, admin, licences, customers, AI usage, ABA top-up, security", async (t) => {
  const admin = new Browser(), cust = new Browser(), anon = new Browser();
  try {
    // first admin only with the setup token, only once
    assert.equal((await anon.go("/setup?token=wrong")).status, 404);
    assert.equal((await anon.go("/setup?token=s3tup", { form: { email: "bora@lexicoretech.com", password: "a-long-admin-pass", name: "Bora" } })).status, 303);
    assert.equal((await anon.go("/setup?token=s3tup")).status, 404);
    // CSRF: a POST from another origin (or none) is refused
    assert.equal((await anon.go("/login", { form: { email: "x", password: "y" }, origin: "https://evil.example" })).status, 403);
    assert.equal((await anon.go("/admin")).location, "/login");
    // wrong password ×5 → locked even with the right one
    const lockMe = new Browser();
    let r = await admin.go("/login", { form: { email: "bora@lexicoretech.com", password: "a-long-admin-pass" } });
    assert.equal(r.location, "/admin");
    assert.match(r.headers.get("set-cookie"), /HttpOnly; Secure; SameSite=Lax/);
    const tok = admin.cookie.split("=")[1];
    assert.equal((await sql("SELECT COUNT(*) AS n FROM sessions WHERE token_hash = ?", tok))[0].n, 0, "only the token's hash is stored");

    // customer + licence: forged and wrong-customer files are refused
    assert.equal((await admin.go("/admin", { form: { id: "mot", name: "Ministry of Public Works and Transport" } })).location, "/admin/c/mot");
    const good = licence("mot");
    const forged = { ...good, apps: { "lexi-digital-scan": { ...good.apps["lexi-digital-scan"], pcs: 500 } } };
    assert.match((await admin.go("/admin/c/mot/licence", { form: { doc: JSON.stringify(forged) } })).text, /Not a licence signed with the Lexi Core key/);
    assert.match((await admin.go("/admin/c/mot/licence", { form: { doc: JSON.stringify(licence("other", { id: "LXL-X" })) } })).text, /is for customer &quot;other&quot;/);
    assert.match((await admin.go("/admin/c/mot/licence", { form: { doc: JSON.stringify(good) } })).text, /Licence LXL-2026-0001 saved/);
    assert.match((await admin.go("/admin/c/mot/user", { form: { email: "lib@mpwt.gov.kh", name: "Dara", password: "library-pass-1" } })).text, /Account created/);
    // a second customer, to check isolation
    await admin.go("/admin", { form: { id: "uni", name: "University" } });
    await admin.go("/admin/c/uni/licence", { form: { doc: JSON.stringify(licence("uni", { id: "LXL-UNI" })) } });

    for (let i = 0; i < 5; i++) await lockMe.go("/login", { form: { email: "lib@mpwt.gov.kh", password: "nope" } });
    assert.match((await lockMe.go("/login", { form: { email: "lib@mpwt.gov.kh", password: "library-pass-1" } })).text, /Too many attempts/);
    await sql("UPDATE users SET locked_until = NULL WHERE email = ?", "lib@mpwt.gov.kh");

    // the customer: licence, PCs, credits (5,000 × 5 PCs), download; no admin; no other customer's licence
    assert.equal((await cust.go("/login", { form: { email: "LIB@mpwt.gov.kh", password: "library-pass-1" } })).location, "/");
    r = await cust.go("/");
    assert.match(r.text, /Ministry of Public Works and Transport/);
    assert.match(r.text, /5 PCs · until 2099-12-31/);
    assert.match(r.text, /25,000 AI credits/);
    const dl = await cust.go("/licence/LXL-2026-0001.lexilic");
    assert.deepEqual(JSON.parse(dl.text), good);
    assert.match(dl.headers.get("content-disposition"), /LXL-2026-0001\.lexilic/);
    assert.equal((await cust.go("/licence/LXL-UNI.lexilic")).status, 404);
    assert.equal((await cust.go("/admin")).status, 403);
    assert.match((await cust.go("/?lang=km")).headers.get("set-cookie") ?? "", /lx_lang=km/);

    // AI calls through the same Worker show up as usage, credits and Gemini cost (+50 %)
    const auth = { authorization: "Lexi-Licence " + Buffer.from(JSON.stringify(good)).toString("base64"), "content-type": "application/json" };
    for (let i = 0; i < 3; i++) {
      const g = await fetch(`${BASE}/v1/generate`, { method: "POST", headers: auth, body: JSON.stringify({ app: "lexi-digital-scan", task: "summary", tier: "quality",
        parts: [{ text: "Summarise this scanned book. " + "x".repeat(20000) }], json: true }) });
      assert.equal(g.status, 200);
    }
    const used = (await sql("SELECT SUM(credits) AS c FROM calls"))[0].c;
    r = await cust.go("/");
    assert.match(r.text, new RegExp(`${Math.floor(25000 - used).toLocaleString("en-US")} AI credits`));
    assert.match(r.text, /AI use by month/);
    r = await admin.go("/admin");
    assert.match(r.text, /margin (49|50|51) %/, "credits are exactly Gemini cost + 50 %");

    // ABA top-up: the form posted to PayWay carries a correct hash; nothing is credited until Check Transaction says APPROVED
    r = await cust.go("/buy", { form: { app: "lexi-digital-scan" } });
    const fields = Object.fromEntries([...r.text.matchAll(/name="([^"]+)" value="([^"]*)"/g)].map((m) => [m[1], m[2].replace(/&amp;/g, "&")]));
    assert.equal(fields.amount, "15.00");
    assert.equal(fields.hash, await abaHash("aba-test-key", fields.req_time, fields.merchant_id, fields.tran_id, fields.amount, "", "", "", "", "", "", fields.email,
      "", "purchase", "", fields.return_url, "", fields.continue_success_url, "", fields.currency));
    assert.match(r.text, new RegExp(`action="${BASE}/aba/api/payment-gateway/v1/payments/purchase"`));
    await fetch(`${BASE}/aba/api/payment-gateway/v1/payments/purchase`, { method: "POST", body: new URLSearchParams(fields) });
    const tran = fields.tran_id;
    assert.match((await cust.go(`/payment/${tran}`)).text, /Waiting for ABA to confirm/);
    // a forged "paid" callback changes nothing: ABA still says PENDING
    await fetch(`${BASE}/aba/pushback`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ tran_id: tran, status: "0" }) });
    assert.equal((await sql("SELECT COUNT(*) AS n FROM topups WHERE payment_ref = ?", "ABA-" + tran))[0].n, 0);
    // approved but for the wrong amount → not credited
    await post("/_test/aba/pay", { tran_id: tran, amount: 1 });
    await fetch(`${BASE}/aba/pushback`, { method: "POST", body: JSON.stringify({ tran_id: tran }) });
    assert.equal((await sql("SELECT status FROM payments WHERE tran_id = ?", tran))[0].status, "pending");
    // approved for $15 → credited once, however many callbacks come
    await post("/_test/aba/pay", { tran_id: tran });
    for (let i = 0; i < 3; i++) await fetch(`${BASE}/aba/pushback`, { method: "POST", body: JSON.stringify({ tran_id: tran }) });
    assert.match((await cust.go(`/payment/${tran}`)).text, /Payment received/);
    assert.equal((await sql("SELECT COUNT(*) AS n, SUM(credits) AS c FROM topups WHERE payment_ref = ?", "ABA-" + tran))[0].c, 10000);
    assert.match((await cust.go("/")).text, /top-up: 10,000/);
    // a declined payment fails
    r = await cust.go("/buy", { form: { app: "lexi-digital-scan" } });
    const t2 = r.text.match(/name="tran_id" value="([^"]+)"/)[1];
    await fetch(`${BASE}/aba/api/payment-gateway/v1/payments/purchase`, { method: "POST", body: new URLSearchParams({ tran_id: t2, amount: "15.00" }) });
    await post("/_test/aba/pay", { tran_id: t2, code: 3, status: "DECLINED" });
    assert.match((await cust.go(`/payment/${t2}`)).text, /Failed/);

    // admin: manual top-up, revoke → the AI service refuses the licence at once
    assert.match((await admin.go("/admin/c/mot/topup", { form: { app: "lexi-digital-scan", credits: "5000", ref: "INV-42" } })).text, /5,000 credits added/);
    assert.match((await admin.go("/admin/c/mot/revoke", { form: { id: "LXL-2026-0001", reason: "test" } })).text, /revoked/);
    const g = await fetch(`${BASE}/v1/generate`, { method: "POST", headers: auth, body: JSON.stringify({ app: "lexi-digital-scan", task: "summary", tier: "quality", parts: [{ text: "x" }] }) });
    assert.equal(g.status, 403);
    // escaping: a customer name with markup is shown as text
    await admin.go("/admin", { form: { id: "xss", name: "<script>alert(1)</script>" } });
    assert.doesNotMatch((await admin.go("/admin")).text, /<script>alert/);
    // logout ends the session
    await cust.go("/logout", { method: "POST" });
    assert.equal((await cust.go("/")).location, "/login");
  } finally {
    srv.kill();
  }
});

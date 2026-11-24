// End-to-end: Pro by subscription — self-service account, ABA subscription (saved token), sign in from the app
// (seats), licences signed by the ONLINE key that the root key certified, daily renewal + declines, cancel, yearly,
// sign a PC out. The real Worker under dev-server.mjs; stand-in ABA. Run: npm test
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import crypto from "node:crypto";
import { canonical, verifyLicence } from "../src/lib.js";
import { abaHash } from "../src/portal.js";
import { addMonths } from "../src/account.js";

const keyFile = readFileSync(new URL("../../../engine/tests/licence_test_key.py", import.meta.url), "utf8");
const PRIV = keyFile.match(/TEST_PRIVATE = "([^"]+)"/)[1], PUB = keyFile.match(/TEST_PUBLIC = "([^"]+)"/)[1];
const b64u = (b64) => Buffer.from(b64, "base64").toString("base64url");
const root = crypto.createPrivateKey({ key: { kty: "OKP", crv: "Ed25519", d: b64u(PRIV), x: b64u(PUB) }, format: "jwk" });
const sign = (key, doc) => { const { sig, ...body } = doc; return crypto.sign(null, Buffer.from(canonical(body)), key).toString("base64"); };
const day = (d) => d.toISOString().slice(0, 10);
const TODAY = day(new Date());

// the online key + its certificate (what scripts/issue-licence.py --signer makes)
export function makeSigner({ days = 120, maxDays = 40, apps = ["lexi-digital-scan", "lexi-digital-scan-3d"], by = root } = {}) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
  const cert = { lexi_signer: 1, id: "LXS-TEST", pub: publicKey.export({ format: "der", type: "spki" }).subarray(-32).toString("base64"),
                 issued: TODAY, expires: day(new Date(Date.now() + days * 86400000)), max_days: maxDays, apps };
  cert.sig = sign(by, cert);
  return { cert, key: privateKey, seed: privateKey.export({ format: "der", type: "pkcs8" }).subarray(-32).toString("base64") };
}
const S = makeSigner();

const PORT = 20000 + Math.floor(Math.random() * 2000);
const BASE = `http://127.0.0.1:${PORT}`;
const srv = spawn("node", ["--no-warnings", "dev-server.mjs"], { cwd: new URL("..", import.meta.url),
  env: { ...process.env, PORT: String(PORT), LICENCE_PUBKEY: PUB, PORTAL_URL: BASE, SETUP_TOKEN: "s3tup",
         SIGNER_CERT: JSON.stringify(S.cert), SIGNER_KEY: S.seed } });
await new Promise((ok) => srv.stdout.once("data", ok));

class Browser {
  constructor() { this.cookie = ""; }
  async go(path, { form, method } = {}) {
    const h = { cookie: this.cookie };
    let body;
    if (form) { body = new URLSearchParams(form).toString(); h["content-type"] = "application/x-www-form-urlencoded"; h.origin = BASE; }
    const r = await fetch(BASE + path, { method: method || (form ? "POST" : "GET"), headers: h, body, redirect: "manual" });
    const set = r.headers.get("set-cookie");
    if (set) { const m = set.match(/lx_s=([^;]*)/); if (m) this.cookie = m[1] ? `lx_s=${m[1]}` : ""; }
    return { status: r.status, location: r.headers.get("location"), text: await r.text() };
  }
}
const post = async (path, body, headers = {}) => {
  const r = await fetch(BASE + path, { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify(body) });
  return { status: r.status, body: await r.json().catch(() => ({})) };
};
const sql = async (q, ...args) => (await post("/_test/sql", { sql: q, args })).body;
const hidden = (html) => Object.fromEntries([...html.matchAll(/name="([^"]+)" value="([^"]*)"/g)].map((m) => [m[1], m[2].replace(/&amp;/g, "&").replace(/&quot;/g, '"')]));
const signin = (install, extra = {}) => post("/v1/account/signin", { email: "it@school.edu.kh", password: "correct horse 9", app: "lexi-digital-scan",
                                                                       install, name: `PC ${install.slice(-1)}`, ...extra });
const lic64 = (doc) => Buffer.from(JSON.stringify(doc)).toString("base64");
async function pay(b, path, form) {
  const r = await b.go(path, { form });
  const f = hidden(r.text);
  await fetch(`${BASE}/aba/api/payment-gateway/v1/payments/purchase`, { method: "POST", body: new URLSearchParams(f) });   // "the customer pays"
  await post("/_test/aba/pay", { tran_id: f.tran_id });
  return { f, page: await b.go(`/payment/${f.tran_id}`) };
}

test("Pro by subscription: account, ABA saved token, seats, online-signed licences, renewals, sign-out", async (t) => {
  const b = new Browser();
  await t.test("self-service account (no admin), Free needs none", async () => {
    let r = await b.go("/signup", { form: { name: "Hun Sen Library School", email: "IT@school.edu.kh", password: "short" } });
    assert.match(r.text, /at least 10 characters/);
    r = await b.go("/signup", { form: { name: "Hun Sen Library School", email: "IT@school.edu.kh", password: "correct horse 9" } });
    assert.equal(r.location, "/");
    r = await b.go("/");
    assert.match(r.text, /Subscribe with ABA/);
    assert.match(r.text, /Confirm your email/);
    // subscribing needs a confirmed email; the confirm link came by email
    assert.match((await b.go("/subscribe", { form: { app: "lexi-digital-scan", pcs: "1", billing: "month" } })).text, /Confirm your email first/);
    const mail = (await post("/_test/mail", {})).body.find((m) => m.kind === "verify" && m.to === "it@school.edu.kh");
    await b.go(new URL(mail.text.match(/https?:\S+verify\?token=\w+/)[0]).pathname + "?" + mail.text.match(/token=\w+/)[0]);
    assert.doesNotMatch((await b.go("/")).text, /Confirm your email/);
    assert.match((await b.go("/signup", { form: { name: "x", email: "it@school.edu.kh", password: "0123456789ab" } })).text, /already has an account/);
  });

  await t.test("no subscription yet: the app is told where to subscribe", async () => {
    const r = await signin("install-aaaa-1");
    assert.equal(r.status, 402);
    assert.match(r.body.error, /no paid Pro subscription/);
    assert.equal((await signin("install-aaaa-1", { password: "wrong password" })).status, 401);
  });

  let ctid;
  await t.test("monthly subscription: ABA links the account (CITR_FIX 1M), Pro starts only when ABA confirms", async () => {
    const { f, page } = await pay(b, "/subscribe", { app: "lexi-digital-scan", pcs: "2", billing: "month" });
    assert.equal(f.token_flag, "CITR_FIX");
    assert.equal(f.frequency, "1M");
    assert.equal(f.amount, "40.00");
    ctid = f.ctid;
    // the hash follows the Subscription API order
    assert.equal(f.hash, await abaHash("aba-test-key", f.req_time, f.merchant_id, f.tran_id, f.amount, "", "", "", "", f.email, "", "purchase",
      "", f.return_url, "", f.continue_success_url, "", "USD", "", "", "", "", "", "", "CITR_FIX", "1M"));
    assert.match(page.text, /Pro is on/);
    const [sub] = await sql("SELECT * FROM subscriptions WHERE ctid = ?", ctid);
    assert.equal(sub.status, "active");
    assert.equal(sub.pcs, 2);
    assert.equal(sub.paid_until, addMonths(TODAY, 1));
    // the success page twice / the callback again: still one month
    await b.go(`/payment/${f.tran_id}`);
    await post("/aba/pushback", { tran_id: f.tran_id });
    assert.equal((await sql("SELECT paid_until FROM subscriptions WHERE ctid = ?", ctid))[0].paid_until, addMonths(TODAY, 1));
  });

  await t.test("ABA's token callback saves the ABA account; an unsigned callback cannot replace it", async () => {
    await post("/aba/cof", { request_id: "r1", payment_credential: { ctid, pwt: "PWT-GOOD", status: 1, type: "ABA ACCOUNT", source_of_fund: "***4417" } });
    assert.equal((await sql("SELECT pwt, card FROM subscriptions WHERE ctid = ?", ctid))[0].pwt, "PWT-GOOD");
    await post("/aba/cof", { payment_credential: { ctid, pwt: "PWT-EVIL", status: 1 } });
    assert.equal((await sql("SELECT pwt FROM subscriptions WHERE ctid = ?", ctid))[0].pwt, "PWT-GOOD");
    const raw = JSON.stringify({ payment_credential: { ctid, pwt: "PWT-NEW", status: 1, type: "Visa", source_of_fund: "***1111" } });
    await fetch(`${BASE}/aba/cof`, { method: "POST", body: raw, headers: { "content-type": "application/json", "x-payway-hmac-sha512": await abaHash("aba-test-key", raw) } });
    assert.equal((await sql("SELECT pwt FROM subscriptions WHERE ctid = ?", ctid))[0].pwt, "PWT-NEW");
    assert.match((await b.go("/")).text, /renews automatically \(Visa \*\*\*1111\)/);
  });

  let tokA, licA, tokB, licB;
  await t.test("sign in from the app: a short licence bound to the PC, signed by the online key; 2 PCs = 2 seats", async () => {
    let r = await signin("install-aaaa-1");
    assert.equal(r.status, 200, JSON.stringify(r.body));
    ({ token: tokA, licence: licA } = r.body);
    assert.equal(licA.install, "install-aaaa-1");
    assert.equal(licA.account, "it@school.edu.kh");
    assert.deepEqual(licA.signer, S.cert);
    const e = licA.apps["lexi-digital-scan"];
    assert.equal(e.pcs, 2);
    assert.equal(e.ai_credits_month, 5000);
    assert.ok(e.expires <= addMonths(TODAY, 1) && e.expires <= day(new Date(Date.now() + 35 * 86400000)));
    assert.equal(await verifyLicence(licA, PUB), true);
    assert.equal(await verifyLicence({ ...licA, apps: { "lexi-digital-scan": { ...e, pcs: 50 } } }, PUB), false);
    assert.deepEqual(r.body.seats, { used: 1, pcs: 2 });
    r = await signin("install-bbbb-2");
    ({ token: tokB, licence: licB } = r.body);
    assert.deepEqual(r.body.seats, { used: 2, pcs: 2 });
    r = await signin("install-cccc-3");
    assert.equal(r.status, 409);
    assert.match(r.body.error, /all 2 PCs .* are in use \(PC [12], PC [12]\)/);
    r = await signin("install-aaaa-1");                    // signing in again on the same PC takes no new seat
    assert.equal(r.status, 200);
    assert.deepEqual(r.body.seats, { used: 2, pcs: 2 });
    tokA = r.body.token;
    // a Lexi Hub needs every seat
    assert.match((await signin("install-hub-9", { kind: "hub" })).body.error, /Lexi Hub uses all 2 PCs/);
  });

  await t.test("the online key can only make SHORT licences, and only while its certificate is valid", async () => {
    const forge = (doc, key = S.key) => ({ ...doc, sig: sign(key, doc) });
    const base = { ...licA };
    delete base.sig;
    const long = forge({ ...base, apps: { "lexi-digital-scan": { ...base.apps["lexi-digital-scan"], expires: "2099-12-31" } } });
    assert.equal(await verifyLicence(long, PUB), false);
    const backdated = forge({ ...base, issued: "2030-01-01", apps: { "lexi-digital-scan": { ...base.apps["lexi-digital-scan"], expires: "2030-01-20" } } });
    assert.equal(await verifyLicence(backdated, PUB), false);                       // issued after the certificate ends
    const otherApp = forge({ ...base, apps: { "lexi-ereader": base.apps["lexi-digital-scan"] } });
    assert.equal(await verifyLicence(otherApp, PUB), false);
    const fake = makeSigner({ by: crypto.generateKeyPairSync("ed25519").privateKey });  // a certificate the root key never signed
    assert.equal(await verifyLicence(forge({ ...base, signer: fake.cert }, fake.key), PUB), false);
    assert.equal(await verifyLicence(forge(base), PUB), true);
  });

  await t.test("AI with a subscription licence: included credits = per PC × PCs; a signed-out PC stops at once", async () => {
    let r = await fetch(`${BASE}/v1/credits?app=lexi-digital-scan`, { headers: { authorization: "Lexi-Licence " + lic64(licB) } });
    assert.equal((await r.json()).included, 10000);
    // B is signed out in the portal → its seat is free, its AI and its refresh stop
    const [dev] = await sql("SELECT id FROM devices WHERE install = 'install-bbbb-2'");
    await b.go("/device/signout", { form: { id: dev.id } });
    r = await fetch(`${BASE}/v1/credits?app=lexi-digital-scan`, { headers: { authorization: "Lexi-Licence " + lic64(licB) } });
    assert.equal(r.status, 403);
    assert.equal((await post("/v1/account/refresh", { app: "lexi-digital-scan", install: "install-bbbb-2" }, { authorization: "Device " + tokB })).status, 401);
    assert.equal((await signin("install-cccc-3")).status, 200);
    // a token only works for its own PC
    assert.equal((await post("/v1/account/refresh", { app: "lexi-digital-scan", install: "install-zzzz-0" }, { authorization: "Device " + tokA })).status, 401);
    assert.equal((await post("/v1/account/refresh", { app: "lexi-digital-scan", install: "install-aaaa-1" }, { authorization: "Device " + tokA })).status, 200);
  });

  await t.test("daily renewal charges the saved token once (MITR_FIX); 3 declines → lapsed → refresh says pay", async () => {
    const [sub] = await sql("SELECT * FROM subscriptions WHERE ctid = ?", ctid);
    await post("/_test/clock", { iso: sub.paid_until + "T02:00:00Z" });
    let out = (await post("/_test/cron", {})).body;
    assert.deepEqual(out.map((x) => x.paid), [true]);
    const charges = (await post("/_test/aba/charges", {})).body;
    assert.equal(charges.at(-1).token_flag, "MITR_FIX");
    assert.equal(charges.at(-1).pwt, "PWT-NEW");
    assert.equal(charges.at(-1).amount, 40);
    let [after] = await sql("SELECT * FROM subscriptions WHERE ctid = ?", ctid);
    assert.equal(after.paid_until, addMonths(sub.paid_until, 1));
    assert.equal((await post("/_test/cron", {})).body.length, 0);                    // the same day again: nothing
    // next month the bank declines three days running
    await post("/_test/aba/decline", { ctid });
    for (let i = 0; i < 3; i++) {
      await post("/_test/clock", { iso: day(new Date(Date.parse(after.paid_until) + (i - 1) * 86400000)) + "T02:00:00Z" });
      out = (await post("/_test/cron", {})).body;
      assert.equal(out[0].paid, false);
    }
    [after] = await sql("SELECT * FROM subscriptions WHERE ctid = ?", ctid);
    assert.equal(after.status, "lapsed");
    const failMails = (await post("/_test/mail", {})).body.filter((m) => m.kind === "payment-failed");
    assert.equal(failMails.length, 3);
    assert.match(failMails[0].text, /try again tomorrow/);
    assert.match(failMails[2].text, /will not be tried again/);
    assert.ok((await post("/_test/mail", {})).body.some((m) => m.kind === "receipt" && /Pro \(2 PCs\)/.test(m.text)));
    assert.equal((await sql("SELECT COUNT(*) AS n FROM payments WHERE sub_id = ? AND status = 'failed'", after.id))[0].n, 3);
    await post("/_test/clock", { iso: day(new Date(Date.parse(after.paid_until) + 2 * 86400000)) + "T02:00:00Z" });
    const r = await post("/v1/account/refresh", { app: "lexi-digital-scan", install: "install-aaaa-1" }, { authorization: "Device " + tokA });
    assert.equal(r.status, 402);
    assert.match(r.body.error, /payment did not go through/);
    assert.equal((await post("/_test/cron", {})).body.length, 0);                    // lapsed: never charged again
    await post("/_test/clock", { iso: null });
  });

  await t.test("cancel = no more charges, Pro until the paid date; yearly = one payment, no saved token", async () => {
    await sql("UPDATE subscriptions SET status='active', retries=0, paid_until=? WHERE ctid=?", addMonths(TODAY, 1), ctid);
    await b.go("/subscription/cancel", { form: { app: "lexi-digital-scan" } });
    assert.equal((await sql("SELECT status FROM subscriptions WHERE ctid=?", ctid))[0].status, "cancelled");
    assert.match((await b.go("/")).text, /cancelled — ends then/);
    await post("/_test/clock", { iso: addMonths(TODAY, 1) + "T02:00:00Z" });
    assert.equal((await post("/_test/cron", {})).body.length, 0);
    await post("/_test/clock", { iso: null });
    assert.equal((await signin("install-aaaa-1")).status, 200);                      // still paid: still Pro
    await b.go("/subscription/resume", { form: { app: "lexi-digital-scan" } });
    assert.equal((await sql("SELECT status FROM subscriptions WHERE ctid=?", ctid))[0].status, "active");

    const { f } = await pay(b, "/subscribe", { app: "lexi-digital-scan-3d", pcs: "1", billing: "year" });
    assert.equal(f.token_flag, undefined);
    assert.equal(f.amount, "240.00");
    const [y] = await sql("SELECT * FROM subscriptions WHERE app = 'lexi-digital-scan-3d'");
    assert.equal(y.billing, "year");
    assert.equal(y.paid_until, addMonths(TODAY, 12));
  });

  await t.test("PCs mid-period: more = pay the days left now, seats at once; fewer = from the next payment, refused while signed in", async () => {
    // a known period: paid until 15 Jan, today 25 Dec → 21 of 31 days left; A and C are signed in
    await sql("UPDATE subscriptions SET paid_until='2027-01-15', pcs=2, pcs_next=NULL, status='active', retries=0, last_try=NULL WHERE ctid=?", ctid);
    await post("/_test/aba/decline", { ctid, off: true });
    const at = async (iso) => {                                                      // moving the clock ends the portal session
      await post("/_test/clock", { iso });
      await b.go("/login", { form: { email: "it@school.edu.kh", password: "correct horse 9" } });
    };
    await at("2026-12-25T02:00:00Z");
    assert.match((await b.go("/")).text, /Change PCs/);
    assert.equal((await signin("install-dddd-4")).status, 409);
    const { f, page } = await pay(b, "/subscription/pcs", { app: "lexi-digital-scan", pcs: "3" });
    assert.equal(f.amount, "13.55");                                                 // 1 PC × $20 × 21/31
    assert.equal(f.token_flag, undefined);                                           // a one-off payment; the saved token stays for renewals
    assert.match(page.text, /extra PCs can sign in now/);
    let [s1] = await sql("SELECT * FROM subscriptions WHERE ctid=?", ctid);
    assert.equal(s1.pcs, 3);
    assert.equal(s1.paid_until, "2027-01-15");                                       // the paid date does not move
    await b.go(`/payment/${f.tran_id}`);
    await post("/aba/pushback", { tran_id: f.tran_id });
    assert.equal((await sql("SELECT pcs FROM subscriptions WHERE ctid=?", ctid))[0].pcs, 3);   // applied once
    const r = await signin("install-dddd-4");
    assert.equal(r.status, 200);
    assert.deepEqual(r.body.seats, { used: 3, pcs: 3 });
    assert.ok((await post("/_test/mail", {})).body.some((m) => m.kind === "receipt" && /3 PCs until 2027-01-15/.test(m.text)));
    assert.match((await b.go("/")).text, /2 → 3 PCs · rest of the period/);

    // fewer: refused while 3 PCs are signed in; after signing one out it waits for the renewal
    assert.match((await b.go("/subscription/pcs", { form: { app: "lexi-digital-scan", pcs: "2" } })).text, /3 PCs are signed in/);
    const [d4] = await sql("SELECT id FROM devices WHERE install = 'install-dddd-4'");
    await b.go("/device/signout", { form: { id: d4.id } });
    assert.equal((await b.go("/subscription/pcs", { form: { app: "lexi-digital-scan", pcs: "2" } })).location, "/?pcs=later");
    [s1] = await sql("SELECT * FROM subscriptions WHERE ctid=?", ctid);
    assert.deepEqual([s1.pcs, s1.pcs_next], [3, 2]);
    assert.match((await b.go("/?pcs=later")).text, /starts with the next payment[\s\S]*from the next payment: 2 PCs/);
    await at("2027-01-15T02:00:00Z");
    assert.deepEqual((await post("/_test/cron", {})).body.map((x) => x.paid), [true]);
    assert.equal((await post("/_test/aba/charges", {})).body.at(-1).amount, 40);   // the renewal is for 2 PCs
    [s1] = await sql("SELECT * FROM subscriptions WHERE ctid=?", ctid);
    assert.deepEqual([s1.pcs, s1.pcs_next, s1.paid_until], [2, null, "2027-02-15"]);

    // the last day of the period: under $1 → added at once, no payment
    await at("2027-02-14T02:00:00Z");
    const n = (await sql("SELECT COUNT(*) AS n FROM payments WHERE sub_id=?", s1.id))[0].n;
    assert.equal((await b.go("/subscription/pcs", { form: { app: "lexi-digital-scan", pcs: "3" } })).location, "/?pcs=now");
    assert.equal((await sql("SELECT pcs FROM subscriptions WHERE ctid=?", ctid))[0].pcs, 3);
    assert.equal((await sql("SELECT COUNT(*) AS n FROM payments WHERE sub_id=?", s1.id))[0].n, n);
    await at(null);
  });

  await t.test("admin sets an invoiced subscription by hand and sees the certificate", async () => {
    const a = new Browser();
    await a.go("/setup?token=s3tup", { form: { email: "admin@lexicoretech.com", password: "lexicore-admin-pass" } });
    await a.go("/login", { form: { email: "admin@lexicoretech.com", password: "lexicore-admin-pass" } });
    assert.match((await a.go("/admin")).text, /Online signing certificate LXS-TEST until/);
    await a.go("/admin", { form: { id: "mot", name: "Ministry of Transport" } });
    const r = await a.go("/admin/c/mot/sub", { form: { app: "lexi-digital-scan", pcs: "5", billing: "year", status: "active", paid_until: "2027-11-30", note: "INV-2026-014" } });
    assert.match(r.text, /5 PCs, active until 2027-11-30/);
    assert.match(r.text, /INV-2026-014/);
  });
  srv.kill();
});

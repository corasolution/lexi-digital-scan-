// Account email: confirm the address, forgotten password (no account probing, rate limit, one use, 1 hour),
// admin invitations, receipts and failed-payment notices. The real Worker under dev-server.mjs; mail goes to a test mailbox.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";

const PORT = 22000 + Math.floor(Math.random() * 2000);
const BASE = `http://127.0.0.1:${PORT}`;
const srv = spawn("node", ["--no-warnings", "dev-server.mjs"], { cwd: new URL("..", import.meta.url),
  env: { ...process.env, PORT: String(PORT), LICENCE_PUBKEY: "AAAA", PORTAL_URL: BASE, SETUP_TOKEN: "s3tup" } });
await new Promise((ok) => srv.stdout.once("data", ok));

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
const post = async (path, body) => (await fetch(BASE + path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) })).json();
const mails = () => post("/_test/mail", {});
const sql = (q, ...args) => post("/_test/sql", { sql: q, args });
const linkIn = (m) => { const u = new URL(m.text.match(/https?:\/\/\S+/)[0]); return u.pathname + u.search; };

test("account email: confirm, forgot password, invite, receipts", async (t) => {
  const b = new Browser();
  await t.test("signup sends a bilingual confirm link that works once", async () => {
    await b.go("/signup", { form: { name: "Battambang Library", email: "lib@btb.edu.kh", password: "first-password-1" } });
    const m = (await mails()).filter((x) => x.to === "lib@btb.edu.kh" && x.kind === "verify");
    assert.equal(m.length, 1);
    assert.match(m[0].subject, /Confirm your email/);
    assert.match(m[0].text, /បញ្ជាក់/);                                   // Khmer too
    assert.match(m[0].html, /Confirm my email/);
    const stored = await sql("SELECT token_hash FROM email_tokens WHERE kind='verify'");
    assert.ok(!m[0].text.includes(stored[0].token_hash));                    // only the hash is stored
    assert.match((await b.go(linkIn(m[0]))).text, /your email is confirmed/);
    assert.match((await b.go(linkIn(m[0]))).text, /expired or was already used/);
    assert.ok((await sql("SELECT email_verified FROM users WHERE email='lib@btb.edu.kh'"))[0].email_verified);
  });

  await t.test("forgot password: same answer for unknown emails, 3 links an hour, one use, old sessions end", async () => {
    const anon = new Browser();
    const before = (await mails()).length;
    assert.match((await anon.go("/forgot", { form: { email: "nobody@nowhere.kh" } })).text, /If an account uses this email/);
    assert.equal((await mails()).length, before);                            // nothing sent, nothing revealed
    for (let i = 0; i < 4; i++) assert.match((await anon.go("/forgot", { form: { email: "LIB@btb.edu.kh" } })).text, /If an account uses this email/);
    const resets = (await mails()).filter((x) => x.kind === "reset");
    assert.equal(resets.length, 3);                                          // the 4th was not sent
    const link = linkIn(resets.at(-1));
    assert.match((await anon.go(link)).text, /Choose a new password/);
    assert.match((await anon.go(link, { form: { password: "short" } })).text, /At least 10 characters/);
    assert.match((await anon.go(link, { form: { password: "second-password-2" } })).text, /new password is saved/);
    assert.match((await anon.go(link)).text, /expired or was already used/);
    assert.match((await anon.go(linkIn(resets[0]))).text, /expired or was already used/);   // older links die too
    assert.equal((await b.go("/")).location, "/login");                      // the signed-in browser was signed out
    assert.match((await b.go("/login", { form: { email: "lib@btb.edu.kh", password: "first-password-1" } })).text, /Wrong email or password/);
    assert.equal((await b.go("/login", { form: { email: "lib@btb.edu.kh", password: "second-password-2" } })).location, "/");
    // a reset link lasts 1 hour
    await post("/_test/clock", { iso: new Date(Date.now() + 2 * 3600e3).toISOString() });
    await sql("DELETE FROM email_tokens WHERE kind='reset'");
    await post("/_test/clock", { iso: null });
    await anon.go("/forgot", { form: { email: "lib@btb.edu.kh" } });
    const fresh = (await mails()).filter((x) => x.kind === "reset").at(-1);
    await post("/_test/clock", { iso: new Date(Date.now() + 61 * 60e3).toISOString() });
    assert.match((await anon.go(linkIn(fresh))).text, /expired or was already used/);
    await post("/_test/clock", { iso: null });
  });

  await t.test("admin invites a user by email (no password over Telegram); reset link from the admin page", async () => {
    const a = new Browser();
    await a.go("/setup?token=s3tup", { form: { email: "admin@lexicoretech.com", password: "lexicore-admin-pass" } });
    await a.go("/login", { form: { email: "admin@lexicoretech.com", password: "lexicore-admin-pass" } });
    await a.go("/admin", { form: { id: "mot", name: "Ministry of Transport" } });
    const r = await a.go("/admin/c/mot/user", { form: { email: "dara@mpwt.gov.kh", name: "Dara" } });
    assert.match(r.text, /emailed a link to choose their password/);
    const inv = (await mails()).find((x) => x.kind === "invite" && x.to === "dara@mpwt.gov.kh");
    assert.match(inv.text, /7 days/);
    const d = new Browser();
    assert.match((await d.go(linkIn(inv), { form: { password: "dara-password-01" } })).text, /new password is saved/);
    assert.equal((await d.go("/login", { form: { email: "dara@mpwt.gov.kh", password: "dara-password-01" } })).location, "/");
    assert.match((await a.go("/admin/c/mot")).text, /confirmed/);
    const [u] = await sql("SELECT id FROM users WHERE email='dara@mpwt.gov.kh'");
    assert.match((await a.go("/admin/c/mot/reset-link", { form: { id: u.id } })).text, /was emailed to dara@mpwt.gov.kh/);
  });

  await t.test("a top-up sends a receipt to confirmed users", async () => {
    await sql("INSERT INTO licences(id, customer, doc, issued) VALUES('L1', (SELECT customer FROM users WHERE email='lib@btb.edu.kh'), ?, '2026-11-22')",
      JSON.stringify({ lexi_licence: 1, id: "L1", apps: { "lexi-digital-scan": { plan: "pro", pcs: 1, expires: "2099-01-01", features: ["*"], ai_credits_month: 10 } } }));
    const r = await b.go("/buy", { form: { app: "lexi-digital-scan" } });
    const tran = r.text.match(/name="tran_id" value="([^"]+)"/)[1];
    await fetch(`${BASE}/aba/api/payment-gateway/v1/payments/purchase`, { method: "POST",
      body: new URLSearchParams(Object.fromEntries([...r.text.matchAll(/name="([^"]+)" value="([^"]*)"/g)].map((m) => [m[1], m[2]]))) });
    await post("/_test/aba/pay", { tran_id: tran });
    await b.go(`/payment/${tran}`);
    const rc = (await mails()).filter((x) => x.kind === "receipt" && x.to === "lib@btb.edu.kh");
    assert.equal(rc.length, 1);
    assert.match(rc[0].text, /\$15\.00/);
    assert.match(rc[0].text, /10,000 AI credits/);
  });
  srv.kill();
});

// Shared helpers of the Lexi platform Worker (v1.31: moved out of src/index.js — Cloudflare's runtime accepts
// only handlers as named exports of the main module, so constants and helpers live here).
export const GRACE_DAYS = 30;
const enc = new TextEncoder();


// Same canonical form as lexi_engine/licence.py: sorted keys, no spaces, raw UTF-8
export function canonical(v) {
  if (Array.isArray(v)) return "[" + v.map(canonical).join(",") + "]";
  if (v && typeof v === "object") {
    return "{" + Object.keys(v).sort().map((k) => JSON.stringify(k) + ":" + canonical(v[k])).join(",") + "}";
  }
  return JSON.stringify(v);
}

export const b64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));

async function edVerify(pubB64, sigB64, text) {
  try {
    const key = await crypto.subtle.importKey("raw", b64(pubB64), { name: "Ed25519" }, false, ["verify"]);
    return await crypto.subtle.verify({ name: "Ed25519" }, key, b64(sigB64), enc.encode(text));
  } catch { return false; }
}
const dayDiff = (a, b) => Math.round((Date.parse(a + "T00:00:00Z") - Date.parse(b + "T00:00:00Z")) / 86400000);

// A licence is signed by the ROOT key (offline, licence files), or by the account service's ONLINE key when it
// carries `signer`: a certificate signed by the root key that allows only short licences (max_days per app entry),
// only while it is valid, only for its apps — the same rules as lexi_engine/licence.py.
export async function verifyLicence(doc, rootB64) {
  if (!doc || doc.lexi_licence !== 1 || typeof doc.apps !== "object" || !doc.sig) return false;
  const { sig, ...body } = doc;
  let pub = rootB64;
  if (doc.signer !== undefined) {
    const s = doc.signer;
    if (!s || s.lexi_signer !== 1 || !s.pub || !s.sig) return false;
    const { sig: ssig, ...sbody } = s;
    if (!(await edVerify(rootB64, ssig, canonical(sbody)))) return false;
    if (!/^\d{4}-\d\d-\d\d$/.test(doc.issued || "") || doc.issued > s.expires) return false;
    for (const [app, e] of Object.entries(doc.apps)) {
      if (s.apps?.length && !s.apps.includes(app)) return false;
      if (!(dayDiff(e.expires, doc.issued) <= Number(s.max_days))) return false;
    }
    pub = s.pub;
  }
  return edVerify(pub, sig, canonical(body));
}

export function appEntry(doc, app, today = new Date()) {
  const e = doc.apps?.[app];
  if (!e) return { ok: false, why: "this licence does not cover " + app };
  const exp = new Date(e.expires + "T23:59:59Z");
  const days = Math.floor((exp - today) / 86400000);
  if (days < -GRACE_DAYS) return { ok: false, why: "the Pro licence has expired" };
  const feats = e.features || ["*"];
  if (!feats.includes("*") && !feats.includes("ai")) return { ok: false, why: "this licence does not include AI" };
  return { ok: true, entry: e, included: (e.ai_credits_month || 0) * (e.pcs || 1) };
}

export function period(today = new Date()) {
  return today.toISOString().slice(0, 7); // calendar month, UTC
}

// Exactly cost + 50 %: no rounding up to whole credits (that turned a $0.0004 call into a $0.0015 charge).
// Credits are kept to 1/100 (= $0.000015); the smallest charge is 0.01 credit.
export function creditsFor(model, usage, prices) {
  const p = prices[model];
  if (!p) throw new Error("no price for model " + model);
  const usd = ((usage.input_tokens || 0) * p.in + (usage.output_tokens || 0) * p.out) / 1e6;
  return Math.max(0.01, Math.round(usd * 1000 * 100) / 100);
}

// ---- storage (D1). Tables: usage(customer, app, period, used), topups(id, customer, app, credits, used, expires),
//      revoked(licence_id), calls(ts, customer, app, install, task, model, in_tok, out_tok, credits)
export function d1Store(db) {
  return {
    async revoked(id) {
      return !!(await db.prepare("SELECT 1 FROM revoked WHERE licence_id = ?").bind(id).first());
    },
    async used(c, a, p) {
      const r = await db.prepare("SELECT used FROM usage WHERE customer=? AND app=? AND period=?").bind(c, a, p).first();
      return r ? r.used : 0;
    },
    async topups(c, a, now) {
      const r = await db.prepare("SELECT id, credits, used, expires FROM topups WHERE customer=? AND app=? AND expires>=? ORDER BY expires")
        .bind(c, a, now).all();
      return r.results;
    },
    async charge(c, a, p, fromIncluded, topupUse) {
      const stmts = [db.prepare("INSERT INTO usage(customer, app, period, used) VALUES(?,?,?,?) ON CONFLICT(customer, app, period) DO UPDATE SET used = used + excluded.used")
        .bind(c, a, p, fromIncluded)];
      for (const [id, n] of topupUse) stmts.push(db.prepare("UPDATE topups SET used = used + ? WHERE id = ?").bind(n, id));
      await db.batch(stmts);
    },
    async log(row) {
      await db.prepare("INSERT INTO calls(ts, customer, app, install, task, model, in_tok, out_tok, credits) VALUES(?,?,?,?,?,?,?,?,?)")
        .bind(row.ts, row.customer, row.app, row.install, row.task, row.model, row.in_tok, row.out_tok, row.credits).run();
    },
  };
}

// included credits first, then the top-ups that expire soonest; any overshoot lands on this month

export const BATCH_MAX = 500;

// Pro by subscription (docs/LEXI_PLATFORM.md §8). Free needs no account; Pro = sign in with email in the app.
//
//   POST /v1/account/signin   {email, password, app, install, name, kind}  → {token, licence, seats, subscription, portal}
//   POST /v1/account/refresh  Authorization: Device <token> {app, install} → {licence, …}   (402 when not paid)
//   POST /v1/account/signout  Authorization: Device <token>                → frees the seat
//
// Licences here are signed with the ONLINE key (secret SIGNER_KEY) that the OFFLINE root key certified
// (secret SIGNER_CERT, made by scripts/issue-licence.py --signer): at most max_days long, bound to one PC (install),
// so a stolen online key can only make short licences until its certificate ends. The root key never comes here.
//
// Billing with ABA PayWay Credentials on File: monthly = first payment links the customer's ABA account or card
// (token_flag CITR_FIX, frequency 1M), then chargeDue() runs daily and charges the saved token (MITR_FIX);
// yearly = one payment a year (no saved token). Every payment is confirmed with Check Transaction before it counts.
import { canonical } from "./lib.js";
import { passwordLogin, rand, sha256, abaHash, abaTime, abaBase, abaCheck } from "./portal.js";

const enc = new TextEncoder();
const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));
const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const day = (d) => d.toISOString().slice(0, 10);
const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
export const LICENCE_DAYS = 35;
export const RETRIES = 3;

export function plans(env) {
  return JSON.parse(env.PLANS || '{"pro": {"month": 20, "year": 240, "ai_credits_month": 5000}}');
}
export function addMonths(dateStr, n) {
  const [y, m, d] = dateStr.split("-").map(Number);
  const last = new Date(Date.UTC(y, m - 1 + n + 1, 0)).getUTCDate();
  return day(new Date(Date.UTC(y, m - 1 + n, Math.min(d, last))));
}
export function priceFor(env, sub, pcs = sub.pcs) {
  const p = plans(env)[sub.plan || "pro"];
  return (p[sub.billing === "year" ? "year" : "month"] * pcs).toFixed(2);
}
export const issuable = (sub, today) => !!sub && ["active", "past_due", "cancelled"].includes(sub.status) && !!sub.paid_until && sub.paid_until >= today;

// ---- signing with the online key
export function signerCert(env) {
  try { return JSON.parse(env.SIGNER_CERT || "null"); } catch { return null; }
}
async function signerKey(env) {
  const seed = unb64(env.SIGNER_KEY || "");
  if (seed.length !== 32) throw new Error("SIGNER_KEY is not set");
  const der = new Uint8Array([0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20, ...seed]);
  return crypto.subtle.importKey("pkcs8", der, { name: "Ed25519" }, false, ["sign"]);
}
export async function issueLicence(env, { sub, cust, device, email, now }) {
  const cert = signerCert(env);
  const today = day(now);
  if (!cert || cert.expires < today) throw Object.assign(new Error("the account service's signing certificate has ended — Lexi Core is renewing it; Pro keeps working meanwhile"), { status: 503 });
  if (cert.apps?.length && !cert.apps.includes(sub.app)) throw Object.assign(new Error("this app cannot be licensed online yet — contact Lexi Core"), { status: 503 });
  const cap = day(new Date(now.getTime() + Math.min(LICENCE_DAYS, Number(cert.max_days)) * 86400000));
  const doc = { lexi_licence: 1, id: `LXS-${device.id}-${today.replaceAll("-", "")}`, issued: today,
    customer: { id: cust.id, name: cust.name }, account: email, device: device.id, install: device.install,
    apps: { [sub.app]: { plan: sub.plan || "pro", pcs: sub.pcs, expires: sub.paid_until < cap ? sub.paid_until : cap,
                         features: ["*"], ai_credits_month: sub.ai_credits_month } },
    signer: cert };
  const { sig, ...body } = doc;
  doc.sig = b64(await crypto.subtle.sign({ name: "Ed25519" }, await signerKey(env), enc.encode(canonical(body))));
  return doc;
}

// ---- seats
async function seats(env, sub, exceptInstall = "") {
  const ds = (await env.DB.prepare("SELECT * FROM devices WHERE customer=? AND app=? AND signed_out IS NULL ORDER BY last_seen DESC")
    .bind(sub.customer, sub.app).all()).results;
  const others = ds.filter((d) => d.install !== exceptInstall);
  const used = others.reduce((n, d) => n + (d.kind === "hub" ? sub.pcs : 1), 0);
  return { used, others, all: ds };
}

async function deviceFrom(req, env) {
  const h = req.headers.get("authorization") || "";
  if (!h.startsWith("Device ")) return null;
  return env.DB.prepare("SELECT * FROM devices WHERE token_hash = ?").bind(await sha256(h.slice(7).trim())).first();
}

async function answer(env, sub, cust, device, email, now, used) {
  const portal = (env.PORTAL_URL || "").replace(/\/$/, "");
  const licence = await issueLicence(env, { sub, cust, device, email, now });
  return { licence, customer: { id: cust.id, name: cust.name }, portal,
           seats: { used, pcs: sub.pcs }, subscription: { billing: sub.billing, status: sub.status, paid_until: sub.paid_until,
                                                         renews: sub.billing === "month" && !sub.cancelled && !!sub.pwt } };
}

export async function accountApi(req, env, now, path) {
  if (req.method !== "POST") return json(405, { error: "POST only" });
  let body = {};
  try { body = await req.json(); } catch { return json(400, { error: "bad JSON" }); }
  const today = day(now);
  const portal = (env.PORTAL_URL || "https://account.lexicoretech.com").replace(/\/$/, "");
  const noSub = (app) => json(402, { error: `no paid Pro subscription for ${app} on this account — subscribe at ${portal}`, portal });
  try {
    if (path === "signin") {
      const { email, password, app, install, name, kind } = body;
      if (!app || !install || !/^[\w-]{8,64}$/.test(install)) return json(400, { error: "app and install are required" });
      const { user, locked } = await passwordLogin(env, email, password, now);
      if (locked) return json(429, { error: "too many attempts — try again in 15 minutes" });
      if (!user) return json(401, { error: "wrong email or password" });
      if (!user.customer) return json(403, { error: "this is a Lexi Core staff account — sign in with a customer account" });
      await env.DB.prepare("UPDATE users SET failed=0, locked_until=NULL WHERE id=?").bind(user.id).run();
      const sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE customer=? AND app=?").bind(user.customer, app).first();
      if (!issuable(sub, today)) return noSub(app);
      const cust = await env.DB.prepare("SELECT * FROM customers WHERE id=?").bind(user.customer).first();
      const need = kind === "hub" ? sub.pcs : 1;
      const s = await seats(env, sub, install);
      if (s.used + need > sub.pcs) {
        return json(409, { error: kind === "hub"
            ? `a Lexi Hub uses all ${sub.pcs} PCs of the subscription — sign the other PCs out first (${s.others.map((d) => d.name).join(", ")})`
            : `all ${sub.pcs} PCs of the subscription are in use (${s.others.map((d) => d.name).join(", ")}) — sign one out in the app or at ${portal}, or add PCs`,
          seats: { used: s.used, pcs: sub.pcs }, devices: s.others.map((d) => ({ name: d.name, last_seen: d.last_seen })), portal });
      }
      const token = rand(32);
      const old = s.all.find((d) => d.install === install);
      let device;
      if (old) {
        await env.DB.prepare("UPDATE devices SET token_hash=?, user=?, name=?, kind=?, last_seen=? WHERE id=?")
          .bind(await sha256(token), user.id, String(name || "PC").slice(0, 60), kind === "hub" ? "hub" : "pc", now.toISOString(), old.id).run();
        device = { ...old, kind: kind === "hub" ? "hub" : "pc" };
      } else {
        device = { id: "d" + rand(6), install, kind: kind === "hub" ? "hub" : "pc" };
        await env.DB.prepare("INSERT INTO devices(id, customer, app, user, install, name, kind, token_hash, created, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?)")
          .bind(device.id, user.customer, app, user.id, install, String(name || "PC").slice(0, 60), device.kind, await sha256(token), now.toISOString(), now.toISOString()).run();
      }
      return json(200, { token, ...(await answer(env, sub, cust, device, user.email, now, s.used + need)) });
    }

    const device = await deviceFrom(req, env);
    if (!device || device.signed_out) return json(401, { error: "this PC is signed out of the Lexi account — sign in again" });
    if (path === "signout") {
      await env.DB.prepare("UPDATE devices SET signed_out=? WHERE id=?").bind(now.toISOString(), device.id).run();
      return json(200, { ok: true });
    }
    if (path === "refresh") {
      if (body.install !== device.install) return json(401, { error: "this sign-in belongs to another PC — sign in again" });
      const sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE customer=? AND app=?").bind(device.customer, device.app).first();
      await env.DB.prepare("UPDATE devices SET last_seen=? WHERE id=?").bind(now.toISOString(), device.id).run();
      if (!issuable(sub, today)) return json(402, { error: sub?.status === "lapsed" ? `the subscription payment did not go through — pay at ${portal}` : `the Pro subscription has ended — renew at ${portal}`,
                                                   portal, subscription: sub ? { status: sub.status, paid_until: sub.paid_until, billing: sub.billing } : null });
      const cust = await env.DB.prepare("SELECT * FROM customers WHERE id=?").bind(device.customer).first();
      const user = await env.DB.prepare("SELECT email FROM users WHERE id=?").bind(device.user).first();
      const s = await seats(env, sub);
      return json(200, await answer(env, sub, cust, device, user?.email || "", now, s.used));
    }
    return json(404, { error: "unknown endpoint" });
  } catch (e) {
    return json(e.status || 500, { error: String(e.message || e) });
  }
}

// ---------------------------------------------------------------- billing (ABA PayWay Credentials on File)
export async function startSubscription(env, { user, app, pcs, billing, now, origin }) {
  const P = plans(env).pro;
  pcs = Math.max(1, Math.min(500, parseInt(pcs, 10) || 1));
  billing = billing === "year" ? "year" : "month";
  let sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE customer=? AND app=?").bind(user.customer, app).first();
  if (!sub) {
    await env.DB.prepare("INSERT INTO subscriptions(customer, app, plan, pcs, billing, status, ai_credits_month, ctid, created) VALUES(?,?,?,?,?,?,?,?,?)")
      .bind(user.customer, app, "pro", pcs, billing, "pending", P.ai_credits_month, ("C" + rand(8)).slice(0, 24), now.toISOString()).run();
    sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE customer=? AND app=?").bind(user.customer, app).first();
  } else {
    await env.DB.prepare("UPDATE subscriptions SET pcs_next=?, billing=?, ai_credits_month=? WHERE id=?").bind(pcs, billing, P.ai_credits_month, sub.id).run();
  }
  const amount = priceFor(env, { ...sub, billing }, pcs), currency = "USD";
  const tran_id = ("LS" + now.getTime().toString(36) + rand(3)).slice(0, 20);
  await env.DB.prepare("INSERT INTO payments(tran_id, customer, app, user, kind, credits, amount, currency, status, created, sub_id, months, pcs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)")
    .bind(tran_id, user.customer, app, user.id, billing === "year" ? "sub-year" : "sub-start", null, amount, currency, "pending", now.toISOString(),
          sub.id, billing === "year" ? 12 : 1, pcs).run();
  const req_time = abaTime(now), email = user.email;
  const return_url = `${origin}/aba/pushback`, continue_success_url = `${origin}/payment/${tran_id}`;
  const token_flag = billing === "month" ? "CITR_FIX" : "", frequency = billing === "month" ? "1M" : "";
  // Subscription API hash order (developer.payway.com.kh, Credentials on File → Subscription); unused fields = ""
  const hash = await abaHash(env.ABA_API_KEY, req_time, env.ABA_MERCHANT_ID, tran_id, amount, "", "", "", "", email, "", "purchase",
    "", return_url, "", continue_success_url, "", currency, "", "", "", "", "", "", token_flag, frequency);
  const fields = { req_time, merchant_id: env.ABA_MERCHANT_ID, tran_id, amount, email, type: "purchase", return_url, continue_success_url,
                   currency, ctid: sub.ctid, ...(token_flag ? { token_flag, frequency } : {}), hash };
  return { tran_id, amount, fields, action: `${abaBase(env)}/api/payment-gateway/v1/payments/purchase` };
}

// ---- changing the number of PCs in the middle of a paid period
// More PCs: pay now for the extra PCs for the days left of the period (the price × extra PCs × days left ÷ days in the
// period, to the cent); they count as soon as ABA confirms, and the next payment is the full price for the new number.
// Under PRORATE_MIN (default $1.00) the extra PCs are added at once without a payment.
// Fewer PCs: from the next payment (monthly renewal, or the next yearly payment); refused while more PCs are signed in.
const daysBetween = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / 86400000);
export function prorate(env, sub, pcs, today) {
  const p = plans(env)[sub.plan || "pro"];
  const months = sub.billing === "year" ? 12 : 1;
  const start = addMonths(sub.paid_until, -months);
  const total = Math.max(1, daysBetween(start, sub.paid_until));
  const left = Math.max(0, Math.min(total, daysBetween(today, sub.paid_until)));
  const extra = Math.max(0, pcs - sub.pcs);
  const unit = p[months === 12 ? "year" : "month"];
  return { extra, left, total, amount: (Math.round(extra * unit * left / total * 100) / 100).toFixed(2) };
}

export async function changePcs(env, { user, app, pcs, now, origin }) {
  const today = day(now);
  pcs = Math.max(1, Math.min(500, parseInt(pcs, 10) || 1));
  const sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE customer=? AND app=?").bind(user.customer, app).first();
  if (!issuable(sub, today) || sub.status === "pending") return { error: "no paid subscription yet — subscribe first" };
  if (pcs === sub.pcs) {
    await env.DB.prepare("UPDATE subscriptions SET pcs_next=NULL WHERE id=?").bind(sub.id).run();
    return { done: "same", pcs };
  }
  if (pcs < sub.pcs) {
    const ds = (await seats(env, sub)).all.filter((d) => d.kind !== "hub");
    if (ds.length > pcs) return { error: `${ds.length} PCs are signed in — sign ${ds.length - pcs} out first`, signed_in: ds.length };
    await env.DB.prepare("UPDATE subscriptions SET pcs_next=? WHERE id=?").bind(pcs, sub.id).run();
    return { done: "later", pcs, from: sub.paid_until };
  }
  const q = prorate(env, sub, pcs, today);
  if (Number(q.amount) < Number(env.PRORATE_MIN ?? 1)) {
    await env.DB.prepare("UPDATE subscriptions SET pcs=?, pcs_next=NULL WHERE id=?").bind(pcs, sub.id).run();
    return { done: "now", pcs, ...q };
  }
  const tran_id = ("LP" + now.getTime().toString(36) + rand(3)).slice(0, 20), currency = "USD";
  await env.DB.prepare("INSERT INTO payments(tran_id, customer, app, user, kind, credits, amount, currency, status, created, sub_id, months, pcs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)")
    .bind(tran_id, user.customer, app, user.id, "sub-addpcs", sub.pcs, q.amount, currency, "pending", now.toISOString(), sub.id, 0, pcs).run();
  const req_time = abaTime(now), email = user.email;
  const return_url = `${origin}/aba/pushback`, continue_success_url = `${origin}/payment/${tran_id}`;
  // a one-off purchase (the saved token is only for the monthly renewal): the Subscription API order, no token flag
  const hash = await abaHash(env.ABA_API_KEY, req_time, env.ABA_MERCHANT_ID, tran_id, q.amount, "", "", "", "", email, "", "purchase",
    "", return_url, "", continue_success_url, "", currency, "", "", "", "", "", "", "", "");
  const fields = { req_time, merchant_id: env.ABA_MERCHANT_ID, tran_id, amount: q.amount, email, type: "purchase", return_url, continue_success_url, currency, hash };
  return { pay: true, tran_id, pcs, from: sub.pcs, until: sub.paid_until, ...q, fields, action: `${abaBase(env)}/api/payment-gateway/v1/payments/purchase` };
}

/** A confirmed subscription payment (called once per tran_id, after Check Transaction said APPROVED). */
export async function applySubPayment(env, p, now) {
  const sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE id=?").bind(p.sub_id).first();
  if (!sub) return;
  if (p.kind === "sub-addpcs") {
    // extra PCs for the rest of the paid period: the paid date stays. Each payment adds the PCs it paid for
    // (credits = the PC count it was priced from), so two add-PC payments made side by side both count.
    const pcs = Math.min(500, sub.pcs + Math.max(0, p.pcs - (p.credits || sub.pcs)));
    await env.DB.prepare("UPDATE subscriptions SET pcs=?, pcs_next=NULL WHERE id=?").bind(pcs, sub.id).run();
    const { receipt } = await import("./portal.js");
    await receipt(env, p, `Pro: ${pcs} PCs until ${sub.paid_until} (part of the period)`, `Pro: កុំព្យូទ័រ ${pcs} រហូតដល់ ${sub.paid_until} (ផ្នែកនៃរយៈពេល)`);
    return;
  }
  const today = day(now);
  const from = sub.paid_until && sub.paid_until >= today ? sub.paid_until : today;
  await env.DB.prepare("UPDATE subscriptions SET status='active', paid_until=?, pcs=?, pcs_next=NULL, retries=0, cancelled=NULL, billing=? WHERE id=?")
    .bind(addMonths(from, p.months || 1), p.pcs || sub.pcs_next || sub.pcs, p.kind === "sub-year" ? "year" : sub.billing, sub.id).run();
  const until = addMonths(from, p.months || 1);
  const { receipt } = await import("./portal.js");
  await receipt(env, p, `Pro (${p.pcs || sub.pcs} PCs) until ${until}`, `Pro (កុំព្យូទ័រ ${p.pcs || sub.pcs}) រហូតដល់ ${until}`);
}

/** ABA's token callback (Credential on File): the saved ABA account / card for a monthly subscription. */
export async function cofCallback(env, raw, headers) {
  let body;
  try { body = JSON.parse(raw); } catch { return false; }
  const c = body.payment_credential || body;
  if (!c?.ctid || !c?.pwt) return false;
  const sub = await env.DB.prepare("SELECT * FROM subscriptions WHERE ctid=?").bind(String(c.ctid)).first();
  if (!sub) return false;
  const mac = headers.get("x-payway-hmac-sha512");
  const signed = mac && env.ABA_API_KEY && mac === (await abaHash(env.ABA_API_KEY, raw));
  if (sub.pwt && !signed) return false;            // replacing a saved token needs ABA's signature
  if (String(c.status ?? "1") !== "1") {           // 0 removed, 2 frozen: stop charging it
    await env.DB.prepare("UPDATE subscriptions SET pwt=NULL, card=NULL WHERE id=?").bind(sub.id).run();
    return true;
  }
  await env.DB.prepare("UPDATE subscriptions SET pwt=?, card=? WHERE id=?")
    .bind(String(c.pwt), [c.type, c.source_of_fund].filter(Boolean).join(" ").slice(0, 60) || null, sub.id).run();
  return true;
}

/** Daily: charge each monthly subscription that ends within a day, with its saved token. */
export async function chargeDue(env, now, settle) {
  settle = settle || (await import("./portal.js")).settle;
  const soon = day(new Date(now.getTime() + 86400000));
  const due = (await env.DB.prepare(`SELECT * FROM subscriptions WHERE billing='month' AND status IN ('active','past_due')
      AND cancelled IS NULL AND pwt IS NOT NULL AND paid_until <= ? AND (last_try IS NULL OR last_try < ?)`).bind(soon, day(now)).all()).results;
  const out = [];
  for (const sub of due) {
    // a renewal ABA has not confirmed yet: ask again, never charge twice
    const waiting = (await env.DB.prepare("SELECT tran_id FROM payments WHERE sub_id=? AND kind='sub-renew' AND status='pending'").bind(sub.id).all()).results;
    let skip = false;
    for (const w of waiting) if ((await settle(env, w.tran_id, now))?.status !== "failed") skip = true;
    if (skip) continue;
    const pcs = sub.pcs_next || sub.pcs;
    const amount = priceFor(env, sub, pcs), currency = "USD";
    const tran_id = ("LR" + now.getTime().toString(36) + rand(3)).slice(0, 20);
    await env.DB.batch([
      env.DB.prepare("INSERT INTO payments(tran_id, customer, app, user, kind, credits, amount, currency, status, created, sub_id, months, pcs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)")
        .bind(tran_id, sub.customer, sub.app, null, "sub-renew", null, amount, currency, "pending", now.toISOString(), sub.id, 1, pcs),
      env.DB.prepare("UPDATE subscriptions SET last_try=? WHERE id=?").bind(day(now), sub.id),
    ]);
    const request_time = abaTime(now), token_flag = "MITR_FIX";
    // Payment API hash order (PayWay PHP sample); unused fields = ""
    const hash = await abaHash(env.ABA_API_KEY, request_time, env.ABA_MERCHANT_ID, tran_id, amount, currency, "", sub.ctid, sub.pwt,
      "", "", "", "", "purchase", "", "", "", "", token_flag, "");
    let ok = false;
    try {
      const r = await fetch(`${abaBase(env)}/api/payment-gateway/v3/purchase/payment-credential`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ request_time, merchant_id: env.ABA_MERCHANT_ID, tran_id, ctid: sub.ctid, pwt: sub.pwt, amount: Number(amount),
                               currency, token_flag, purchase_type: "purchase", hash }),
      });
      const j = await r.json().catch(() => ({}));
      ok = r.ok && j?.status?.code === "00";
    } catch { ok = false; }
    const p = ok ? await settle(env, tran_id, now) : null;
    if (p?.status === "paid") { out.push({ sub: sub.id, tran_id, paid: true }); continue; }
    if (p?.status === "pending") { out.push({ sub: sub.id, tran_id, paid: null }); continue; }   // ABA's callback settles it
    await env.DB.prepare("UPDATE payments SET status='failed' WHERE tran_id=? AND status='pending'").bind(tran_id).run();
    const retries = (sub.retries || 0) + 1;
    await env.DB.prepare("UPDATE subscriptions SET retries=?, status=? WHERE id=?").bind(retries, retries >= RETRIES ? "lapsed" : "past_due", sub.id).run();
    const { notify } = await import("./mail.js");
    for (const u of (await env.DB.prepare("SELECT email FROM users WHERE customer=? AND role='customer'").bind(sub.customer).all()).results) {
      await notify(env, u.email, "payment-failed", retries >= RETRIES
        ? `ABA declined the monthly payment for Lexi Digital Scan Pro three times, so it will not be tried again. Pro ends on ${sub.paid_until} (plus 7 days). Subscribe again in your account to continue.`
        : `ABA declined the monthly payment of $${amount} for Lexi Digital Scan Pro. We will try again tomorrow — check your ABA account or card.`,
        retries >= RETRIES ? `ABA បានបដិសេធការបង់ប្រាក់ប្រចាំខែបីដង ដូច្នេះនឹងមិនព្យាយាមទៀតទេ។ Pro បញ្ចប់នៅ ${sub.paid_until} (បូក 7 ថ្ងៃ)។ សូមជាវម្ដងទៀតក្នុងគណនីរបស់អ្នក។`
        : `ABA បានបដិសេធការបង់ប្រាក់ប្រចាំខែ $${amount}។ យើងនឹងព្យាយាមម្ដងទៀតនៅថ្ងៃស្អែក — សូមពិនិត្យគណនី ABA ឬកាតរបស់អ្នក។`);
    }
    out.push({ sub: sub.id, tran_id, paid: false, retries });
  }
  return out;
}

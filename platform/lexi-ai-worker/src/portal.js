// Lexi customer portal — account.lexicoretech.com (same Worker + D1 as the AI service; docs/LEXI_PLATFORM.md §7).
// Customers: their licences (download), PCs, AI credits and usage per app, buy AI top-ups with ABA PayWay.
// Lexi Core admins: customers, users, upload signed licences (issued OFFLINE with scripts/issue-licence.py — the
// licence private key never lives here), revoke, manual top-ups, usage and Gemini cost per customer.
//
// Security: PBKDF2-SHA256 passwords (100k), sessions = random token (only its SHA-256 stored), HttpOnly Secure
// SameSite=Lax cookie, every POST must come from this origin (except the ABA callback), 5 wrong passwords → 15 min lock,
// everything HTML-escaped. A payment is credited ONLY after PayWay's Check Transaction says APPROVED for the same
// amount — never because of a redirect or an unsigned callback — and only once per tran_id.
//
// Env: DB, LICENCE_PUBKEY, PRICES (as the AI service), PORTAL_URL, ABA_MERCHANT_ID, ABA_API_KEY (secret),
//      ABA_BASE (default sandbox), TOPUP ('{"usd": 15, "credits": 10000, "days": 365}'), SETUP_TOKEN (secret, first admin).
import { canonical, verifyLicence, appEntry, period } from "./lib.js";

const enc = new TextEncoder();
const SESSION_DAYS = 7;
const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
export const rand = (n = 32) => hex(crypto.getRandomValues(new Uint8Array(n)));
export const sha256 = async (s) => hex(await crypto.subtle.digest("SHA-256", enc.encode(s)));
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// ---- passwords
export async function hashPassword(pw, salt = rand(16), iter = 100000) {
  const key = await crypto.subtle.importKey("raw", enc.encode(pw), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: enc.encode(salt), iterations: iter }, key, 256);
  return `pbkdf2$${iter}$${salt}$${hex(bits)}`;
}
export async function checkPassword(pw, stored) {
  const [, iter, salt, want] = String(stored).split("$");
  const got = (await hashPassword(pw, salt, Number(iter))).split("$")[3];
  let d = got.length ^ want.length;
  for (let i = 0; i < Math.min(got.length, want.length); i++) d |= got.charCodeAt(i) ^ want.charCodeAt(i);
  return d === 0;
}

/** Email + password with the lockout (5 wrong → 15 min): the portal and the app's sign-in use the same. */
export async function passwordLogin(env, email, password, now) {
  const u = await env.DB.prepare("SELECT * FROM users WHERE email = ?").bind(String(email || "").trim().toLowerCase()).first();
  if (u && u.locked_until && u.locked_until > now.toISOString()) return { locked: true };
  if (u && (await checkPassword(password || "", u.pw_hash))) return { user: u };
  if (u) {
    const failed = (u.failed || 0) + 1;
    await env.DB.prepare("UPDATE users SET failed=?, locked_until=? WHERE id=?")
      .bind(failed >= 5 ? 0 : failed, failed >= 5 ? new Date(now.getTime() + 15 * 60000).toISOString() : null, u.id).run();
  }
  return {};
}

// ---- ABA PayWay (https://developer.payway.com.kh): HMAC-SHA512 with the merchant API key, Base64
export async function abaHash(key, ...parts) {
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-512" }, false, ["sign"]);
  return b64(await crypto.subtle.sign("HMAC", k, enc.encode(parts.map((p) => p ?? "").join(""))));
}
export const abaTime = (d) => d.toISOString().replace(/[-:T]/g, "").slice(0, 14);   // YYYYMMDDHHmmss UTC
export const abaBase = (env) => (env.ABA_BASE || "https://checkout-sandbox.payway.com.kh").replace(/\/$/, "");

export async function abaCheck(env, tranId, now) {
  const req_time = abaTime(now);
  const hash = await abaHash(env.ABA_API_KEY, req_time, env.ABA_MERCHANT_ID, tranId);
  const r = await fetch(`${abaBase(env)}/api/payment-gateway/v1/payments/check-transaction-2`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ req_time, merchant_id: env.ABA_MERCHANT_ID, tran_id: tranId, hash }),
  });
  if (!r.ok) return { ok: false, why: `PayWay answered ${r.status}` };
  const j = await r.json();
  if (j?.status?.code !== "00") return { ok: false, why: j?.status?.message || `PayWay status ${j?.status?.code}` };
  return { ok: true, code: j.data?.payment_status_code, status: j.data?.payment_status, amount: j.data?.total_amount ?? j.data?.payment_amount,
           currency: j.data?.payment_currency };
}

// ---- i18n (customer pages; admin pages are English)
const KM = {
  "Sign in": "ចូល", "Email": "អ៊ីមែល", "Password": "ពាក្យសម្ងាត់", "Sign out": "ចាកចេញ",
  "Wrong email or password.": "អ៊ីមែល ឬពាក្យសម្ងាត់មិនត្រឹមត្រូវ។",
  "Too many attempts — try again in 15 minutes.": "ព្យាយាមច្រើនដងពេក — សូមព្យាយាមម្ដងទៀតក្នុងរយៈពេល 15 នាទី។",
  "Licences": "អាជ្ញាប័ណ្ណ", "Download licence file": "ទាញយកឯកសារអាជ្ញាប័ណ្ណ", "until": "រហូតដល់", "PCs": "កុំព្យូទ័រ",
  "Expired": "ផុតកំណត់", "grace": "រយៈពេលអនុគ្រោះ", "No licence yet — contact Lexi Core.": "មិនទាន់មានអាជ្ញាប័ណ្ណទេ — សូមទាក់ទង Lexi Core។",
  "AI credits": "ក្រេឌីត AI", "left this month": "នៅសល់ខែនេះ", "included": "រួមបញ្ចូល", "top-up": "បន្ថែម",
  "renews": "បន្តថ្មី", "Buy": "ទិញ", "credits": "ក្រេឌីត", "valid 12 months": "មានសុពលភាព 12 ខែ",
  "Pay with ABA": "បង់តាម ABA", "AI use by month": "ការប្រើ AI តាមខែ", "Month": "ខែ", "Calls": "ចំនួនដង",
  "Payments": "ការបង់ប្រាក់", "Paid": "បានបង់", "Waiting for payment": "កំពុងរង់ចាំការបង់ប្រាក់", "Failed": "បរាជ័យ",
  "Payment received — the credits are ready.": "បានទទួលការបង់ប្រាក់ — ក្រេឌីតរួចរាល់ហើយ។",
  "Waiting for ABA to confirm the payment…": "កំពុងរង់ចាំ ABA បញ្ជាក់ការបង់ប្រាក់…",
  "Back to my account": "ត្រឡប់ទៅគណនីខ្ញុំ", "Date": "កាលបរិច្ឆេទ", "Amount": "ចំនួនទឹកប្រាក់", "Status": "ស្ថានភាព",
  "Prices include the AI service; credits never expire before 12 months.": "តម្លៃរួមបញ្ចូលសេវា AI; ក្រេឌីតមិនផុតកំណត់មុន 12 ខែទេ។",
  "Create an account": "បង្កើតគណនី", "Name, email and a password of at least 10 characters.": "ឈ្មោះ អ៊ីមែល និងពាក្យសម្ងាត់យ៉ាងតិច 10 តួអក្សរ។",
  "That email already has an account — sign in.": "អ៊ីមែលនេះមានគណនីរួចហើយ — សូមចូល។",
  "Lexi Digital Scan Free needs no account. An account is for Pro: you subscribe here, then sign in with this email in the app.": "Lexi Digital Scan ឥតគិតថ្លៃ មិនត្រូវការគណនីទេ។ គណនីគឺសម្រាប់ Pro៖ អ្នកជាវនៅទីនេះ បន្ទាប់មកចូលដោយអ៊ីមែលនេះក្នុងកម្មវិធី។",
  "Organisation or your name": "ស្ថាប័ន ឬឈ្មោះរបស់អ្នក", "Password (10+ characters)": "ពាក្យសម្ងាត់ (10 តួអក្សរឡើងទៅ)",
  "Forgot the password? Ask Lexi Core to reset it.": "ភ្លេចពាក្យសម្ងាត់? សូមស្នើ Lexi Core ឱ្យកំណត់ឡើងវិញ។",
  "subscription": "ការជាវ", "per PC a month": "ក្នុងមួយកុំព្យូទ័រ ក្នុងមួយខែ", "per PC a year": "ក្នុងមួយកុំព្យូទ័រ ក្នុងមួយឆ្នាំ",
  "a month": "ក្នុងមួយខែ", "Details": "ព័ត៌មានលម្អិត", "1 year": "1 ឆ្នាំ", "1 month": "1 ខែ", "a year": "ក្នុងមួយឆ្នាំ", "months": "ខែ",
  "Subscribe with ABA": "ជាវតាម ABA", "Renew for a year": "បន្តមួយឆ្នាំទៀត", "Change from the next payment": "ប្ដូរចាប់ពីការបង់លើកក្រោយ",
  "paid until": "បានបង់រហូតដល់", "renews automatically": "បន្តដោយស្វ័យប្រវត្តិ", "cancelled — ends then": "បានបោះបង់ — បញ្ចប់នៅពេលនោះ",
  "no saved payment — subscribe again before it ends": "គ្មានការបង់ប្រាក់ដែលបានរក្សាទុក — សូមជាវម្ដងទៀតមុនពេលវាផុតកំណត់",
  "the last payment failed — ABA tries again tomorrow": "ការបង់ប្រាក់ចុងក្រោយបរាជ័យ — ABA នឹងព្យាយាមម្ដងទៀតនៅថ្ងៃស្អែក",
  "from the next payment": "ចាប់ពីការបង់លើកក្រោយ",
  "Change PCs": "ប្ដូរចំនួនកុំព្យូទ័រ", "Add PCs": "បន្ថែមកុំព្យូទ័រ", "Back to the account": "ត្រឡប់ទៅគណនី",
  "More PCs: you pay now only for the days left of this period. Fewer PCs: from the next payment.": "បន្ថែមកុំព្យូទ័រ៖ អ្នកបង់ឥឡូវនេះតែសម្រាប់ថ្ងៃដែលនៅសល់ក្នុងរយៈពេលនេះ។ បន្ថយកុំព្យូទ័រ៖ ចាប់ពីការបង់លើកក្រោយ។",
  "{x} more PCs for the {d} days left until {u} (of {t} days). From the next payment the full price is for {n} PCs.": "កុំព្យូទ័រ {x} បន្ថែម សម្រាប់ {d} ថ្ងៃដែលនៅសល់រហូតដល់ {u} (ក្នុងចំណោម {t} ថ្ងៃ)។ ចាប់ពីការបង់លើកក្រោយ តម្លៃពេញគឺសម្រាប់កុំព្យូទ័រ {n}។",
  "{n} PCs are signed in — sign some out below first, then try again.": "កុំព្យូទ័រ {n} កំពុងចូល — សូមចាកចេញខ្លះខាងក្រោមជាមុនសិន រួចព្យាយាមម្ដងទៀត។",
  "No paid subscription yet — subscribe first.": "មិនទាន់មានការជាវដែលបានបង់ — សូមជាវជាមុនសិន។",
  "Pay the next month now": "បង់ខែក្រោយឥឡូវនេះ", "rest of the period": "រយៈពេលដែលនៅសល់",
  "Done — the extra PCs can sign in now.": "រួចរាល់ — កុំព្យូទ័របន្ថែមអាចចូលបានឥឡូវនេះ។",
  "Done — the new number of PCs starts with the next payment.": "រួចរាល់ — ចំនួនកុំព្យូទ័រថ្មីចាប់ផ្ដើមពីការបង់លើកក្រោយ។",
  "Payment received — the extra PCs can sign in now.": "បានទទួលការបង់ប្រាក់ — កុំព្យូទ័របន្ថែមអាចចូលបានឥឡូវនេះ។", "Cancel the subscription": "បោះបង់ការជាវ", "Keep the subscription": "បន្តការជាវ",
  "The monthly payment did not go through three times — subscribe again to continue Pro.": "ការបង់ប្រាក់ប្រចាំខែមិនបានសម្រេចបីដង — សូមជាវម្ដងទៀតដើម្បីបន្ត Pro។",
  "PCs signed in": "កុំព្យូទ័រដែលបានចូល", "last seen": "ឃើញចុងក្រោយ", "Sign this PC out": "ចាកចេញពីកុំព្យូទ័រនេះ",
  "Each PC signs in with this email in Settings → Licence. {n} AI credits per PC a month are included.": "កុំព្យូទ័រនីមួយៗចូលដោយអ៊ីមែលនេះក្នុង ការកំណត់ → អាជ្ញាប័ណ្ណ។ រួមបញ្ចូលក្រេឌីត AI {n} ក្នុងមួយកុំព្យូទ័រ ក្នុងមួយខែ។",
  "ABA saves your ABA account or card for the monthly payment. Cancel any time here.": "ABA រក្សាទុកគណនី ABA ឬកាតរបស់អ្នកសម្រាប់ការបង់ប្រចាំខែ។ អាចបោះបង់បានគ្រប់ពេលនៅទីនេះ។",
  "Payment received — Pro is on. Sign in with this email in the app (Settings → Licence).": "បានទទួលការបង់ប្រាក់ — Pro បានបើកហើយ។ សូមចូលដោយអ៊ីមែលនេះក្នុងកម្មវិធី (ការកំណត់ → អាជ្ញាប័ណ្ណ)។",
  "Thank you — your email is confirmed.": "សូមអរគុណ — អ៊ីមែលរបស់អ្នកត្រូវបានបញ្ជាក់។",
  "This link has expired or was already used.": "តំណនេះផុតកំណត់ ឬត្រូវបានប្រើរួចហើយ។",
  "Forgot your password?": "ភ្លេចពាក្យសម្ងាត់?", "Send me a link": "ផ្ញើតំណមកខ្ញុំ", "Send me a new link": "ផ្ញើតំណថ្មីមកខ្ញុំ",
  "If an account uses this email, we have sent it a link to choose a new password. It works for 1 hour.": "ប្រសិនបើមានគណនីប្រើអ៊ីមែលនេះ យើងបានផ្ញើតំណដើម្បីជ្រើសពាក្យសម្ងាត់ថ្មី។ វាប្រើបានរយៈពេល 1 ម៉ោង។",
  "At least 10 characters.": "យ៉ាងតិច 10 តួអក្សរ។", "Choose a new password": "ជ្រើសពាក្យសម្ងាត់ថ្មី", "Save": "រក្សាទុក",
  "Your new password is saved. Sign in with it here and in the app.": "ពាក្យសម្ងាត់ថ្មីរបស់អ្នកត្រូវបានរក្សាទុក។ សូមចូលដោយវានៅទីនេះ និងក្នុងកម្មវិធី។",
  "Confirm your email first — we sent you a link when you created the account.": "សូមបញ្ជាក់អ៊ីមែលរបស់អ្នកជាមុនសិន — យើងបានផ្ញើតំណនៅពេលអ្នកបង្កើតគណនី។",
  "Send the link again": "ផ្ញើតំណម្ដងទៀត", "Sent — check your inbox (and spam).": "បានផ្ញើ — សូមពិនិត្យប្រអប់សំបុត្រ (និង spam)។",
  "Confirm your email: we sent a link to {e}. You need it to subscribe and to reset a forgotten password.": "សូមបញ្ជាក់អ៊ីមែលរបស់អ្នក៖ យើងបានផ្ញើតំណទៅ {e}។ អ្នកត្រូវការវាដើម្បីជាវ និងកំណត់ពាក្យសម្ងាត់ដែលភ្លេចឡើងវិញ។",
};
const t = (lang, s) => (lang === "km" && KM[s]) || s;
const SUB_APPS = ["lexi-digital-scan", "lexi-digital-scan-3d"];   // apps sold by subscription here
const APP_NAMES = { "lexi-digital-scan": "Lexi Digital Scan", "lexi-digital-scan-3d": "Lexi Digital Scan 3D", "lexi-ereader": "Lexi eReader" };
const appName = (a) => APP_NAMES[a] || a;
const n0 = (x) => Math.floor(x || 0).toLocaleString("en-US");      // credits shown as whole numbers, never rounded up

function page(title, body, { lang = "en", user = null, admin = false } = {}) {
  const other = lang === "km" ? "en" : "km";
  return new Response(`<!doctype html><html lang="${lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(title)} · Lexi Core</title><style>
body{font:15px/1.5 system-ui,"Kantumruy Pro","Noto Sans Khmer",sans-serif;margin:0;background:#F4F5F7;color:#141821}
header{background:#141821;color:#fff;padding:12px 20px;display:flex;gap:16px;align-items:center}header a{color:#cfd8ff}
main{max-width:960px;margin:24px auto;padding:0 16px}section{background:#fff;border:1px solid #e3e6ec;border-radius:12px;padding:18px;margin-bottom:16px}
h1{font-size:22px}h2{font-size:16px;margin:0 0 10px}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid #eef0f4;font-size:14px}
button,.btn{background:#1E4FB8;color:#fff;border:0;border-radius:8px;padding:9px 14px;font:inherit;cursor:pointer;text-decoration:none;display:inline-block}
.ghost{background:#fff;color:#1E4FB8;border:1px solid #1E4FB8}.bad{color:#B42318}.ok{color:#1E6B34}.muted{color:#5b6475;font-size:13px}
input,textarea,select{font:inherit;padding:8px;border:1px solid #cdd3dd;border-radius:8px;width:100%;box-sizing:border-box}form.inline{display:inline}
.big{font-size:26px;font-weight:700}</style></head><body>
<header><b>Lexi Core</b>${admin ? " · admin" : ""}<span style="flex:1"></span>
${admin ? "" : `<a href="?lang=${other}">${other === "km" ? "ខ្មែរ" : "English"}</a>`}
${user ? `<span>${esc(user.email)}</span><form class="inline" method="post" action="/logout"><button class="ghost">${t(lang, "Sign out")}</button></form>` : ""}</header>
<main>${body}</main></body></html>`, { headers: { "content-type": "text/html; charset=utf-8", "x-frame-options": "DENY",
    "content-security-policy": "default-src 'self'; style-src 'unsafe-inline'; form-action 'self' https://*.payway.com.kh; frame-ancestors 'none'",
    "referrer-policy": "same-origin" } });
}
const redirect = (to, cookie) => new Response(null, { status: 303, headers: { location: to, ...(cookie ? { "set-cookie": cookie } : {}) } });

async function currentUser(req, env, now) {
  const m = (req.headers.get("cookie") || "").match(/(?:^|;\s*)lx_s=([0-9a-f]{64})/);
  if (!m) return null;
  const s = await env.DB.prepare("SELECT u.* FROM sessions s JOIN users u ON u.id = s.user WHERE s.token_hash = ? AND s.expires > ?")
    .bind(await sha256(m[1]), now.toISOString()).first();
  return s || null;
}

function licenceView(doc, app, now) {
  const e = doc.apps?.[app];
  if (!e) return null;
  const days = Math.floor((new Date(e.expires + "T23:59:59Z") - now) / 86400000);
  return { ...e, app, days, state: days >= 0 ? "active" : days >= -30 ? "grace" : "expired" };
}

async function customerData(env, customer, now) {
  const lics = (await env.DB.prepare("SELECT * FROM licences WHERE customer = ? ORDER BY issued DESC").bind(customer).all()).results;
  const revoked = new Set((await env.DB.prepare("SELECT licence_id FROM revoked").all()).results.map((r) => r.licence_id));
  const apps = {};
  for (const l of lics) {
    if (revoked.has(l.id)) continue;
    const doc = JSON.parse(l.doc);
    for (const app of Object.keys(doc.apps || {})) if (!apps[app]) apps[app] = { licence: l, view: licenceView(doc, app, now), doc };
  }
  const today = now.toISOString().slice(0, 10);
  const subs = (await env.DB.prepare("SELECT * FROM subscriptions WHERE customer = ?").bind(customer).all()).results;
  for (const sub of subs) {
    if (apps[sub.app] || !sub.paid_until || !["active", "past_due", "cancelled"].includes(sub.status)) continue;
    const doc = { apps: { [sub.app]: { plan: "pro", pcs: sub.pcs, expires: sub.paid_until, features: ["*"], ai_credits_month: sub.ai_credits_month } } };
    apps[sub.app] = { licence: null, view: licenceView(doc, sub.app, now), doc, sub };
  }
  for (const [app, a] of Object.entries(apps)) {
    const ent = appEntry(a.doc, app, now);
    const p = period(now);
    const used = (await env.DB.prepare("SELECT used FROM usage WHERE customer=? AND app=? AND period=?").bind(customer, app, p).first())?.used || 0;
    const tops = (await env.DB.prepare("SELECT credits, used FROM topups WHERE customer=? AND app=? AND expires>=?")
      .bind(customer, app, now.toISOString().slice(0, 10)).all()).results;
    const included = (a.doc.apps[app].ai_credits_month || 0) * (a.doc.apps[app].pcs || 1);
    a.credits = { included, included_left: Math.max(0, included - used), bought_left: tops.reduce((s, x) => s + Math.max(0, x.credits - x.used), 0), ai: ent.ok };
    a.months = (await env.DB.prepare("SELECT substr(ts,1,7) AS month, COUNT(*) AS calls, SUM(credits) AS credits FROM calls WHERE customer=? AND app=? GROUP BY month ORDER BY month DESC LIMIT 6")
      .bind(customer, app).all()).results;
  }
  const payments = (await env.DB.prepare("SELECT * FROM payments WHERE customer = ? ORDER BY created DESC LIMIT 20").bind(customer).all()).results;
  const devices = (await env.DB.prepare("SELECT * FROM devices WHERE customer = ? AND signed_out IS NULL ORDER BY app, last_seen DESC").bind(customer).all()).results;
  return { apps, payments, subs, devices, today };
}

async function creditPayment(env, p, now) {
  if (String(p.kind).startsWith("sub-")) {
    // a subscription payment: mark it paid once, then extend the subscription once
    const r = await env.DB.prepare("UPDATE payments SET status='paid', paid=? WHERE tran_id=? AND status!='paid'").bind(now.toISOString(), p.tran_id).run();
    if (r.meta?.changes === 1) await (await import("./account.js")).applySubPayment(env, p, now);
    return;
  }
  // idempotent: the unique index on topups.payment_ref makes a second credit impossible
  const topup = JSON.parse(env.TOPUP || '{"usd": 15, "credits": 10000, "days": 365}');
  const expires = new Date(now.getTime() + topup.days * 86400000).toISOString().slice(0, 10);
  await env.DB.batch([
    env.DB.prepare("INSERT OR IGNORE INTO topups(customer, app, credits, used, bought, expires, payment_ref) VALUES(?,?,?,0,?,?,?)")
      .bind(p.customer, p.app, p.credits, now.toISOString().slice(0, 10), expires, "ABA-" + p.tran_id),
    env.DB.prepare("UPDATE payments SET status='paid', paid=? WHERE tran_id=? AND status!='paid'").bind(now.toISOString(), p.tran_id),
  ]);
  await receipt(env, p, `${Number(p.credits).toLocaleString("en-US")} AI credits`, `ក្រេឌីត AI ${Number(p.credits).toLocaleString("en-US")}`);
}

/** Email the customer's users that a payment went through. */
export async function receipt(env, p, what_en, what_km) {
  const { notify } = await import("./mail.js");
  const to = (await env.DB.prepare("SELECT email FROM users WHERE customer=? AND role='customer' AND email_verified IS NOT NULL").bind(p.customer).all()).results;
  for (const u of to) await notify(env, u.email, "receipt", `We received your payment of $${p.amount} (${p.currency}) for ${what_en}. Reference: ${p.tran_id}.`,
    `យើងបានទទួលការបង់ប្រាក់របស់អ្នកចំនួន $${p.amount} សម្រាប់ ${what_km}។ លេខយោង៖ ${p.tran_id}។`);
}

/** Confirm a payment with PayWay itself; credit it once. Returns the payment row after. */
export async function settle(env, tranId, now) {
  const p = await env.DB.prepare("SELECT * FROM payments WHERE tran_id = ?").bind(tranId).first();
  if (!p || p.status === "paid") return p;
  const c = await abaCheck(env, tranId, now);
  if (c.ok) {
    await env.DB.prepare("UPDATE payments SET aba_status=? WHERE tran_id=?").bind(String(c.status ?? c.code), tranId).run();
    if (c.code === 0 && Number(c.amount) === Number(p.amount) && (!c.currency || c.currency === p.currency)) await creditPayment(env, p, now);
    else if ([3, 4, 7].includes(c.code)) await env.DB.prepare("UPDATE payments SET status='failed' WHERE tran_id=?").bind(tranId).run();
  }
  return env.DB.prepare("SELECT * FROM payments WHERE tran_id = ?").bind(tranId).first();
}

async function form(req) {
  const f = await req.formData();
  return Object.fromEntries([...f.entries()].map(([k, v]) => [k, typeof v === "string" ? v.trim() : v]));
}

export async function portal(req, env) {
  const url = new URL(req.url);
  const now = env.now ? env.now() : new Date();
  const lang = url.searchParams.get("lang") || (req.headers.get("cookie") || "").match(/lx_lang=(km|en)/)?.[1] || "en";
  const path = url.pathname;
  const origin = (env.PORTAL_URL || url.origin).replace(/\/$/, "");

  // ABA's callback is the only POST from outside; it only triggers a server-side check, so it needs no trust
  if (path === "/aba/pushback" && req.method === "POST") {
    let body = {};
    try { body = await req.json(); } catch { try { body = await form(req); } catch {} }
    if (body.tran_id) await settle(env, String(body.tran_id), now);
    return new Response("ok");
  }
  // ABA's Credential-on-File callback: the saved ABA account / card of a monthly subscription (account.js)
  if (path === "/aba/cof" && req.method === "POST") {
    const { cofCallback } = await import("./account.js");
    await cofCallback(env, await req.text(), req.headers);
    return new Response("ok");
  }
  if (req.method === "POST") {
    const o = req.headers.get("origin");
    if (!o || o.replace(/\/$/, "") !== origin) return new Response("forbidden", { status: 403 });
  }
  if (url.searchParams.get("lang")) {
    const r = redirect(path, `lx_lang=${lang}; Path=/; Max-Age=31536000; SameSite=Lax; Secure`);
    return r;
  }

  // first admin, once: /setup?token=SETUP_TOKEN while no admin exists
  if (path === "/setup") {
    const anyAdmin = await env.DB.prepare("SELECT 1 FROM users WHERE role='admin'").first();
    if (anyAdmin || !env.SETUP_TOKEN || url.searchParams.get("token") !== env.SETUP_TOKEN) return new Response("not found", { status: 404 });
    if (req.method === "POST") {
      const f = await form(req);
      if (!f.email || (f.password || "").length < 12) return page("Setup", `<p class="bad">Email and a password of at least 12 characters.</p>`);
      await env.DB.prepare("INSERT INTO users(id, customer, email, name, pw_hash, role, created) VALUES(?,?,?,?,?,?,?)")
        .bind("u" + rand(6), null, f.email.toLowerCase(), f.name || "", await hashPassword(f.password), "admin", now.toISOString()).run();
      return redirect("/login");
    }
    return page("Setup", `<section><h2>First Lexi Core admin</h2><form method="post"><p><input name="name" placeholder="Name"></p>
      <p><input name="email" type="email" placeholder="Email" required></p><p><input name="password" type="password" placeholder="Password (12+ characters)" required></p>
      <button>Create admin</button></form></section>`);
  }

  // self-service account: an organisation (or a person) + its first user; Pro starts when the subscription is paid
  if (path === "/signup") {
    let msg = "";
    if (req.method === "POST") {
      const f = await form(req);
      const email = (f.email || "").toLowerCase();
      if (!f.name || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email) || (f.password || "").length < 10) msg = t(lang, "Name, email and a password of at least 10 characters.");
      else if (await env.DB.prepare("SELECT 1 FROM users WHERE email = ?").bind(email).first()) msg = t(lang, "That email already has an account — sign in.");
      else {
        const cid = (email.split("@")[0].replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 24) || "c") + "-" + rand(3);
        const uid = "u" + rand(6), tok = rand(32);
        await env.DB.batch([
          env.DB.prepare("INSERT INTO customers(id, name, created) VALUES(?,?,?)").bind(cid, f.name.slice(0, 120), now.toISOString()),
          env.DB.prepare("INSERT INTO users(id, customer, email, name, pw_hash, role, created) VALUES(?,?,?,?,?,?,?)")
            .bind(uid, cid, email, f.name.slice(0, 120), await hashPassword(f.password), "customer", now.toISOString()),
          env.DB.prepare("INSERT INTO sessions(token_hash, user, expires) VALUES(?,?,?)")
            .bind(await sha256(tok), uid, new Date(now.getTime() + SESSION_DAYS * 86400000).toISOString()),
        ]);
        const { sendLink } = await import("./mail.js");
        await sendLink(env, { id: uid, email }, "verify", now);
        return redirect("/", `lx_s=${tok}; Path=/; Max-Age=${SESSION_DAYS * 86400}; HttpOnly; Secure; SameSite=Lax`);
      }
    }
    return page(t(lang, "Create an account"), `<section style="max-width:420px;margin:40px auto"><h2>${t(lang, "Create an account")}</h2>
      <p class="muted">${t(lang, "Lexi Digital Scan Free needs no account. An account is for Pro: you subscribe here, then sign in with this email in the app.")}</p>
      ${msg ? `<p class="bad">${esc(msg)}</p>` : ""}<form method="post"><p><input name="name" placeholder="${t(lang, "Organisation or your name")}" required></p>
      <p><input name="email" type="email" placeholder="${t(lang, "Email")}" required autocomplete="username"></p>
      <p><input name="password" type="password" placeholder="${t(lang, "Password (10+ characters)")}" required autocomplete="new-password"></p>
      <button>${t(lang, "Create an account")}</button></form><p><a href="/login">${t(lang, "Sign in")}</a></p></section>`, { lang });
  }

  // ---- account email (src/mail.js): confirm the address, forgotten password, invited users choose a password
  if (path === "/verify" && req.method === "GET" && url.searchParams.get("token")) {
    const { takeToken } = await import("./mail.js");
    const tk = await takeToken(env, url.searchParams.get("token"), ["verify"], now, true);
    if (tk?.userRow) await env.DB.prepare("UPDATE users SET email_verified=COALESCE(email_verified, ?) WHERE id=?").bind(now.toISOString(), tk.user).run();
    return page(t(lang, "Email"), `<section style="max-width:420px;margin:40px auto">${tk ? `<p class="ok">${t(lang, "Thank you — your email is confirmed.")}</p>`
      : `<p class="bad">${t(lang, "This link has expired or was already used.")}</p>`}<p><a class="btn" href="/">${t(lang, "Back to my account")}</a></p></section>`, { lang });
  }
  if (path === "/forgot") {
    let msg = "";
    if (req.method === "POST") {
      const f = await form(req);
      const u = await env.DB.prepare("SELECT * FROM users WHERE email = ?").bind((f.email || "").toLowerCase()).first();
      if (u) { const { sendLink } = await import("./mail.js"); await sendLink(env, u, "reset", now); }
      // the same answer whether or not the address has an account (nobody can probe for accounts)
      msg = `<p class="ok">${t(lang, "If an account uses this email, we have sent it a link to choose a new password. It works for 1 hour.")}</p>`;
    }
    return page(t(lang, "Forgot your password?"), `<section style="max-width:420px;margin:40px auto"><h2>${t(lang, "Forgot your password?")}</h2>${msg}
      <form method="post"><p><input name="email" type="email" placeholder="${t(lang, "Email")}" required autocomplete="username"></p>
      <button>${t(lang, "Send me a link")}</button></form><p><a href="/login">${t(lang, "Sign in")}</a></p></section>`, { lang });
  }
  if (path === "/password") {
    const { takeToken } = await import("./mail.js");
    const tokv = url.searchParams.get("token") || "";
    let msg = "";
    if (req.method === "POST") {
      const f = await form(req);
      if ((f.password || "").length < 10) msg = `<p class="bad">${t(lang, "At least 10 characters.")}</p>`;
      else {
        const tk = await takeToken(env, tokv, ["reset", "invite"], now, true);
        if (!tk?.userRow) msg = `<p class="bad">${t(lang, "This link has expired or was already used.")}</p>`;
        else {
          // the link proves the address; every open portal session of this user ends
          await env.DB.batch([
            env.DB.prepare("UPDATE users SET pw_hash=?, failed=0, locked_until=NULL, email_verified=COALESCE(email_verified, ?) WHERE id=?")
              .bind(await hashPassword(f.password), now.toISOString(), tk.user),
            env.DB.prepare("DELETE FROM sessions WHERE user=?").bind(tk.user),
            env.DB.prepare("UPDATE email_tokens SET used=? WHERE user=? AND kind IN ('reset','invite') AND used IS NULL").bind(now.toISOString(), tk.user),
          ]);
          return page(t(lang, "Password"), `<section style="max-width:420px;margin:40px auto"><p class="ok">${t(lang, "Your new password is saved. Sign in with it here and in the app.")}</p>
            <p><a class="btn" href="/login">${t(lang, "Sign in")}</a></p></section>`, { lang });
        }
      }
    }
    if (!(await takeToken(env, tokv, ["reset", "invite"], now, false)))
      return page(t(lang, "Password"), `<section style="max-width:420px;margin:40px auto"><p class="bad">${t(lang, "This link has expired or was already used.")}</p>
        <p><a href="/forgot">${t(lang, "Send me a new link")}</a></p></section>`, { lang });
    return page(t(lang, "Choose a new password"), `<section style="max-width:420px;margin:40px auto"><h2>${t(lang, "Choose a new password")}</h2>${msg}
      <form method="post" action="/password?token=${esc(tokv)}"><p><input name="password" type="password" placeholder="${t(lang, "Password (10+ characters)")}" required autocomplete="new-password"></p>
      <button>${t(lang, "Save")}</button></form></section>`, { lang });
  }

  if (path === "/login") {
    let msg = "";
    if (req.method === "POST") {
      const f = await form(req);
      const { user: u, locked } = await passwordLogin(env, f.email, f.password, now);
      if (locked) msg = t(lang, "Too many attempts — try again in 15 minutes.");
      else if (u) {
        const tok = rand(32);
        const exp = new Date(now.getTime() + SESSION_DAYS * 86400000).toISOString();
        await env.DB.batch([
          env.DB.prepare("INSERT INTO sessions(token_hash, user, expires) VALUES(?,?,?)").bind(await sha256(tok), u.id, exp),
          env.DB.prepare("UPDATE users SET failed=0, locked_until=NULL WHERE id=?").bind(u.id),
          env.DB.prepare("DELETE FROM sessions WHERE expires < ?").bind(now.toISOString()),
        ]);
        return redirect(u.role === "admin" ? "/admin" : "/", `lx_s=${tok}; Path=/; Max-Age=${SESSION_DAYS * 86400}; HttpOnly; Secure; SameSite=Lax`);
      } else msg = t(lang, "Wrong email or password.");
    }
    return page(t(lang, "Sign in"), `<section style="max-width:380px;margin:40px auto"><h2>${t(lang, "Sign in")}</h2>${msg ? `<p class="bad">${esc(msg)}</p>` : ""}
      <form method="post"><p><input name="email" type="email" placeholder="${t(lang, "Email")}" required autocomplete="username"></p>
      <p><input name="password" type="password" placeholder="${t(lang, "Password")}" required autocomplete="current-password"></p>
      <button>${t(lang, "Sign in")}</button></form><p class="muted"><a href="/signup">${t(lang, "Create an account")}</a> · <a href="/forgot">${t(lang, "Forgot your password?")}</a></p></section>`, { lang });
  }

  const user = await currentUser(req, env, now);
  if (!user) return redirect("/login");
  if (path === "/logout" && req.method === "POST") {
    const m = (req.headers.get("cookie") || "").match(/lx_s=([0-9a-f]{64})/);
    if (m) await env.DB.prepare("DELETE FROM sessions WHERE token_hash = ?").bind(await sha256(m[1])).run();
    return redirect("/login", "lx_s=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax");
  }
  if (path.startsWith("/admin")) {
    if (user.role !== "admin") return new Response("forbidden", { status: 403 });
    return admin(req, env, url, user, now, origin);
  }
  if (!user.customer) return redirect("/admin");
  const cust = await env.DB.prepare("SELECT * FROM customers WHERE id = ?").bind(user.customer).first();

  // licence download (the customer's own, not revoked)
  let m = path.match(/^\/licence\/([\w.-]+)\.lexilic$/);
  if (m) {
    const l = await env.DB.prepare("SELECT * FROM licences WHERE id = ? AND customer = ?").bind(m[1], user.customer).first();
    if (!l) return new Response("not found", { status: 404 });
    return new Response(JSON.stringify(JSON.parse(l.doc), null, 1), { headers: {
      "content-type": "application/json", "content-disposition": `attachment; filename="${l.id}.lexilic"` } });
  }

  // buy AI credits → PayWay checkout (the form posts straight to ABA; nothing is credited here)
  if (path === "/buy" && req.method === "POST") {
    const f = await form(req);
    const { apps } = await customerData(env, user.customer, now);
    if (!apps[f.app]?.credits?.ai) return new Response("this licence has no AI for that app", { status: 400 });
    if (!env.ABA_MERCHANT_ID || !env.ABA_API_KEY) return page("ABA", `<p class="bad">ABA PayWay is not set up yet — contact Lexi Core.</p>`, { lang, user });
    const topup = JSON.parse(env.TOPUP || '{"usd": 15, "credits": 10000, "days": 365}');
    const tran_id = ("LX" + now.getTime().toString(36) + rand(3)).slice(0, 20);
    const amount = Number(topup.usd).toFixed(2), currency = "USD";
    await env.DB.prepare("INSERT INTO payments(tran_id, customer, app, user, kind, credits, amount, currency, status, created) VALUES(?,?,?,?,?,?,?,?,?,?)")
      .bind(tran_id, user.customer, f.app, user.id, "ai-topup", topup.credits, amount, currency, "pending", now.toISOString()).run();
    const req_time = abaTime(now), email = user.email;
    const return_url = `${origin}/aba/pushback`, continue_success_url = `${origin}/payment/${tran_id}`;
    // the purchase hash covers every field in PayWay's order; fields we do not send are empty strings
    const hash = await abaHash(env.ABA_API_KEY, req_time, env.ABA_MERCHANT_ID, tran_id, amount, "", "", "", "", "", "", email, "", "purchase",
      "", return_url, "", continue_success_url, "", currency);
    const fields = { req_time, merchant_id: env.ABA_MERCHANT_ID, tran_id, amount, email, type: "purchase", return_url, continue_success_url, currency, hash };
    return page(t(lang, "Pay with ABA"), `<section><h2>${t(lang, "Pay with ABA")}</h2><p>${esc(topup.credits.toLocaleString())} ${t(lang, "credits")} · $${esc(amount)}</p>
      <form id="aba" method="post" action="${esc(abaBase(env))}/api/payment-gateway/v1/payments/purchase">
      ${Object.entries(fields).map(([k, v]) => `<input type="hidden" name="${esc(k)}" value="${esc(v)}">`).join("")}
      <button>${t(lang, "Pay with ABA")}</button></form></section>`, { lang, user });
  }

  m = path.match(/^\/payment\/([\w-]{1,20})$/);
  if (m) {
    let p = await env.DB.prepare("SELECT * FROM payments WHERE tran_id = ? AND customer = ?").bind(m[1], user.customer).first();
    if (!p) return new Response("not found", { status: 404 });
    if (p.status === "pending") p = await settle(env, p.tran_id, now);
    const msg = p.status === "paid" ? `<p class="ok">${t(lang, p.kind === "sub-addpcs" ? "Payment received — the extra PCs can sign in now." : p.kind?.startsWith("sub-") ? "Payment received — Pro is on. Sign in with this email in the app (Settings → Licence)." : "Payment received — the credits are ready.")}</p>`
      : p.status === "failed" ? `<p class="bad">${t(lang, "Failed")}</p>` : `<p>${t(lang, "Waiting for ABA to confirm the payment…")}</p><meta http-equiv="refresh" content="5">`;
    return page(t(lang, "Payments"), `<section>${msg}<p><a class="btn ghost" href="/">${t(lang, "Back to my account")}</a></p></section>`, { lang, user });
  }

  if (path === "/verify/resend" && req.method === "POST") {
    const { sendLink } = await import("./mail.js");
    const hour = new Date(now.getTime() - 3600e3).toISOString();
    const n = (await env.DB.prepare("SELECT COUNT(*) AS n FROM email_tokens WHERE user=? AND kind='verify' AND created > ?").bind(user.id, hour).first()).n;
    if (!user.email_verified && n < 3) await sendLink(env, user, "verify", now);
    return redirect("/?sent=1");
  }
  // ---- Pro subscription (account.js): start / renew with ABA, cancel, resume, sign a PC out
  if (path === "/subscribe" && req.method === "POST") {
    if (!user.email_verified) return page(t(lang, "Email"), `<section><p class="bad">${t(lang, "Confirm your email first — we sent you a link when you created the account.")}</p>
      <form method="post" action="/verify/resend"><button>${t(lang, "Send the link again")}</button></form></section>`, { lang, user });
    const f = await form(req);
    if (!SUB_APPS.includes(f.app)) return new Response("unknown app", { status: 400 });
    if (!env.ABA_MERCHANT_ID || !env.ABA_API_KEY) return page("ABA", `<p class="bad">ABA PayWay is not set up yet — contact Lexi Core.</p>`, { lang, user });
    const { startSubscription } = await import("./account.js");
    const go = await startSubscription(env, { user, app: f.app, pcs: f.pcs, billing: f.billing, now, origin });
    return page(t(lang, "Pay with ABA"), `<section><h2>${t(lang, "Pay with ABA")}</h2><p>${esc(appName(f.app))} Pro · ${esc(f.pcs)} ${t(lang, "PCs")} ·
      $${esc(go.amount)} ${f.billing === "year" ? t(lang, "a year") : t(lang, "a month")}</p>
      ${f.billing === "year" ? "" : `<p class="muted">${t(lang, "ABA saves your ABA account or card for the monthly payment. Cancel any time here.")}</p>`}
      <form method="post" action="${esc(go.action)}">${Object.entries(go.fields).map(([k, v]) => `<input type="hidden" name="${esc(k)}" value="${esc(v)}">`).join("")}
      <button>${t(lang, "Pay with ABA")}</button></form></section>`, { lang, user });
  }
  if (path === "/subscription/pcs" && req.method === "POST") {
    const f = await form(req);
    if (!SUB_APPS.includes(f.app)) return new Response("unknown app", { status: 400 });
    const { changePcs } = await import("./account.js");
    const r = await changePcs(env, { user, app: f.app, pcs: f.pcs, now, origin });
    const back = `<p><a href="/">${t(lang, "Back to the account")}</a></p>`;
    if (r.error) return page(t(lang, "Change PCs"), `<section><h2>${t(lang, "Change PCs")}</h2><p class="bad">${r.signed_in
      ? t(lang, "{n} PCs are signed in — sign some out below first, then try again.").replace("{n}", esc(r.signed_in)) : t(lang, "No paid subscription yet — subscribe first.")}</p>${back}</section>`, { lang, user });
    if (!r.pay) return redirect(`/?pcs=${r.done}`);
    if (!env.ABA_MERCHANT_ID || !env.ABA_API_KEY) return page("ABA", `<p class="bad">ABA PayWay is not set up yet — contact Lexi Core.</p>`, { lang, user });
    return page(t(lang, "Pay with ABA"), `<section><h2>${t(lang, "Add PCs")}</h2>
      <p>${esc(appName(f.app))} Pro · ${esc(r.from)} → <b>${esc(r.pcs)} ${t(lang, "PCs")}</b></p>
      <p class="big">$${esc(r.amount)}</p>
      <p class="muted">${t(lang, "{x} more PCs for the {d} days left until {u} (of {t} days). From the next payment the full price is for {n} PCs.")
        .replace("{x}", esc(r.extra)).replace("{d}", esc(r.left)).replace("{u}", esc(r.until)).replace("{t}", esc(r.total)).replace("{n}", esc(r.pcs))}</p>
      <form method="post" action="${esc(r.action)}">${Object.entries(r.fields).map(([k, v]) => `<input type="hidden" name="${esc(k)}" value="${esc(v)}">`).join("")}
      <button>${t(lang, "Pay with ABA")}</button></form>${back}</section>`, { lang, user });
  }
  if ((path === "/subscription/cancel" || path === "/subscription/resume") && req.method === "POST") {
    const f = await form(req);
    await env.DB.prepare(`UPDATE subscriptions SET cancelled=?, status=CASE WHEN status='active' AND ? IS NOT NULL THEN 'cancelled' WHEN status='cancelled' AND ? IS NULL THEN 'active' ELSE status END WHERE customer=? AND app=?`)
      .bind(path.endsWith("cancel") ? now.toISOString() : null, path.endsWith("cancel") ? 1 : null, path.endsWith("cancel") ? 1 : null, user.customer, f.app).run();
    return redirect("/");
  }
  if (path === "/device/signout" && req.method === "POST") {
    const f = await form(req);
    await env.DB.prepare("UPDATE devices SET signed_out=? WHERE id=? AND customer=?").bind(now.toISOString(), f.id, user.customer).run();
    return redirect("/");
  }

  if (path !== "/") return new Response("not found", { status: 404 });
  const { apps, payments, subs, devices, today } = await customerData(env, user.customer, now);
  const topup = JSON.parse(env.TOPUP || '{"usd": 15, "credits": 10000, "days": 365}');
  const appBlocks = Object.entries(apps).map(([app, a]) => {
    const v = a.view;
    const state = v.state === "active" ? "" : v.state === "grace" ? ` <span class="bad">(${t(lang, "Expired")} — ${t(lang, "grace")})</span>` : ` <span class="bad">(${t(lang, "Expired")})</span>`;
    const c = a.credits;
    return `<section><h2>${esc(appName(app))} · ${esc(v.plan === "pro" ? "Pro" : v.plan)}</h2>
      <p>${esc(v.pcs)} ${t(lang, "PCs")} · ${t(lang, "until")} ${esc(v.expires)}${state}${a.licence ? ` · <a href="/licence/${esc(a.licence.id)}.lexilic">${t(lang, "Download licence file")}</a>` : ` · ${t(lang, "subscription")}`}</p>
      ${c.ai ? `<p class="big">${n0(c.included_left + c.bought_left)} ${t(lang, "AI credits")}</p>
      <p class="muted">${t(lang, "included")}: ${n0(c.included_left)} / ${n0(c.included)} ${t(lang, "left this month")} · ${t(lang, "top-up")}: ${n0(c.bought_left)}</p>
      <form method="post" action="/buy"><input type="hidden" name="app" value="${esc(app)}"><button>${t(lang, "Buy")} ${topup.credits.toLocaleString()} ${t(lang, "credits")} — $${esc(Number(topup.usd).toFixed(2))}</button>
      <span class="muted"> ${t(lang, "valid 12 months")}</span></form>
      ${a.months.length ? `<h2 style="margin-top:14px">${t(lang, "AI use by month")}</h2><table><tr><th>${t(lang, "Month")}</th><th>${t(lang, "Calls")}</th><th>${t(lang, "credits")}</th></tr>
        ${a.months.map((r) => `<tr><td>${esc(r.month)}</td><td>${r.calls}</td><td>${(r.credits || 0).toLocaleString("en-US", { maximumFractionDigits: 2 })}</td></tr>`).join("")}</table>` : ""}` : ""}
      </section>`;
  }).join("") || `<section><p>${t(lang, "No licence yet — contact Lexi Core.")}</p></section>`;
  const P = JSON.parse(env.PLANS || '{"pro": {"month": 20, "year": 240, "ai_credits_month": 5000}}').pro;
  const subBlocks = SUB_APPS.map((app) => {
    const sub = subs.find((x) => x.app === app);
    const ds = devices.filter((d) => d.app === app);
    const live = sub && sub.paid_until && sub.paid_until >= today && ["active", "past_due", "cancelled"].includes(sub.status);
    // live: change the number of PCs (more = part of the period now, fewer = from the next payment);
    // a new payment for the whole period only for yearly renewal, or a monthly one with no saved ABA account
    const subscribe = (label) => `<form method="post" action="/subscribe" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      <input type="hidden" name="app" value="${esc(app)}"><label>${t(lang, "PCs")} <input name="pcs" type="number" min="1" max="500" value="${esc(sub?.pcs_next || sub?.pcs || 1)}" style="width:80px"></label>
      <select name="billing" style="width:auto"><option value="month">$${P.month} ${t(lang, "per PC a month")}</option><option value="year"${sub?.billing === "year" ? " selected" : ""}>$${P.year} ${t(lang, "per PC a year")}</option></select>
      <button>${label}</button></form>`;
    const change = `<form method="post" action="/subscription/pcs" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:8px">
      <input type="hidden" name="app" value="${esc(app)}"><label>${t(lang, "PCs")} <input name="pcs" type="number" min="1" max="500" value="${esc(sub?.pcs || 1)}" style="width:80px"></label>
      <button>${t(lang, "Change PCs")}</button></form>
      <p class="muted">${t(lang, "More PCs: you pay now only for the days left of this period. Fewer PCs: from the next payment.")}</p>`;
    const offer = !live ? subscribe(t(lang, "Subscribe with ABA"))
      : change + (sub.billing === "year" ? subscribe(t(lang, "Renew for a year")) : !sub.pwt ? subscribe(t(lang, "Pay the next month now")) : "");
    const state = !sub || !live ? (sub?.status === "lapsed" ? `<p class="bad">${t(lang, "The monthly payment did not go through three times — subscribe again to continue Pro.")}</p>` : "")
      : `<p><b>Pro</b> · ${esc(sub.pcs)} ${t(lang, "PCs")} · ${t(lang, "paid until")} ${esc(sub.paid_until)}
         ${sub.status === "cancelled" ? ` · <span class="bad">${t(lang, "cancelled — ends then")}</span>` : sub.billing === "month" ? (sub.pwt ? ` · ${t(lang, "renews automatically")}${sub.card ? ` (${esc(sub.card)})` : ""}` : ` · <span class="bad">${t(lang, "no saved payment — subscribe again before it ends")}</span>`) : ""}
         ${sub.status === "past_due" ? ` · <span class="bad">${t(lang, "the last payment failed — ABA tries again tomorrow")}</span>` : ""}
         ${sub.pcs_next && sub.pcs_next !== sub.pcs ? ` · ${t(lang, "from the next payment")}: ${esc(sub.pcs_next)} ${t(lang, "PCs")}` : ""}</p>
         <form class="inline" method="post" action="/subscription/${sub.status === "cancelled" ? "resume" : "cancel"}"><input type="hidden" name="app" value="${esc(app)}">
         ${sub.billing === "month" ? `<button class="ghost">${sub.status === "cancelled" ? t(lang, "Keep the subscription") : t(lang, "Cancel the subscription")}</button>` : ""}</form>`;
    const devs = ds.length ? `<h2 style="margin-top:14px">${t(lang, "PCs signed in")} (${ds.reduce((n, d) => n + (d.kind === "hub" ? (sub?.pcs || 1) : 1), 0)} / ${esc(sub?.pcs || 0)})</h2><table>
      ${ds.map((d) => `<tr><td>${esc(d.name)}${d.kind === "hub" ? " · Lexi Hub" : ""}</td><td class="muted">${t(lang, "last seen")} ${esc((d.last_seen || "").slice(0, 10))}</td>
        <td><form class="inline" method="post" action="/device/signout"><input type="hidden" name="id" value="${esc(d.id)}"><button class="ghost">${t(lang, "Sign this PC out")}</button></form></td></tr>`).join("")}</table>` : "";
    return `<section><h2>${esc(appName(app))} Pro — ${t(lang, "subscription")}</h2>${state}${offer}
      <p class="muted">${t(lang, "Each PC signs in with this email in Settings → Licence. {n} AI credits per PC a month are included.").replace("{n}", n0(P.ai_credits_month))}</p>${devs}</section>`;
  }).join("");
  const st = { paid: t(lang, "Paid"), pending: t(lang, "Waiting for payment"), failed: t(lang, "Failed") };
  const verifyBanner = user.email_verified ? "" : `<section style="border-color:#E8C46B;background:#FFF8E6"><p>${t(lang, "Confirm your email: we sent a link to {e}. You need it to subscribe and to reset a forgotten password.").replace("{e}", esc(user.email))}</p>
    ${url.searchParams.get("sent") ? `<p class="ok">${t(lang, "Sent — check your inbox (and spam).")}</p>` : ""}<form method="post" action="/verify/resend"><button class="ghost">${t(lang, "Send the link again")}</button></form></section>`;
  const pcsMsg = { now: t(lang, "Done — the extra PCs can sign in now."), later: t(lang, "Done — the new number of PCs starts with the next payment."), same: "" }[url.searchParams.get("pcs")] || "";
  return page(cust?.name || "", `<h1>${esc(cust?.name || "")}</h1>${pcsMsg ? `<p class="ok">${pcsMsg}</p>` : ""}${verifyBanner}${subBlocks}<h2>${t(lang, "Licences")}</h2>${appBlocks}
    ${payments.length ? `<section><h2>${t(lang, "Payments")}</h2><table><tr><th>${t(lang, "Date")}</th><th>${t(lang, "Amount")}</th><th>${t(lang, "Details")}</th><th>${t(lang, "Status")}</th></tr>
    ${payments.map((p) => `<tr><td>${esc(p.created.slice(0, 10))}</td><td>$${esc(p.amount)}</td><td>${p.kind === "sub-addpcs" ? `Pro · ${esc(p.credits)} → ${esc(p.pcs)} ${t(lang, "PCs")} · ${t(lang, "rest of the period")}` : p.kind?.startsWith("sub-") ? `Pro · ${esc(p.pcs)} ${t(lang, "PCs")} · ${p.months === 12 ? t(lang, "1 year") : t(lang, "1 month")}` : `${(p.credits || 0).toLocaleString()} ${t(lang, "credits")}`} · ${esc(appName(p.app))}</td><td>${esc(st[p.status] || p.status)}</td></tr>`).join("")}</table></section>` : ""}
    <p class="muted">${t(lang, "Prices include the AI service; credits never expire before 12 months.")}</p>`, { lang, user });
}

// ---------------------------------------------------------------- admin (Lexi Core staff)
async function admin(req, env, url, user, now, origin) {
  const path = url.pathname;
  const PRICES = JSON.parse(env.PRICES || "{}");
  const cost = (r) => { const p = PRICES[r.model] || { in: 0, out: 0 }; return ((r.in_tok || 0) * p.in + (r.out_tok || 0) * p.out) / 1e6; };
  const P = (title, body, msg = "") => page(title, `${msg}${body}`, { user, admin: true });
  const say = (s, ok = true) => `<p class="${ok ? "ok" : "bad"}">${esc(s)}</p>`;
  if (path.startsWith("/admin/crashes")) {   // v1.30: crash reports from the apps (src/crash.js)
    const { crashAdmin } = await import("./crash.js");
    const out = await crashAdmin(req, env, url, path, P, say, form, redirect);
    if (out) return out;
  }

  if (path === "/admin" || path === "/admin/") {
    let msg = "";
    if (req.method === "POST") {
      const f = await form(req);
      if (!/^[a-z0-9][a-z0-9-]{1,40}$/.test(f.id || "") || !f.name) msg = say("Customer id: lower-case letters, digits and -; name required.", false);
      else {
        await env.DB.prepare("INSERT OR IGNORE INTO customers(id, name, created) VALUES(?,?,?)").bind(f.id, f.name, now.toISOString()).run();
        return redirect(`/admin/c/${f.id}`);
      }
    }
    const month = period(now);
    const rows = (await env.DB.prepare(`SELECT c.id, c.name,
        (SELECT COUNT(*) FROM licences l WHERE l.customer = c.id) AS licences,
        (SELECT COALESCE(SUM(credits),0) FROM calls k WHERE k.customer = c.id AND substr(k.ts,1,7) = ?) AS credits
      FROM customers c ORDER BY c.name`).bind(month).all()).results;
    const calls = (await env.DB.prepare("SELECT customer, model, in_tok, out_tok, credits FROM calls WHERE substr(ts,1,7) = ?").bind(month).all()).results;
    const costBy = {}, credBy = {};
    for (const r of calls) { costBy[r.customer] = (costBy[r.customer] || 0) + cost(r); credBy[r.customer] = (credBy[r.customer] || 0) + (r.credits || 0); }
    const totCost = Object.values(costBy).reduce((a, b) => a + b, 0), totCred = Object.values(credBy).reduce((a, b) => a + b, 0);
    const { signerCert } = await import("./account.js");
    const cert = signerCert(env);
    const certDays = cert ? Math.floor((Date.parse(cert.expires + "T23:59:59Z") - now) / 86400000) : null;
    const certLine = !cert ? say("No online signing certificate (SIGNER_CERT): the app cannot sign in for Pro. Make one with scripts/issue-licence.py --signer.", false)
      : certDays < 30 ? say(`The online signing certificate ${cert.id} ends in ${certDays} days (${cert.expires}) — make a new one with scripts/issue-licence.py --signer and set SIGNER_CERT + SIGNER_KEY.`, false)
      : `<p class="muted">Online signing certificate ${esc(cert.id)} until ${esc(cert.expires)} · licences up to ${esc(cert.max_days)} days</p>`;
    const subCount = (await env.DB.prepare("SELECT COUNT(*) AS n, COALESCE(SUM(pcs),0) AS pcs FROM subscriptions WHERE status IN ('active','past_due','cancelled') AND paid_until >= ?").bind(now.toISOString().slice(0, 10)).first());
    const crashes = await env.DB.prepare("SELECT COUNT(*) AS n FROM crash_groups WHERE status != 'resolved'").first();
    return P("Customers", `<h1>Customers</h1>${certLine}<p><a href="/admin/crashes">Crash reports</a>${crashes?.n ? ` · <b class="bad">${crashes.n} not fixed</b>` : ""}</p><p>Paid subscriptions: <b>${subCount.n}</b> (${subCount.pcs} PCs)</p>
      <section><h2>This month (${esc(month)})</h2><p>AI credits used: <b>${totCred.toLocaleString()}</b> (= $${(totCred * 0.0015).toFixed(2)} at the credit price) ·
      Gemini cost: <b>$${totCost.toFixed(totCost < 1 ? 4 : 2)}</b>${totCost ? ` · margin ${(((totCred * 0.0015) / totCost - 1) * 100).toFixed(0)} %` : ""}</p></section>
      <section><table><tr><th>Customer</th><th>Licences</th><th>Credits this month</th><th>Gemini cost</th></tr>
      ${rows.map((r) => `<tr><td><a href="/admin/c/${esc(r.id)}">${esc(r.name)}</a> <span class="muted">${esc(r.id)}</span></td><td>${r.licences}</td>
        <td>${(r.credits || 0).toLocaleString()}</td><td>$${(costBy[r.id] || 0).toFixed(4)}</td></tr>`).join("")}</table></section>
      <section><h2>New customer</h2><form method="post"><p><input name="id" placeholder="id (as in the licence: customer.id), e.g. mot" required></p>
      <p><input name="name" placeholder="Name" required></p><button>Create</button></form></section>`, msg);
  }

  const m = path.match(/^\/admin\/c\/([a-z0-9-]+)(\/[a-z-]+)?$/);
  if (!m) return new Response("not found", { status: 404 });
  const cid = m[1], action = m[2] || "";
  const cust = await env.DB.prepare("SELECT * FROM customers WHERE id = ?").bind(cid).first();
  if (!cust) return new Response("not found", { status: 404 });
  let msg = "";
  if (req.method === "POST") {
    const f = await form(req);
    if (action === "/licence") {
      let doc;
      try { doc = JSON.parse(f.doc || ""); } catch { doc = null; }
      if (!doc || !(await verifyLicence(doc, env.LICENCE_PUBKEY))) msg = say("Not a licence signed with the Lexi Core key — upload the file issue-licence.py wrote, unchanged.", false);
      else if ((doc.customer?.id || doc.id) !== cid) msg = say(`This licence is for customer "${doc.customer?.id}", not "${cid}".`, false);
      else {
        await env.DB.prepare("INSERT OR REPLACE INTO licences(id, customer, doc, issued, uploaded) VALUES(?,?,?,?,?)")
          .bind(doc.id, cid, JSON.stringify(doc), doc.issued || "", now.toISOString()).run();
        await env.DB.prepare("DELETE FROM revoked WHERE licence_id = ?").bind(doc.id).run();
        msg = say(`Licence ${doc.id} saved: ${Object.keys(doc.apps).join(", ")}. The customer can download it now.`);
      }
    } else if (action === "/revoke") {
      await env.DB.prepare("INSERT OR REPLACE INTO revoked(licence_id, at, reason) VALUES(?,?,?)").bind(f.id, now.toISOString(), f.reason || "").run();
      msg = say(`Licence ${f.id} revoked: AI calls with it stop at once. Stations keep their offline licence until it expires.`);
    } else if (action === "/user") {
      if (!f.email || (f.password && f.password.length < 10)) msg = say("Email, and a password of at least 10 characters — or no password to email an invitation.", false);
      else {
        const exists = await env.DB.prepare("SELECT 1 FROM users WHERE email = ?").bind(f.email.toLowerCase()).first();
        if (exists) msg = say("That email already has an account.", false);
        else {
          const uid = "u" + rand(6);
          await env.DB.prepare("INSERT INTO users(id, customer, email, name, pw_hash, role, created) VALUES(?,?,?,?,?,?,?)")
            .bind(uid, cid, f.email.toLowerCase(), f.name || "", await hashPassword(f.password || rand(24)), "customer", now.toISOString()).run();
          if (f.password) msg = say(`Account created for ${f.email}. Send them the password another way (phone, Telegram), not by email.`);
          else {
            const { sendLink } = await import("./mail.js");
            const ok = await sendLink(env, { id: uid, email: f.email.toLowerCase() }, "invite", now);
            msg = say(ok ? `Account created; ${f.email} was emailed a link to choose their password (valid 7 days).` : `Account created, but the invitation email could not be sent — check the EMAIL binding.`, ok);
          }
        }
      }
    } else if (action === "/password") {
      if ((f.password || "").length < 10) msg = say("At least 10 characters.", false);
      else {
        await env.DB.batch([env.DB.prepare("UPDATE users SET pw_hash=?, failed=0, locked_until=NULL WHERE id=? AND customer=?").bind(await hashPassword(f.password), f.id, cid),
                            env.DB.prepare("DELETE FROM sessions WHERE user=?").bind(f.id)]);
        msg = say("Password changed; the user's sessions were ended.");
      }
    } else if (action === "/reset-link") {
      const u = await env.DB.prepare("SELECT * FROM users WHERE id=? AND customer=?").bind(f.id, cid).first();
      const { sendLink } = await import("./mail.js");
      const ok = u && (await sendLink(env, u, "reset", now));
      msg = say(ok ? `A link to choose a new password was emailed to ${u.email} (valid 1 hour).` : "Not sent (too many links this hour, or the email could not be sent).", !!ok);
    } else if (action === "/topup") {
      const n = parseInt(f.credits, 10);
      if (!f.app || !(n > 0)) msg = say("App and a positive number of credits.", false);
      else {
        await env.DB.prepare("INSERT INTO topups(customer, app, credits, used, bought, expires, payment_ref) VALUES(?,?,?,0,?,?,?)")
          .bind(cid, f.app, n, now.toISOString().slice(0, 10), f.expires || new Date(now.getTime() + 365 * 86400000).toISOString().slice(0, 10),
                (f.ref ? "MANUAL-" + f.ref : "MANUAL-" + rand(4)).slice(0, 60)).run();
        msg = say(`${n.toLocaleString()} credits added to ${f.app}.`);
      }
    } else if (action === "/sub") {
      // invoiced or corrected subscriptions: Lexi Core sets them by hand (payments by ABA set them by themselves)
      if (!SUB_APPS.includes(f.app) || !/^\d{4}-\d\d-\d\d$/.test(f.paid_until || "") || !(parseInt(f.pcs, 10) > 0)) msg = say("App, PCs and paid-until date (YYYY-MM-DD).", false);
      else {
        const P = JSON.parse(env.PLANS || '{"pro": {"month": 20, "year": 240, "ai_credits_month": 5000}}').pro;
        await env.DB.prepare(`INSERT INTO subscriptions(customer, app, plan, pcs, billing, status, paid_until, ai_credits_month, ctid, created, note)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(customer, app) DO UPDATE SET pcs=excluded.pcs, billing=excluded.billing, status=excluded.status,
            paid_until=excluded.paid_until, note=excluded.note, retries=0, cancelled=CASE WHEN excluded.status='cancelled' THEN COALESCE(cancelled, ?) ELSE NULL END`)
          .bind(cid, f.app, "pro", parseInt(f.pcs, 10), f.billing === "year" ? "year" : "month", f.status || "active", f.paid_until, P.ai_credits_month,
                ("C" + rand(8)).slice(0, 24), now.toISOString(), (f.note || "").slice(0, 200), now.toISOString()).run();
        msg = say(`${f.app}: ${f.pcs} PCs, ${f.status || "active"} until ${f.paid_until}.`);
      }
    } else if (action === "/device-out") {
      await env.DB.prepare("UPDATE devices SET signed_out=? WHERE id=? AND customer=?").bind(now.toISOString(), f.id, cid).run();
      msg = say("PC signed out: its seat is free and its AI calls stop now.");
    } else if (action === "/check") {
      const p = await settle(env, f.tran_id, now);
      msg = say(`Payment ${f.tran_id}: ${p?.status} (ABA: ${p?.aba_status ?? "—"})`, p?.status === "paid");
    }
  }
  const lics = (await env.DB.prepare("SELECT l.*, r.at AS revoked_at FROM licences l LEFT JOIN revoked r ON r.licence_id = l.id WHERE l.customer = ? ORDER BY issued DESC").bind(cid).all()).results;
  const users = (await env.DB.prepare("SELECT id, email, name, role, created, locked_until, email_verified FROM users WHERE customer = ?").bind(cid).all()).results;
  const pays = (await env.DB.prepare("SELECT * FROM payments WHERE customer = ? ORDER BY created DESC LIMIT 50").bind(cid).all()).results;
  const tops = (await env.DB.prepare("SELECT * FROM topups WHERE customer = ? ORDER BY bought DESC LIMIT 50").bind(cid).all()).results;
  const usage = (await env.DB.prepare("SELECT app, substr(ts,1,7) AS month, COUNT(*) AS calls, SUM(credits) AS credits, model, SUM(in_tok) AS in_tok, SUM(out_tok) AS out_tok FROM calls WHERE customer = ? GROUP BY app, month, model ORDER BY month DESC LIMIT 36").bind(cid).all()).results;
  const subs = (await env.DB.prepare("SELECT * FROM subscriptions WHERE customer = ?").bind(cid).all()).results;
  const devs = (await env.DB.prepare("SELECT * FROM devices WHERE customer = ? ORDER BY signed_out IS NOT NULL, last_seen DESC LIMIT 100").bind(cid).all()).results;
  return P(cust.name, `<p><a href="/admin">← Customers</a></p><h1>${esc(cust.name)} <span class="muted">${esc(cid)}</span></h1>
    <section><h2>Subscriptions</h2><table><tr><th>App</th><th>PCs</th><th>Billing</th><th>Status</th><th>Paid until</th><th>Saved payment</th><th>Note</th></tr>
    ${subs.map((x) => `<tr><td>${esc(x.app)}</td><td>${esc(x.pcs)}${x.pcs_next ? ` → ${esc(x.pcs_next)}` : ""}</td><td>${esc(x.billing)}</td><td>${esc(x.status)}${x.retries ? ` (${x.retries} failed)` : ""}</td>
      <td>${esc(x.paid_until || "—")}</td><td>${x.pwt ? esc(x.card || "token") : "—"}</td><td class="muted">${esc(x.note || "")}</td></tr>`).join("")}</table>
    <form method="post" action="/admin/c/${esc(cid)}/sub" style="margin-top:10px"><select name="app" style="width:auto">${SUB_APPS.map((a) => `<option>${esc(a)}</option>`).join("")}</select>
      <input name="pcs" placeholder="PCs" required style="width:70px"> <select name="billing" style="width:auto"><option>month</option><option>year</option></select>
      <select name="status" style="width:auto"><option>active</option><option>cancelled</option><option>lapsed</option></select>
      <input name="paid_until" placeholder="paid until YYYY-MM-DD" required style="width:170px"> <input name="note" placeholder="note (invoice no.)" style="width:160px"> <button>Set subscription</button></form></section>
    <section><h2>PCs signed in</h2><table>${devs.map((d) => `<tr><td>${esc(d.name)}${d.kind === "hub" ? " · hub" : ""}</td><td>${esc(d.app)}</td><td class="muted">${esc(d.install.slice(0, 8))}…</td>
      <td>last seen ${esc((d.last_seen || "").slice(0, 16))}</td><td>${d.signed_out ? `<span class="muted">signed out ${esc(d.signed_out.slice(0, 10))}</span>` : `<form class="inline" method="post" action="/admin/c/${esc(cid)}/device-out"><input type="hidden" name="id" value="${esc(d.id)}"><button class="ghost">Sign out</button></form>`}</td></tr>`).join("")}</table></section>
    <section><h2>Licences</h2><table><tr><th>Id</th><th>Apps</th><th>Issued</th><th></th></tr>
    ${lics.map((l) => { const d = JSON.parse(l.doc); return `<tr><td>${esc(l.id)}</td><td>${Object.entries(d.apps).map(([a, e]) => `${esc(a)}: ${esc(e.plan)}, ${esc(e.pcs)} PCs, until ${esc(e.expires)}, ${esc(e.ai_credits_month || 0)} credits/PC/month`).join("<br>")}</td>
      <td>${esc(l.issued)}</td><td>${l.revoked_at ? `<span class="bad">revoked ${esc(l.revoked_at.slice(0, 10))}</span>` : `<form class="inline" method="post" action="/admin/c/${esc(cid)}/revoke"><input type="hidden" name="id" value="${esc(l.id)}"><input name="reason" placeholder="reason" style="width:120px"> <button class="ghost">Revoke</button></form>`}</td></tr>`; }).join("")}</table>
    <form method="post" action="/admin/c/${esc(cid)}/licence"><p class="muted">Paste a licence file made with <code>scripts/issue-licence.py</code> (signed offline; this portal cannot sign).</p>
    <textarea name="doc" rows="5" placeholder='{"lexi_licence": 1, …}'></textarea><p><button>Save licence</button></p></form></section>
    <section><h2>Users</h2><table>${users.map((u) => `<tr><td>${esc(u.email)}</td><td>${esc(u.name)}</td><td>${u.locked_until && u.locked_until > now.toISOString() ? '<span class="bad">locked</span>' : ""}</td>
      <td>${u.email_verified ? '<span class="ok">confirmed</span>' : '<span class="muted">not confirmed</span>'}</td>
      <td><form class="inline" method="post" action="/admin/c/${esc(cid)}/reset-link"><input type="hidden" name="id" value="${esc(u.id)}"><button class="ghost">Email a reset link</button></form>
      <form class="inline" method="post" action="/admin/c/${esc(cid)}/password"><input type="hidden" name="id" value="${esc(u.id)}"><input name="password" type="password" placeholder="new password" style="width:160px"> <button class="ghost">Set</button></form></td></tr>`).join("")}</table>
    <form method="post" action="/admin/c/${esc(cid)}/user" style="margin-top:10px"><input name="email" type="email" placeholder="email" required style="width:220px"> <input name="name" placeholder="name" style="width:160px">
      <input name="password" type="password" placeholder="password (empty = email an invite)" style="width:230px"> <button>Add user</button></form></section>
    <section><h2>AI use</h2><table><tr><th>Month</th><th>App</th><th>Model</th><th>Calls</th><th>Credits</th><th>Gemini cost</th></tr>
    ${usage.map((r) => `<tr><td>${esc(r.month)}</td><td>${esc(r.app)}</td><td>${esc(r.model)}</td><td>${r.calls}</td><td>${(r.credits || 0).toLocaleString()}</td><td>$${cost(r).toFixed(4)}</td></tr>`).join("")}</table></section>
    <section><h2>Top-ups</h2><table>${tops.map((x) => `<tr><td>${esc(x.bought)}</td><td>${esc(x.app)}</td><td>${(x.credits || 0).toLocaleString()} (${(x.used || 0).toLocaleString()} used)</td><td>until ${esc(x.expires)}</td><td class="muted">${esc(x.payment_ref)}</td></tr>`).join("")}</table>
    <form method="post" action="/admin/c/${esc(cid)}/topup" style="margin-top:10px"><input name="app" placeholder="app, e.g. lexi-digital-scan" required style="width:220px"> <input name="credits" placeholder="credits" required style="width:110px">
      <input name="ref" placeholder="reference (invoice, ABA ref)" style="width:200px"> <button>Add credits</button></form></section>
    <section><h2>Payments</h2><table>${pays.map((p) => `<tr><td>${esc(p.created.slice(0, 16))}</td><td>${esc(p.tran_id)}</td><td>$${esc(p.amount)}</td><td>${esc(p.app)}</td><td>${esc(p.status)}${p.aba_status ? ` · ABA ${esc(p.aba_status)}` : ""}</td>
      <td>${p.status === "pending" ? `<form class="inline" method="post" action="/admin/c/${esc(cid)}/check"><input type="hidden" name="tran_id" value="${esc(p.tran_id)}"><button class="ghost">Check with ABA</button></form>` : ""}</td></tr>`).join("")}</table></section>`, msg);
}

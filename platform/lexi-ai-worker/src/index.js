// Lexi AI service — Cloudflare Worker shared by every Lexi Core app (docs/LEXI_PLATFORM.md §3).
// Holds the Gemini key, checks the app's signed licence, meters each call from the REAL tokens:
//   credits = gemini_cost_usd × 1000, to 0.01   (1 credit = $0.0015 = $0.001 of Gemini cost × 1.5 — exactly cost + 50 %)
// and keeps each customer's monthly credits per app (included = ai_credits_month × pcs) + bought top-ups.
//
// Bindings (wrangler.toml): DB (D1), secrets GEMINI_KEY, vars LICENCE_PUBKEY (base64 Ed25519),
// MODELS (JSON {tier: model}), PRICES (JSON {model: {in, out}} USD per 1M tokens), GEMINI_BASE (optional).
// Storage is D1 (`d1Store`); tests and dev-server.mjs run the same SQL on Node's SQLite (d1-shim.mjs).

import { GRACE_DAYS, b64, canonical, verifyLicence, appEntry, period, creditsFor, d1Store, BATCH_MAX } from "./lib.js";

function json(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

async function spend(st, customer, app, b, credits) {
  let rest = credits;
  const fromInc = Math.min(rest, b.included_left);
  rest -= fromInc;
  const use = [];
  for (const t of b.tops) {
    if (rest <= 0) break;
    const n = Math.min(rest, t.credits - t.used);
    if (n > 0) { use.push([t.id, n]); rest -= n; }
  }
  await st.charge(customer, app, b.period, fromInc + rest, use);
}

async function balance(st, customer, app, included, now) {
  const p = period(now);
  const used = await st.used(customer, app, p);
  const tops = await st.topups(customer, app, now.toISOString().slice(0, 10));
  const bought = tops.reduce((s, t) => s + Math.max(0, t.credits - t.used), 0);
  const incLeft = Math.max(0, included - used);
  return { period: p, included, used_included: used, included_left: incLeft, bought_left: bought,
           credits_left: incLeft + bought, tops, period_end: nextMonth(now) };
}

function nextMonth(d) {
  const n = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1));
  return n.toISOString().slice(0, 10);
}

async function authorise(req, env) {
  const h = req.headers.get("authorization") || "";
  if (!h.startsWith("Lexi-Licence ")) return { err: json(401, { error: "send the licence: Authorization: Lexi-Licence <base64>" }) };
  let doc;
  try {
    doc = JSON.parse(new TextDecoder().decode(b64(h.slice(13))));
  } catch {
    return { err: json(401, { error: "unreadable licence" }) };
  }
  if (!(await verifyLicence(doc, env.LICENCE_PUBKEY))) return { err: json(403, { error: "licence signature not valid" }) };
  const st = d1Store(env.DB);
  if (await st.revoked(doc.id)) return { err: json(403, { error: "this licence was revoked — contact Lexi Core" }) };
  if (doc.device) {   // a subscription licence: the PC must still be signed in (signing out frees the seat at once)
    const d = await env.DB.prepare("SELECT signed_out FROM devices WHERE id = ?").bind(doc.device).first();
    if (!d || d.signed_out) return { err: json(403, { error: "this PC is signed out of the Lexi account — sign in again (Settings → Licence)" }) };
  }
  return { doc, st };
}

export default {
  // daily (wrangler.toml [triggers]): charge monthly subscriptions that are due with the saved ABA token
  async scheduled(event, env, ctx) {
    const { chargeDue } = await import("./account.js");
    ctx?.waitUntil ? ctx.waitUntil(chargeDue(env, env.now ? env.now() : new Date())) : await chargeDue(env, env.now ? env.now() : new Date());
  },
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname.startsWith("/v1/account/")) {
      const { accountApi } = await import("./account.js");
      return accountApi(req, env, env.now ? env.now() : new Date(), url.pathname.slice(12));
    }
    // v1.30: crash reports from the apps (opt-in, scrubbed) — no licence needed, a Free station sends them too
    const cm = url.pathname.match(/^\/v1\/crash-reports\/([a-z0-9-]{2,40})$/);
    if (cm) {
      const { receiveCrash } = await import("./crash.js");
      return receiveCrash(req, env, env.now ? env.now() : new Date(), cm[1]);
    }
    // account.lexicoretech.com (customer portal) and ai.lexicoretech.com (/v1, the AI service) share this Worker + D1
    if (!url.pathname.startsWith("/v1/")) {
      const { portal } = await import("./portal.js");
      return portal(req, env);
    }
    const now = env.now ? env.now() : new Date();
    const MODELS = JSON.parse(env.MODELS), PRICES = JSON.parse(env.PRICES);
    const a = await authorise(req, env);
    if (a.err) return a.err;
    const { doc, st } = a;
    const customer = doc.customer?.id || doc.id;

    if (url.pathname === "/v1/credits" && req.method === "GET") {
      const app = url.searchParams.get("app") || "lexi-digital-scan";
      const ent = appEntry(doc, app, now);
      if (!ent.ok) return json(403, { error: ent.why });
      const b = await balance(st, customer, app, ent.included, now);
      return json(200, { credits_left: Math.round(b.credits_left * 100) / 100, included: b.included, included_left: Math.round(b.included_left * 100) / 100,
                         bought_left: Math.round(b.bought_left * 100) / 100, period: b.period, period_end: b.period_end });
    }

    if (url.pathname === "/v1/generate" && req.method === "POST") {
      let body;
      try { body = await req.json(); } catch { return json(400, { error: "bad JSON" }); }
      const { app, task, tier, parts, max_output_tokens } = body;
      const ent = appEntry(doc, app, now);
      if (!ent.ok) return json(403, { error: ent.why });
      const model = MODELS[tier];
      if (!model || !Array.isArray(parts)) return json(400, { error: "tier and parts are required" });
      const b = await balance(st, customer, app, ent.included, now);
      if (b.credits_left <= 0) return json(402, { error: "out of AI credits", period_end: b.period_end });

      const g = await fetch(`${env.GEMINI_BASE || "https://generativelanguage.googleapis.com/v1beta"}/models/${model}:generateContent`, {
        method: "POST",
        headers: { "content-type": "application/json", "x-goog-api-key": env.GEMINI_KEY },
        body: JSON.stringify({ contents: [{ role: "user", parts }],
                               generationConfig: { maxOutputTokens: Math.min(max_output_tokens || 4096, 16384),
                                                   ...(body.json ? { responseMimeType: "application/json" } : {}) } }),
      });
      if (!g.ok) return json(502, { error: `Gemini answered ${g.status}` });
      const res = await g.json();
      const text = (res.candidates?.[0]?.content?.parts || []).map((p) => p.text || "").join("");
      const um = res.usageMetadata || {};
      const usage = { input_tokens: um.promptTokenCount || 0, output_tokens: (um.candidatesTokenCount || 0) + (um.thoughtsTokenCount || 0) };
      const credits = creditsFor(model, usage, PRICES);
      await spend(st, customer, app, b, credits);
      await st.log({ ts: now.toISOString(), customer, app, install: req.headers.get("x-lexi-install") || "",
                     task, model, in_tok: usage.input_tokens, out_tok: usage.output_tokens, credits });
      return json(200, { text, model, usage, credits_charged: credits, credits_left: Math.max(0, Math.round((b.credits_left - credits) * 100) / 100) });
    }
    // ---- overnight jobs (Gemini Batch API, half price, results within 24 h)
    const gbase = env.GEMINI_BASE || "https://generativelanguage.googleapis.com/v1beta";
    const gh = { "content-type": "application/json", "x-goog-api-key": env.GEMINI_KEY };
    if (url.pathname === "/v1/batch" && req.method === "POST") {
      let body;
      try { body = await req.json(); } catch { return json(400, { error: "bad JSON" }); }
      const { app, task, tier, requests, estimate } = body;
      const ent = appEntry(doc, app, now);
      if (!ent.ok) return json(403, { error: ent.why });
      const model = MODELS[tier];
      if (!model || !Array.isArray(requests) || !requests.length) return json(400, { error: "tier and requests are required" });
      if (requests.length > BATCH_MAX) return json(400, { error: `at most ${BATCH_MAX} requests in one overnight job` });
      const b = await balance(st, customer, app, ent.included, now);
      if (b.credits_left <= 0 || (estimate && estimate > b.credits_left)) return json(402, { error: "out of AI credits", period_end: b.period_end });
      const g = await fetch(`${gbase}/models/${model}:batchGenerateContent`, { method: "POST", headers: gh, body: JSON.stringify({ batch: {
        display_name: `${customer}-${app}-${task}-${now.toISOString()}`.slice(0, 120),
        input_config: { requests: { requests: requests.map((r, i) => ({
          request: { contents: [{ role: "user", parts: r.parts }],
                     generationConfig: { maxOutputTokens: Math.min(r.max_output_tokens || 4096, 16384), ...(body.json ? { responseMimeType: "application/json" } : {}) } },
          metadata: { key: String(r.key ?? i) } })) } } } }) });
      if (!g.ok) return json(502, { error: `Gemini answered ${g.status}` });
      const op = await g.json();
      const id = "LB" + now.getTime().toString(36) + Math.random().toString(36).slice(2, 8);
      await env.DB.prepare("INSERT INTO batches(id, gemini_name, customer, app, install, task, model, n, status, created, keys) VALUES(?,?,?,?,?,?,?,?,?,?,?)")
        .bind(id, op.name, customer, app, req.headers.get("x-lexi-install") || "", task, model, requests.length, "pending", now.toISOString(),
              JSON.stringify(requests.map((r, i) => String(r.key ?? i)))).run();
      return json(200, { batch: id, status: "pending", requests: requests.length, model });
    }
    let bm = url.pathname.match(/^\/v1\/batch\/([\w-]+)(\/cancel)?$/);
    if (bm) {
      const row = await env.DB.prepare("SELECT * FROM batches WHERE id = ? AND customer = ?").bind(bm[1], customer).first();
      if (!row) return json(404, { error: "no such overnight job" });
      if (bm[2] && req.method === "POST") {
        if (row.status === "pending") {
          await fetch(`${gbase}/${row.gemini_name}:cancel`, { method: "POST", headers: gh }).catch(() => {});
          await env.DB.prepare("UPDATE batches SET status='cancelled', done=? WHERE id=?").bind(now.toISOString(), row.id).run();
        }
        return json(200, { batch: row.id, status: row.status === "pending" ? "cancelled" : row.status });
      }
      if (row.status === "pending") {
        const g = await fetch(`${gbase}/${row.gemini_name}`, { headers: gh });
        if (!g.ok) return json(200, { batch: row.id, status: "pending", requests: row.n });
        const j = await g.json();
        const state = j.metadata?.state || j.state || (j.done ? "JOB_STATE_SUCCEEDED" : "JOB_STATE_PENDING");
        if (/SUCCEEDED/.test(state)) {
          const inl = j.response?.inlinedResponses?.inlinedResponses || j.response?.inlinedResponses || j.dest?.inlinedResponses?.inlinedResponses || j.dest?.inlinedResponses || [];
          const keys = JSON.parse(row.keys || "[]");
          let full = 0;
          const results = inl.map((x, i) => {
            const key = x.metadata?.key ?? keys[i] ?? String(i);
            if (x.error || !x.response) return { key, error: x.error?.message || "no answer" };
            const um = x.response.usageMetadata || {};
            const usage = { input_tokens: um.promptTokenCount || 0, output_tokens: (um.candidatesTokenCount || 0) + (um.thoughtsTokenCount || 0) };
            full += creditsFor(row.model, usage, PRICES);
            return { key, text: (x.response.candidates?.[0]?.content?.parts || []).map((p) => p.text || "").join(""), usage };
          });
          // half the credits of the same calls run at once: Google's batch discount is passed on in full
          const credits = results.some((r) => !r.error) ? Math.max(0.01, Math.round(full / 2 * 100) / 100) : 0;
          const claim = await env.DB.prepare("UPDATE batches SET status='done', done=?, credits=?, results=? WHERE id=? AND status='pending'")
            .bind(now.toISOString(), credits, JSON.stringify(results), row.id).run();
          if (claim.meta?.changes === 1 && credits > 0) {           // charged once, even if two PCs ask at the same moment
            const ent = appEntry(doc, row.app, now);
            const b = await balance(st, customer, row.app, ent.ok ? ent.included : 0, now);
            await spend(st, customer, row.app, b, credits);
            const tin = results.reduce((s, r) => s + (r.usage?.input_tokens || 0), 0), tout = results.reduce((s, r) => s + (r.usage?.output_tokens || 0), 0);
            await st.log({ ts: now.toISOString(), customer, app: row.app, install: row.install, task: row.task + " (overnight)", model: row.model,
                           in_tok: tin, out_tok: tout, credits });
          }
          return json(200, { batch: row.id, status: "done", requests: row.n, results, credits_charged: credits, model: row.model });
        }
        if (/FAILED|CANCELLED|EXPIRED/.test(state)) {
          await env.DB.prepare("UPDATE batches SET status='failed', done=?, error=? WHERE id=?").bind(now.toISOString(), state, row.id).run();
          return json(200, { batch: row.id, status: "failed", error: state.replace("JOB_STATE_", "").toLowerCase() });
        }
        return json(200, { batch: row.id, status: "pending", requests: row.n });
      }
      return json(200, { batch: row.id, status: row.status, requests: row.n, model: row.model, credits_charged: row.credits,
                         ...(row.results ? { results: JSON.parse(row.results) } : {}), ...(row.error ? { error: row.error } : {}) });
    }
    return json(404, { error: "unknown endpoint" });
  },
};

// Runs the REAL Worker (src/index.js) under Node for tests and local development:
// in-memory storage instead of D1, and a stand-in Gemini that answers with plausible JSON + token counts.
//   LICENCE_PUBKEY=<base64> PORT=8787 node dev-server.mjs
// Test hooks (never in the Worker): POST /_test/cron (runs the daily subscription charge), POST /_test/clock {iso} (moves "now"),
// POST /_test/aba/decline {ctid, off?} (the saved token's charges are declined / accepted again), POST /_test/topup {customer, app, credits, expires}, POST /_test/revoke {id},
// GET /_test/calls, GET /_test/gemini (the last request Gemini received).
import http from "node:http";
import worker from "./src/index.js";

import { openD1 } from "./d1-shim.mjs";

const DB = openD1(process.env.LEXI_D1 || ":memory:");
const mem = { gemini: [], aba: new Map(), decline: new Set(), clock: null, cof: [], batches: new Map(), mailbox: [] };
function fakeGemini(body) {
  mem.gemini.push(body);
  const parts = body.contents[0].parts;
  const prompt = parts.map((p) => p.text || "").join("");
  const images = parts.filter((p) => p.inline_data).length;
  let out;
  if (prompt.includes("Dublin Core")) out = { title: "ច្បាប់ស្ដីពីចរាចរណ៍ផ្លូវគោក", alternative: "Law on Land Traffic", date: "1972",
                                               language: ["khm", "eng"], subject: ["Traffic law"], confidence: { title: "high", date: "medium" } };
  else if (prompt.includes("check machine OCR")) {
    const m = prompt.split("<<<\n")[1]?.split("\n>>>")[0] ?? "";
    out = { text: m.replace(/Traffc/g, "Traffic"), changes: m.includes("Traffc") ? [{ from: "Traffc", to: "Traffic" }] : [], confidence: images ? "high" : "low" };
  } else out = { summary_km: "ឯកសារនេះពិពណ៌នាអំពីច្បាប់ចរាចរណ៍។", summary_en: "This document describes the traffic law.", confidence: "medium" };
  const text = JSON.stringify(out);
  return { candidates: [{ content: { parts: [{ text }] } }],
           usageMetadata: { promptTokenCount: Math.ceil(prompt.length / 4) + 258 * images, candidatesTokenCount: Math.ceil(text.length / 4) } };
}

const env = {
  LICENCE_PUBKEY: process.env.LICENCE_PUBKEY, GEMINI_KEY: "test", DB,
  PORTAL_URL: process.env.PORTAL_URL, SETUP_TOKEN: process.env.SETUP_TOKEN || "setup-test",
  SIGNER_CERT: process.env.SIGNER_CERT, SIGNER_KEY: process.env.SIGNER_KEY,
  PLANS: process.env.PLANS || '{"pro": {"month": 20, "year": 240, "ai_credits_month": 5000}}',
  ABA_MERCHANT_ID: "ec000002", ABA_API_KEY: "aba-test-key", TOPUP: '{"usd": 15, "credits": 10000, "days": 365}',
  MODELS: process.env.MODELS || '{"lite": "gemini-3.1-flash-lite", "quality": "gemini-3.6-flash"}',
  PRICES: process.env.PRICES || '{"gemini-3.1-flash-lite": {"in": 0.25, "out": 1.50}, "gemini-3.6-flash": {"in": 0.75, "out": 3.75}}',
};

const nowFn = () => () => (mem.clock ? new Date(mem.clock) : new Date());
const fullEnv = () => ({ ...env, now: nowFn(), mailbox: mem.mailbox, GEMINI_BASE: `http://127.0.0.1:${server.address().port}/gemini`,
                         ABA_BASE: `http://127.0.0.1:${server.address().port}/aba`,
                         PORTAL_URL: env.PORTAL_URL || `http://127.0.0.1:${server.address().port}` });
const server = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const raw = Buffer.concat(chunks);
  const send = (status, obj) => { res.writeHead(status, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
  // stand-in Gemini Batch API: create → pending until /_test/gemini/batch_finish {name, fail?}
  if (req.url.startsWith("/gemini/models/") && req.url.endsWith(":batchGenerateContent")) {
    const b = JSON.parse(raw).batch;
    const name = "batches/" + Math.random().toString(36).slice(2, 10);
    mem.batches.set(name, { reqs: b.input_config.requests.requests, state: "JOB_STATE_PENDING" });
    return send(200, { name, metadata: { state: "JOB_STATE_PENDING" } });
  }
  if (req.url.startsWith("/gemini/batches/")) {
    const name = req.url.slice(8).replace(/:cancel$/, "");
    const b = mem.batches.get(name);
    if (!b) return send(404, { error: { message: "not found" } });
    if (req.url.endsWith(":cancel")) { b.state = "JOB_STATE_CANCELLED"; return send(200, {}); }
    if (b.state !== "JOB_STATE_SUCCEEDED") return send(200, { name, metadata: { state: b.state } });
    return send(200, { name, metadata: { state: b.state }, done: true, response: { inlinedResponses: { inlinedResponses:
      b.reqs.map((r) => ({ metadata: r.metadata, response: fakeGemini(r.request) })) } } });
  }
  if (req.url === "/_test/gemini/batch_finish") {
    const q = JSON.parse(raw);
    for (const [n, b] of mem.batches) if (!q.name || q.name === n) b.state = q.fail ? "JOB_STATE_FAILED" : "JOB_STATE_SUCCEEDED";
    return send(200, { ok: true });
  }
  if (req.url === "/_test/gemini/batches") return send(200, [...mem.batches].map(([n, b]) => ({ name: n, n: b.reqs.length, state: b.state })));
  if (req.url.startsWith("/gemini/")) return send(200, fakeGemini(JSON.parse(raw)));
  if (req.url === "/_test/topup") { const t = JSON.parse(raw);
    await DB.prepare("INSERT INTO topups(customer, app, credits, used, bought, expires, payment_ref) VALUES(?,?,?,0,?,?,?)").bind(t.customer, t.app, t.credits, "2026-01-01", t.expires, null).run();
    return send(200, { ok: true }); }
  if (req.url === "/_test/revoke") { await DB.prepare("INSERT OR REPLACE INTO revoked VALUES(?,?,?)").bind(JSON.parse(raw).id, "now", "test").run(); return send(200, { ok: true }); }
  if (req.url === "/_test/calls") return send(200, (await DB.prepare("SELECT * FROM calls ORDER BY rowid").all()).results);
  if (req.url === "/_test/sql") { const q = JSON.parse(raw); return send(200, (await DB.prepare(q.sql).bind(...(q.args || [])).all()).results); }
  // stand-in ABA PayWay: the hosted purchase page records the form; /_test/aba/pay marks it paid; check-transaction-2 verifies the hash
  if (req.url === "/aba/api/payment-gateway/v1/payments/purchase") {
    const f = Object.fromEntries(new URLSearchParams(raw.toString())); mem.aba.set(f.tran_id, { form: f, code: 2, status: "PENDING" });
    return send(200, { received: f.tran_id });
  }
  if (req.url === "/_test/aba/pay") { const q = JSON.parse(raw); const t = mem.aba.get(q.tran_id); Object.assign(t, { code: q.code ?? 0, status: q.status ?? "APPROVED", amount: q.amount ?? Number(t.form.amount) }); return send(200, t); }
  if (req.url === "/_test/aba/form") return send(200, mem.aba.get(JSON.parse(raw).tran_id)?.form ?? null);
  if (req.url === "/aba/api/payment-gateway/v1/payments/check-transaction-2") {
    const b = JSON.parse(raw); const t = mem.aba.get(b.tran_id);
    const { abaHash } = await import("./src/portal.js");
    if (b.hash !== await abaHash("aba-test-key", b.req_time, b.merchant_id, b.tran_id)) return send(200, { status: { code: "5", message: "invalid hash" } });
    if (!t) return send(200, { status: { code: "6", message: "not found" } });
    return send(200, { data: { payment_status_code: t.code, payment_status: t.status, total_amount: t.amount ?? Number(t.form.amount), payment_currency: "USD" }, status: { code: "00" } });
  }
  if (req.url === "/_test/mail") return send(200, mem.mailbox);
  if (req.url === "/_test/clock") { mem.clock = JSON.parse(raw).iso || null; return send(200, { now: mem.clock }); }
  if (req.url === "/_test/aba/decline") { const q = JSON.parse(raw); q.off ? mem.decline.delete(q.ctid) : mem.decline.add(q.ctid); return send(200, { ok: true }); }
  if (req.url === "/_test/aba/charges") return send(200, mem.cof);
  if (req.url === "/_test/cron") {
    const { chargeDue } = await import("./src/account.js");
    return send(200, await chargeDue(fullEnv(), nowFn()()));
  }
  // stand-in Credentials-on-File payment with a saved token (PayWay v3 payment-credential)
  if (req.url === "/aba/api/payment-gateway/v3/purchase/payment-credential") {
    const b = JSON.parse(raw);
    const { abaHash } = await import("./src/portal.js");
    const want = await abaHash("aba-test-key", b.request_time, b.merchant_id, b.tran_id, b.amount.toFixed ? b.amount.toFixed(2) : b.amount, b.currency, "", b.ctid, b.pwt,
      "", "", "", "", b.purchase_type, "", "", "", "", b.token_flag, "");
    if (b.hash !== want) return send(403, { status: { code: "01", message: "wrong hash" } });
    const declined = mem.decline.has(b.ctid);
    mem.cof.push({ ...b, declined });
    mem.aba.set(b.tran_id, { form: { amount: String(b.amount), token_flag: b.token_flag }, code: declined ? 3 : 0, status: declined ? "DECLINED" : "APPROVED", amount: b.amount });
    return send(200, { status: { code: "00", message: "Success" } });
  }
  if (req.url === "/_test/gemini") return send(200, mem.gemini.at(-1) || null);
  const r = await worker.fetch(new Request(`http://localhost${req.url}`, { method: req.method, headers: req.headers,
                                                                           body: ["GET", "HEAD"].includes(req.method) ? undefined : raw }),
                               fullEnv());
  res.writeHead(r.status, Object.fromEntries(r.headers));
  res.end(Buffer.from(await r.arrayBuffer()));
});
server.listen(Number(process.env.PORT || 8787), "127.0.0.1", () => console.log(`lexi-ai dev on ${server.address().port}`));

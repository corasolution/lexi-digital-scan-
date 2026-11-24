// Crash reports (v1.30): the receiving end of the apps' opt-in reports (engine/lexi_engine/crash.py, Rust panic hook).
//   POST https://ai.lexicoretech.com/v1/crash-reports/<app>   (JSON, schema lexi-<app>/crash@1 or lexi-scan/crash@1)
// No licence or account needed: a Free station sends reports too. The apps already scrub reports before they
// leave the PC; this end trusts nothing: it keeps only known fields, clamps and re-scrubs them, hashes the install
// id, never stores the sender's IP address, groups identical crashes, keeps the last 20 reports of each group,
// and limits each install to 50 reports a day (all apps together, 5,000 a day; over → 429, the app keeps the report).
// Lexi Core admins read them at account.lexicoretech.com/admin/crashes.
import { esc, sha256 } from "./portal.js";

const MAX_BYTES = 16384, KEEP_PER_GROUP = 20, PER_INSTALL_DAY = 50, ALL_DAY = 5000;
const DEFAULT_APPS = ["lexi-digital-scan", "lexi-digital-scan-3d", "lexi-ereader"];

const _URL = /\b[a-z][a-z0-9+.-]*:\/\/\S+/gi, _MAIL = /\b[\w.+-]+@[\w-]+\.[\w.-]+\b/g;
const _PATH = /(?:[A-Za-z]:)?(?:[\\/][^\\/\s'"<>|:]+){2,}/g;
export const scrub = (s) => String(s ?? "").replace(_URL, "<url>").replace(_MAIL, "<email>").replace(_PATH, "<path>").slice(0, 600);
const str = (v, max, re) => { const s = typeof v === "string" ? v.slice(0, max) : ""; return re && !re.test(s) ? "" : s; };
const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** Keep only the fields a crash report may have, each clamped to its shape. */
export function clean(r) {
  const frames = (Array.isArray(r.frames) ? r.frames : []).slice(-12).map((f) => ({
    module: str(f?.module, 120, /^(lexi_engine\/[\w/]+\.py|<library>|[\w.-]+:\d+|[\w./-]+\.rs(:\d+)?)$/) || null,
    line: Number.isInteger(f?.line) && f.line > 0 && f.line < 1e6 ? f.line : null,
    function: str(f?.function, 80, /^[\w<>.]+$/) || null,
  }));
  const at = typeof r.at === "string" && /^\d{4}-\d\d-\d\dT[\d:]+([+-]\d\d:\d\d|Z)?$/.test(r.at) ? r.at
    : Number.isInteger(r.at_unix) ? new Date(r.at_unix * 1000).toISOString().slice(0, 19) + "Z" : "";
  return {
    kind: r.kind === "app" ? "app" : "engine",
    at,
    app_version: str(r.app_version, 32, /^[\w.+-]+$/),
    os: scrub(str(r.os, 60)), machine: str(r.machine, 30, /^[\w.-]+$/), python: str(r.python, 20, /^[\w.+-]+$/),
    frozen: r.frozen === true,
    method: str(r.method, 60, /^[\w.]*$/),
    param_names: (Array.isArray(r.param_names) ? r.param_names : []).filter((p) => typeof p === "string" && /^\w{1,40}$/.test(p)).slice(0, 30),
    exception: str(r.exception, 120, /^[\w.: ]+$/) || "unknown",
    message: scrub(r.message),
    frames,
  };
}

const where = (frames) => [...frames].reverse().find((f) => f.module && f.module !== "<library>") || frames[frames.length - 1] || {};
const when = (iso) => `${esc((iso || "").slice(0, 16).replace("T", " "))} UTC`;
const vkey = (v) => (v || "0").split(/[.+-]/).map((x) => String(Number(x) || 0).padStart(6, "0")).join(".");

export async function receiveCrash(req, env, now, app) {
  if (req.method !== "POST") return json(405, { error: "POST a crash report" });
  const apps = env.CRASH_APPS ? JSON.parse(env.CRASH_APPS) : DEFAULT_APPS;
  if (!apps.includes(app)) return json(404, { error: "unknown app" });
  const raw = await req.text();
  if (raw.length > MAX_BYTES) return json(413, { error: "report too large" });
  let r;
  try { r = JSON.parse(raw); } catch { return json(400, { error: "not JSON" }); }
  if (!r || typeof r !== "object" || !/^lexi-[a-z0-9-]+\/crash@1$/.test(r.schema || "")) return json(400, { error: "not a crash report (schema)" });
  const install = typeof r.install_id === "string" && /^[0-9a-f]{8,64}$/.test(r.install_id) ? await sha256("lexi-crash:" + r.install_id) : "unknown";
  const day = now.toISOString().slice(0, 10);
  const lim = await env.DB.prepare("SELECT COUNT(*) AS n, SUM(install = ?) AS mine FROM crash_reports WHERE substr(received,1,10) = ?")
    .bind(install, day).first();
  if ((lim?.mine || 0) >= PER_INSTALL_DAY || (lim?.n || 0) >= ALL_DAY) return json(429, { error: "too many reports today; try tomorrow" });

  const c = clean(r);
  const sig = c.frames.map((f) => `${f.module}:${f.function}`).join("|");          // line numbers move between versions
  const fp = (await sha256(`${app}|${c.kind}|${c.exception}|${sig}`)).slice(0, 32);
  const w = where(c.frames), ts = now.toISOString();
  const g = await env.DB.prepare("SELECT * FROM crash_groups WHERE fp = ?").bind(fp).first();
  if (!g) {
    await env.DB.prepare(`INSERT INTO crash_groups(fp, app, kind, exception, message, frames, place, first_seen, last_seen, count,
        first_version, last_version, status) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,'open')`)
      .bind(fp, app, c.kind, c.exception, c.message, JSON.stringify(c.frames), w.module ? `${w.module}${w.function ? " " + w.function : ""}` : "",
        ts, ts, c.app_version, c.app_version).run();
  } else {
    const newer = vkey(c.app_version) > vkey(g.last_version), older = c.app_version && vkey(c.app_version) < vkey(g.first_version);
    // a crash marked fixed that comes back from a version at or after the fix is a regression
    const back = g.status === "resolved" && (!g.resolved_in || vkey(c.app_version) >= vkey(g.resolved_in));
    await env.DB.prepare(`UPDATE crash_groups SET count = count + 1, last_seen = ?, message = ?, first_version = ?, last_version = ?,
        status = ? WHERE fp = ?`)
      .bind(ts, c.message || g.message, older ? c.app_version : g.first_version, newer ? c.app_version : g.last_version,
        back ? "reopened" : g.status, fp).run();
  }
  await env.DB.prepare(`INSERT INTO crash_reports(fp, received, at, install, app_version, os, machine, python, frozen, method,
      param_names, message, frames) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)`)
    .bind(fp, ts, c.at, install, c.app_version, c.os, c.machine, c.python, c.frozen ? 1 : 0, c.method,
      JSON.stringify(c.param_names), c.message, JSON.stringify(c.frames)).run();
  await env.DB.prepare(`DELETE FROM crash_reports WHERE fp = ? AND id NOT IN
      (SELECT id FROM crash_reports WHERE fp = ? ORDER BY id DESC LIMIT ${KEEP_PER_GROUP})`).bind(fp, fp).run();
  return json(202, { ok: true, group: fp.slice(0, 12) });
}

// ------------------------------------------------------------------ admin pages (English: Lexi Core staff)

export async function crashAdmin(req, env, url, path, P, say, form, redirect) {
  const statusLabel = { open: "open", reopened: "came back", resolved: "fixed" };
  let m = path.match(/^\/admin\/crashes\/([0-9a-f]{32})$/);
  if (m) {
    const fp = m[1];
    let msg = "";
    if (req.method === "POST") {
      const f = await form(req);
      if (f.action === "resolve") {
        if (f.version && !/^[\w.+-]{1,32}$/.test(f.version)) msg = say("Version: like 1.30.1", false);
        else {
          await env.DB.prepare("UPDATE crash_groups SET status = 'resolved', resolved_in = ?, note = ? WHERE fp = ?")
            .bind(f.version || null, (f.note || "").slice(0, 500), fp).run();
          return redirect(`/admin/crashes/${fp}`);
        }
      } else if (f.action === "reopen") {
        await env.DB.prepare("UPDATE crash_groups SET status = 'open', resolved_in = NULL WHERE fp = ?").bind(fp).run();
        return redirect(`/admin/crashes/${fp}`);
      }
    }
    const g = await env.DB.prepare("SELECT * FROM crash_groups WHERE fp = ?").bind(fp).first();
    if (!g) return new Response("not found", { status: 404 });
    const reps = (await env.DB.prepare("SELECT * FROM crash_reports WHERE fp = ? ORDER BY id DESC").bind(fp).all()).results;
    const installs = (await env.DB.prepare("SELECT COUNT(DISTINCT install) AS n FROM crash_reports WHERE fp = ?").bind(fp).first()).n;
    const frames = JSON.parse(g.frames || "[]");
    return P(`Crash: ${g.exception}`, `<p><a href="/admin/crashes">← Crash reports</a></p>
      <h1>${esc(g.exception)} <span class="muted">${esc(g.app)} · ${esc(g.kind)}</span></h1>
      <section><p><b>${esc(g.message || "(no message)")}</b></p>
        <p class="muted">${g.count} report${g.count === 1 ? "" : "s"} · ${installs} PC${installs === 1 ? "" : "s"} among the last ${reps.length} ·
        first ${when(g.first_seen)} · last ${when(g.last_seen)} · versions ${esc(g.first_version)}${g.last_version !== g.first_version ? `–${esc(g.last_version)}` : ""} ·
        status <b class="${g.status === "resolved" ? "ok" : "bad"}">${statusLabel[g.status] || esc(g.status)}</b>${g.resolved_in ? ` in ${esc(g.resolved_in)}` : ""}</p>
        ${g.note ? `<p class="muted">Note: ${esc(g.note)}</p>` : ""}
        <h2>Where (newest call last)</h2><table><tr><th>Module</th><th>Line</th><th>Function</th></tr>
        ${frames.map((f) => `<tr><td><code>${esc(f.module || "—")}</code></td><td>${f.line ?? ""}</td><td><code>${esc(f.function || "")}</code></td></tr>`).join("")}</table>
        ${g.status === "resolved"
          ? `<form method="post" style="margin-top:12px"><input type="hidden" name="action" value="reopen"><button class="ghost">Reopen</button></form>`
          : `<form method="post" style="margin-top:12px"><input type="hidden" name="action" value="resolve">
             <input name="version" placeholder="fixed in version, e.g. 1.30.1" style="width:230px"> <input name="note" placeholder="note (optional)" style="width:300px">
             <button>Mark fixed</button><p class="muted">If it comes back from that version or a later one, it shows as "came back".</p></form>`}</section>
      <section><h2>Latest reports</h2><table><tr><th>Received</th><th>Version</th><th>OS</th><th>Method</th><th>Parameter names</th></tr>
        ${reps.map((r) => `<tr><td>${when(r.received)}</td><td>${esc(r.app_version)}${r.frozen ? "" : " <span class=muted>(source)</span>"}</td>
          <td>${esc(r.os)} ${esc(r.machine)}</td><td><code>${esc(r.method)}</code></td><td class="muted">${esc(JSON.parse(r.param_names || "[]").join(", "))}</td></tr>`).join("")}</table>
        <p class="muted">PCs are told apart by a one-way hash of a random install id; no IP address, name or item data is kept.</p></section>`, msg);
  }
  if (path === "/admin/crashes" || path === "/admin/crashes/") {
    const show = url.searchParams.get("show") === "all" ? "all" : "open";
    const rows = (await env.DB.prepare(`SELECT g.*, (SELECT COUNT(DISTINCT install) FROM crash_reports r WHERE r.fp = g.fp) AS installs
        FROM crash_groups g ${show === "all" ? "" : "WHERE g.status != 'resolved'"} ORDER BY g.last_seen DESC LIMIT 200`).all()).results;
    return P("Crash reports", `<p><a href="/admin">← Customers</a></p><h1>Crash reports</h1>
      <p class="muted">${show === "all" ? `All groups · <a href="/admin/crashes">only those not fixed</a>` : `Not fixed yet · <a href="/admin/crashes?show=all">show all</a>`}</p>
      <section>${rows.length ? `<table><tr><th>Error</th><th>Where</th><th>App</th><th>Versions</th><th>Reports</th><th>Last seen</th><th>Status</th></tr>
      ${rows.map((g) => `<tr><td><a href="/admin/crashes/${esc(g.fp)}">${esc(g.exception)}</a><div class="muted">${esc((g.message || "").slice(0, 90))}</div></td>
        <td><code>${esc(g.place)}</code></td><td>${esc(g.app)}</td><td>${esc(g.first_version)}${g.last_version !== g.first_version ? `–${esc(g.last_version)}` : ""}</td>
        <td>${g.count}<div class="muted">${g.installs} PC${g.installs === 1 ? "" : "s"}</div></td><td>${when(g.last_seen)}</td>
        <td class="${g.status === "resolved" ? "ok" : "bad"}">${statusLabel[g.status] || esc(g.status)}</td></tr>`).join("")}</table>`
        : `<p class="muted">No crash reports${show === "all" ? "" : " waiting"}.</p>`}</section>`);
  }
  return null;
}

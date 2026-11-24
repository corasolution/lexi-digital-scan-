// Account email (docs/LEXI_PLATFORM.md §7): confirm an address, reset or set a password, receipts and failed payments.
// Sent with Cloudflare Email Service (Workers binding `EMAIL`, wrangler.toml [[send_email]]); `MAIL_FROM` is an address
// on a domain onboarded to Email Service. Without the binding (tests, dev-server) mail goes to env.mailbox.
// Every message is in English and Khmer. Links carry a random token; only its SHA-256 is stored, it works once.
import { esc, rand, sha256 } from "./portal.js";

export const TOKEN_TTL = { verify: 48 * 3600e3, reset: 3600e3, invite: 7 * 86400e3 };
export const RESETS_PER_HOUR = 3;

const T = {
  verify: { subject: "Confirm your email — Lexi Core · បញ្ជាក់អ៊ីមែលរបស់អ្នក",
    en: "Please confirm this email address for your Lexi Core account.", km: "សូមបញ្ជាក់អាសយដ្ឋានអ៊ីមែលនេះសម្រាប់គណនី Lexi Core របស់អ្នក។",
    button: "Confirm my email · បញ្ជាក់អ៊ីមែល", hours: 48 },
  reset: { subject: "Reset your password — Lexi Core · កំណត់ពាក្យសម្ងាត់ឡើងវិញ",
    en: "Someone (hopefully you) asked to reset the password of your Lexi Core account. If it was not you, ignore this email — nothing changes.",
    km: "មាននរណាម្នាក់ (សង្ឃឹមថាជាអ្នក) បានស្នើកំណត់ពាក្យសម្ងាត់គណនី Lexi Core របស់អ្នកឡើងវិញ។ ប្រសិនបើមិនមែនអ្នកទេ សូមកុំខ្វល់ — គ្មានអ្វីផ្លាស់ប្ដូរទេ។",
    button: "Choose a new password · ជ្រើសពាក្យសម្ងាត់ថ្មី", hours: 1 },
  invite: { subject: "Your Lexi Core account — choose a password · គណនី Lexi Core របស់អ្នក",
    en: "Lexi Core created an account for you. Choose a password to sign in to account.lexicoretech.com and to Lexi apps.",
    km: "Lexi Core បានបង្កើតគណនីសម្រាប់អ្នក។ សូមជ្រើសពាក្យសម្ងាត់ ដើម្បីចូល account.lexicoretech.com និងកម្មវិធី Lexi។",
    button: "Choose my password · ជ្រើសពាក្យសម្ងាត់", hours: 7 * 24 },
};

function html(lines, link, button) {
  return `<!doctype html><html><body style="font:15px/1.6 system-ui,'Noto Sans Khmer',sans-serif;color:#141821;max-width:560px;margin:auto;padding:16px">
<p style="font-weight:700">Lexi Core</p>${lines.map((l) => `<p>${esc(l)}</p>`).join("")}
${link ? `<p><a href="${esc(link)}" style="background:#1E4FB8;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none;display:inline-block">${esc(button)}</a></p>
<p style="font-size:12px;color:#5b6475">${esc(link)}</p>` : ""}<p style="font-size:12px;color:#5b6475">Lexi Core Co., Ltd. · info@lexicoretech.com · 010 775 589</p></body></html>`;
}

export async function send(env, to, kind, { subject, lines, link, button }) {
  const msg = { to, from: env.MAIL_FROM || "Lexi Core <account@lexicoretech.com>", subject,
                text: [...lines, ...(link ? ["", link] : [])].join("\n"), html: html(lines, link, button) };
  let ok = 1, error = null;
  try {
    if (env.EMAIL?.send) await env.EMAIL.send(msg);
    else if (env.mailbox) env.mailbox.push({ ...msg, kind });
    else throw new Error("no email sender (add the EMAIL binding)");
  } catch (e) { ok = 0; error = String(e.message || e).slice(0, 300); }
  await env.DB.prepare("INSERT INTO mail_log(ts, to_addr, kind, ok, error) VALUES(?,?,?,?,?)").bind(new Date().toISOString(), to, kind, ok, error).run();
  return !!ok;
}

/** A one-use link for verify / reset / invite. Returns false when the reset limit is reached. */
export async function sendLink(env, user, kind, now) {
  const origin = (env.PORTAL_URL || "").replace(/\/$/, "");
  if (kind === "reset") {
    const hour = new Date(now.getTime() - 3600e3).toISOString();
    const n = (await env.DB.prepare("SELECT COUNT(*) AS n FROM email_tokens WHERE user=? AND kind='reset' AND created > ?").bind(user.id, hour).first()).n;
    if (n >= RESETS_PER_HOUR) return false;
  }
  const tok = rand(32);
  await env.DB.prepare("INSERT INTO email_tokens(token_hash, user, kind, created, expires) VALUES(?,?,?,?,?)")
    .bind(await sha256(tok), user.id, kind, now.toISOString(), new Date(now.getTime() + TOKEN_TTL[kind]).toISOString()).run();
  const t = T[kind];
  const path = kind === "verify" ? "verify" : "password";
  const [en, km] = t.hours >= 24 ? [`${t.hours / 24} days`, `${t.hours / 24} ថ្ងៃ`] : [`${t.hours} hour`, `${t.hours} ម៉ោង`];
  return send(env, user.email, kind, { subject: t.subject, button: t.button, link: `${origin}/${path}?token=${tok}`,
    lines: [t.en, t.km, `The link works once, for ${en}.`, `តំណនេះប្រើបានតែម្ដង រយៈពេល ${km}។`] });
}

/** The user a link belongs to, if it is still valid; `use` marks it used (one-time). */
export async function takeToken(env, tok, kinds, now, use) {
  if (!/^[0-9a-f]{64}$/.test(tok || "")) return null;
  const row = await env.DB.prepare("SELECT * FROM email_tokens WHERE token_hash=?").bind(await sha256(tok)).first();
  if (!row || row.used || row.expires < now.toISOString() || !kinds.includes(row.kind)) return null;
  if (use) {
    const r = await env.DB.prepare("UPDATE email_tokens SET used=? WHERE token_hash=? AND used IS NULL").bind(now.toISOString(), row.token_hash).run();
    if (r.meta?.changes !== 1) return null;
  }
  return { ...row, userRow: await env.DB.prepare("SELECT * FROM users WHERE id=?").bind(row.user).first() };
}

export async function notify(env, to, kind, en, km) {
  const origin = (env.PORTAL_URL || "").replace(/\/$/, "");
  return send(env, to, kind, { subject: kind === "receipt" ? "Payment received — Lexi Core · បានទទួលការបង់ប្រាក់" : "Payment problem — Lexi Core · បញ្ហាការបង់ប្រាក់",
    lines: [en, km], link: origin + "/", button: "My account · គណនីរបស់ខ្ញុំ" });
}

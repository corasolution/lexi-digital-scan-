// Settings → Licence (Free / Pro). The engine enforces the licence; this panel only shows and installs it.
// Free needs no account. Pro = sign in with the Lexi account email (subscription), or a licence file from
// Lexi Core (institutions paying by invoice). On a Lexi Hub station the status is the hub's licence.
import { useEffect, useRef, useState } from "react";
import { call, hubMode, onEngineEvent, openExternal } from "../lib/engine";
import { tr } from "../i18n";
import { trMsg } from "../i18n/messages";
import { Badge, Button } from "./ui";

export interface LicenceStatus {
  plan: string; state: "free" | "active" | "grace" | "expired"; customer: { id: string; name: string } | null;
  id: string | null; expires: string | null; days_left: number | null; grace_days_left?: number; pcs: number;
  features: string[]; all_features: string[]; labels: Record<string, string>; ai_credits_month: number;
  key_present: boolean; other_apps?: string[]; source: "subscription" | "file" | null; account: string | null;
}
export interface AccountStatus {
  signed_in: boolean; email: string | null; customer: { id: string; name: string } | null; last_refresh: string | null;
  error: string | null; seats: { used: number; pcs: number } | null; portal: string | null;
  subscription: { billing: "month" | "year"; status: string; paid_until: string; renews: boolean } | null;
  licence: LicenceStatus;
}
const PORTAL = "https://account.lexicoretech.com";

const FEATURE_LABEL: Record<string, () => string> = {
  ai: () => tr("AI (metadata, Khmer OCR check, summaries, photo restoration)"),
  hub: () => tr("Lexi Hub — several PCs on one archive"),
  library_formats: () => tr("MARC21, BIBFRAME, EAD3 and deep-zoom maps"),
  masters: () => tr("Capture sessions and archival masters"),
  qc: () => tr("QC workflow with a second reviewer"),
  arrangement: () => tr("Archival arrangement (fonds, series, labels)"),
  storage: () => tr("Backup copies, S3 and restore drills"),
  "3d": () => tr("3D objects"),
};

export function useLicence() {
  const [st, setSt] = useState<LicenceStatus | null>(null);
  useEffect(() => {
    const load = () => call<LicenceStatus>("licence.status").then(setSt).catch(() => {});
    void load();
    return onEngineEvent((ev) => { if (ev.event === "licence.update") void load(); });
  }, []);
  return st;
}

export default function LicencePanel({ canManage }: { canManage: boolean }) {
  const st = useLicence();
  const file = useRef<HTMLInputElement>(null);
  const [err, setErr] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [acc, setAcc] = useState<AccountStatus | null>(null);
  const [email, setEmail] = useState("");
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState(false);
  const [showFile, setShowFile] = useState(false);
  useEffect(() => {
    const load = () => call<AccountStatus>("account.status").then(setAcc).catch(() => {});
    void load();
    return onEngineEvent((ev) => { if (ev.event === "licence.update") void load(); });
  }, []);
  if (!st) return null;
  const pro = st.features.length > 0;
  const portal = acc?.portal || PORTAL;

  const signin = async () => {
    setErr(""); setBusy(true);
    try {
      setAcc(await call<AccountStatus>("account.signin", { email, password: pw }));
      setPw("");
    } catch (e: any) {
      setErr(String(e.message ?? e));
    } finally { setBusy(false); }
  };
  const signout = async () => {
    setBusy(true);
    try { setAcc(await call<AccountStatus>("account.signout")); } finally { setBusy(false); setConfirm(false); }
  };

  const pick = async (f: File | undefined) => {
    setErr("");
    if (!f) return;
    try {
      await call("licence.install", { text: await f.text() });
    } catch (e: any) {
      setErr(String(e.message ?? e));
    }
    if (file.current) file.current.value = "";
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-lg font-bold">{pro ? tr("Lexi Digital Scan Pro") : tr("Lexi Digital Scan Free")}</span>
        {st.state === "active" && <Badge tone="ok">{st.plan === "trial" ? tr("Trial") : tr("Active")}</Badge>}
        {st.state === "grace" && <Badge tone="bad">{tr("Expired — {v0} days of grace left", { v0: st.grace_days_left ?? 0 })}</Badge>}
        {st.state === "expired" && <Badge tone="bad">{tr("Expired")}</Badge>}
        {hubMode && <Badge tone="plain">{tr("This hub's licence")}</Badge>}
      </div>
      {st.customer && (
        <p className="m-0 text-sm">
          {st.customer.name}{st.source !== "subscription" && <> · {st.id}</>}
          {st.expires && <> · {tr("until {v0}", { v0: st.expires })}</>}
          {pro && <> · {st.pcs === 1 ? tr("1 PC") : tr("{v0} PCs", { v0: st.pcs })}</>}
          {pro && st.ai_credits_month > 0 && <> · {tr("{v0} AI credits a month per PC", { v0: st.ai_credits_month.toLocaleString() })}</>}
        </p>
      )}
      {acc?.signed_in && (
        <div className="flex flex-col gap-1 rounded-lg border border-line px-3 py-2 text-[13px]">
          <span>{tr("Signed in as {v0}", { v0: acc.email ?? "" })}{acc.seats && <> · {tr("{v0} of {v1} PCs in use", { v0: acc.seats.used, v1: acc.seats.pcs })}</>}</span>
          {acc.subscription && (
            <span className="text-muted">
              {acc.subscription.status === "cancelled" ? tr("Cancelled — Pro until {v0}", { v0: acc.subscription.paid_until })
                : acc.subscription.renews ? tr("Paid until {v0} · renews automatically", { v0: acc.subscription.paid_until })
                : tr("Paid until {v0}", { v0: acc.subscription.paid_until })}
            </span>
          )}
          {acc.error && <span className="text-[#B42318]">{trMsg(acc.error)}</span>}
          <div className="mt-1 flex flex-wrap gap-2">
            <Button variant="secondary" className="!h-8" onClick={() => void openExternal(portal)}>{tr("Manage subscription")}</Button>
            <Button variant="ghost" className="!h-8" disabled={busy} onClick={() => void call<AccountStatus>("account.refresh", { force: true }).then(setAcc)}>{tr("Check now")}</Button>
            {canManage && (
              <Button variant={confirm ? "danger" : "ghost"} className="!h-8" disabled={busy} onClick={() => (confirm ? void signout() : setConfirm(true))}>
                {confirm ? tr("Sign out — Pro stops on this PC; click again") : tr("Sign out of this PC")}
              </Button>
            )}
          </div>
        </div>
      )}
      {!acc?.signed_in && acc?.error && <p className="m-0 text-[13px] text-[#B42318]">{trMsg(acc.error)}</p>}
      {st.source !== "subscription" && st.state === "active" && st.days_left !== null && st.days_left <= 30 && (
        <p className="m-0 rounded-lg bg-[#FFF4DB] px-3 py-2 text-[13px] text-[#5A4410]">{tr("The licence ends in {v0} days — ask Lexi Core for the renewal file.", { v0: st.days_left })}</p>
      )}
      {st.other_apps?.length ? <p className="m-0 text-xs text-muted">{tr("This licence file is for other Lexi apps ({v0}), not for Lexi Digital Scan.", { v0: st.other_apps.join(", ") })}</p> : null}
      <ul className="m-0 grid list-none gap-1 p-0 text-[13px]">
        {st.all_features.map((f) => (
          <li key={f} className={st.features.includes(f) ? "" : "text-muted"}>
            {st.features.includes(f) ? "✓" : "—"} {(FEATURE_LABEL[f] ?? (() => f))()}
          </li>
        ))}
      </ul>
      <p className="m-0 text-xs text-muted">{tr("Free always keeps your originals, versions, checksums and history, and always exports everything you scanned. Nothing made with Pro is locked away if a licence ends.")}</p>
      {!st.key_present && <p className="m-0 text-xs text-[#B42318]">{tr("This build has no licence key, so it runs Free only.")}</p>}
      {canManage && !hubMode && !acc?.signed_in && st.source !== "file" && (
        <form className="flex flex-col gap-2 rounded-lg border border-line p-3" onSubmit={(e) => { e.preventDefault(); void signin(); }}>
          <span className="text-sm font-semibold">{tr("Pro: sign in with your Lexi account")}</span>
          <span className="text-xs text-muted">{tr("Free needs no account. For Pro, subscribe once at account.lexicoretech.com, then sign in here on each PC.")}</span>
          <div className="flex flex-wrap gap-2">
            <input className="h-9 min-w-[220px] flex-1 rounded-lg border border-line px-3 text-sm" type="email" autoComplete="username" placeholder={tr("Email")}
                   value={email} onChange={(e) => setEmail(e.target.value)} aria-label={tr("Email")} />
            <input className="h-9 min-w-[160px] flex-1 rounded-lg border border-line px-3 text-sm" type="password" autoComplete="current-password" placeholder={tr("Password")}
                   value={pw} onChange={(e) => setPw(e.target.value)} aria-label={tr("Password")} />
            <Button disabled={busy || !email || !pw}>{busy ? tr("Signing in…") : tr("Sign in")}</Button>
          </div>
          <span className="text-xs">
            <button type="button" className="text-accent underline" onClick={() => void openExternal(portal + "/signup")}>{tr("Create an account and subscribe")}</button>
            {" · "}
            <button type="button" className="text-muted underline" onClick={() => void openExternal(portal + "/forgot")}>{tr("Forgot your password?")}</button>
            {" · "}
            <button type="button" className="text-muted underline" onClick={() => setShowFile((v) => !v)}>{tr("I have a licence file from Lexi Core")}</button>
          </span>
        </form>
      )}
      {canManage && (st.source === "file" || showFile || hubMode) && !acc?.signed_in && (
        <div className="flex flex-wrap gap-2">
          <input ref={file} type="file" accept=".lexilic,application/json" className="hidden" onChange={(e) => void pick(e.target.files?.[0])} aria-label={tr("Licence file")} />
          <Button onClick={() => file.current?.click()}>{st.customer ? tr("Replace licence file…") : tr("Add licence file…")}</Button>
          {st.customer && (
            <Button variant={confirm ? "danger" : "secondary"} onClick={() => (confirm ? void call("licence.remove").then(() => setConfirm(false)) : setConfirm(true))}>
              {confirm ? tr("Remove — click again to confirm") : tr("Remove licence")}
            </Button>
          )}
        </div>
      )}
      {err && <p role="alert" className="m-0 text-[13px] text-[#B42318]">{err}</p>}
    </div>
  );
}

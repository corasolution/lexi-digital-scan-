// Engine messages (errors, QC issues, colour-QA advice, export problems) arrive in English.
// trMsg() matches them against these templates and renders the Khmer template with the same
// values. Unknown messages stay English. Placeholders: {a} {b} {c}; values that are themselves
// known words (roles, statuses, field names) are translated too. Keep templates in sync with the
// engine's wording — scripts/check-i18n.mjs makes sure each one has a Khmer translation.
import { getLang, t } from "./index";

export const TEMPLATES: string[] = [
  // QC issues (engine qc.py)
  "no 3D model yet",
  "{a} pages, expected {b}",
  "cannot decode",
  "page looks blank",
  "page may be out of focus (sharpness {a})",
  "page {a} looks identical to page {b}",
  "printed page number skips: {a} → {b} across {c} page(s)",
  "printed page number repeats: {a} → {b} across {c} page(s)",
  "{a} original page(s) are access-grade, not masters: {b}",
  "date “{a}” is not EDTF (e.g. 1998, 1998-05, 1966?, 196X, 1979/1998)",
  "{a} missing",
  // colour target (colorqa.py)
  "no {a} found — fill ~1/4 of the frame, flat, evenly lit",
  "white balance is off — set a custom white balance on the grey patch",
  "under-exposed — increase exposure until white reads L* 94–96",
  "over-exposed — highlights are clipping",
  "colour error high — check lights (same colour temperature, ≥95 CRI) and camera profile",
  "{a}★ — good for archival masters",
  "{a}★ — access quality only",
  "{a}★ — fails QA",
  // monthly statistics report (statsreport.py)
  "that month has not started yet",
  "month must look like 2026-10",
  "format must be pdf or csv",
  // export problems (export.py)
  "no pages",
  "no 3D model or photos",
  "access is closed until {a} — never exported",
  "access is closed — never exported",
  "QC status is {a} — needs approval before export",
  "no items pass validation",
  // operators / login (auth.py)
  "wrong operator or PIN",
  "too many wrong PINs — wait 5 minutes",
  "log in first — this archive records who does each action",
  "needs the {a} role (you are {b})",
  "PIN must be at least 4 digits",
  "name required",
  "the archive needs at least one active admin",
  "operator not found",
  // QC workflow (qc.py)
  "item is {a}, only drafts can be submitted",
  "item is {a}, not waiting for QC",
  "{a} QC error(s): {b} — fix them or submit with an override note",
  "four-eyes rule: someone other than the submitter must review this item",
  "a reason is required to reject",
  "a reason is required",
  // arrangement
  "a code (no '/') and a title are required",
  "a {a} cannot sit under {b} (allowed: {c})",
  "a {a} cannot sit under {b}",
  "code {a} is already used at this level",
  "code {a} is invalid or already used at this level",
  "cannot move a unit inside itself",
  "unit has sub-units — move or delete them first",
  "unit still holds items — move them first",
  "EAD is exported for a top-level unit (fonds)",
  "nothing to label",
  // redaction / access
  "a reason is required for a redaction",
  "draw at least one redaction box",
  "mark at least one area to fill",
  "source version has no pages",
  // capture standard
  "pick two ruler marks at least 50 px apart and give their distance in mm",
  "could not decode image",
  // storage
  "a replica must be outside the working archive folder",
  "this folder is already a storage target",
  "storage target “{a}” is not reachable ({b}) — is the drive connected / the network up?",
  "recover into an EMPTY folder (never over a working archive)",
  "REFUSED: {a} fails fixity in the working archive — repair it from a replica (storage.repair) before replicating",
  "FIXITY FAILURE: {a} file(s) changed or missing: {b}",
  // ARK
  "an ARK NAAN is 5 digits (request one free at arks.org)",
  "shoulder: lowercase letters/digits, e.g. l1, mpwt1",
  // pages / OCR / 3D
  "version has no pages to enhance",
  "this page has no OCR text yet",
  "3D model files can only be added to a 3D object item",
  "3D objects need the Lexi Digital Scan 3D edition",
  "only {a} photos — take at least 40 in 2–3 orbits around the object",
  "restore from an original or enhanced version, not from an AI result",
  "archive not opened — call archive.open first",
  // eLibrary push
  "eLibrary rejected the token — check Settings → eLibrary",
  "eLibrary upload failed ({a}): {b}",
  // v1.7: archive lock, S3 replicas, retention, SG 140, tethered camera, authorities, live camera
  "this archive is open on {a} (since {b}) — close it there first. Two stations writing one archive would corrupt it.",
  "this archive was open on {a}, last seen {b} min ago — if that station is closed, open it again with “Take over”",
  "no credentials for storage target {a} on this computer — enter them in Settings → Storage (they are kept per computer, not in the archive)",
  "this bucket has no Object Lock — create the bucket with Object Lock enabled, or set the retention to 0 days",
  "an S3 target needs endpoint, bucket, access key and secret key",
  "this bucket/prefix is already a storage target",
  "cannot build the DIP from {a}: {b}",
  "keep at least 1 AIP version",
  "the SG 140 chart needs its own measured reference: load the chart's CGATS file (140 L*a*b* values)",
  "the reference has {a} patches; the {b} has {c}",
  "not a CGATS reference file (no BEGIN_DATA_FORMAT / BEGIN_DATA)",
  "tethered capture needs gphoto2 (Linux: apt install gphoto2 · macOS: brew install gphoto2)",
  "no camera connected (USB, switched on, not mounted by the OS)",
  "gphoto2 not installed",
  "{a} is “{b}” — set {c} so every page is shot the same way",
  "white balance is Auto — set a fixed or custom white balance",
  "image format is “{a}” — choose RAW (or RAW+JPEG) for masters",
  "the camera took the picture but sent no file — check the camera's capture target (card vs. memory)",
  "the camera sent no file",
  "an authority needs its authorised form (label)",
  "already an authority for this {a}: {b}",
  "these forms belong to another authority: {a}",
  "id.loc.gov lookup failed (is this station online?): {a}",
  "id.loc.gov unreachable (is this station online?): {a}",
  "id.loc.gov answered {a}",
  "not an id.loc.gov authority URI",
  "PostgreSQL support is not installed in this edition — run this on the Lexi Hub (pip install \"lexi-engine[hub]\")",
  "this archive's catalogue is on a PostgreSQL server: set the server address (LEXI_DB_URL or database_url in this computer's settings)",
  "give the PostgreSQL server address (postgresql://user@host:5432/dbname)",
  "wait for the processing queue to finish before moving the catalogue",
  "days: 0 (off) to 3650",
  "the phone link runs on the scan station, not on the hub",
  "the tethered camera is connected to the scan station, not to the hub",
  "a station can only use files it uploaded or files inside the archive",
  "this station is not paired with the hub (or was revoked) — ask the hub admin for a new pairing code",
  "session expired — connect again",
  "this station's pairing was revoked",
  "upload {a}… is not on the hub (expired?) — send the file again",
  "checksum mismatch: the file changed on the way — send it again",
  "give the station a name (up to 60 characters), e.g. “Scan PC 1”",
  "a station called “{a}” is already paired — revoke it first, or choose another name",
  "the hub's certificate does not match the pairing code ({a}… ≠ {b}) — someone may be intercepting the network; do not connect, tell the hub admin",
  "a pairing code starts with lexihub:",
  "the pairing code is incomplete (no #)",
  "the pairing code is incomplete (no fingerprint)",
  "the hub address must start with https://",
  "the pairing code is damaged — copy it again from the hub",
  "cannot reach the hub at {a}: {b}",
  "cannot reach the Lexi Hub ({a}): {b}",
  "lost the connection to the Lexi Hub (upload of {a}): {b}",
  "lost the connection to the Lexi Hub: {a}",
  "camera frames are PNG or JPEG",
  "w must be one of {a}",
  "nothing to send overnight — run OCR first (closed and restricted items are never sent)",
  "what must list metadata and/or summary",
  "kind must be metadata or summary",
  "no preview for this kind of file",
  "no preview: {a}",
  "provisional item {a} not found (already sent to the hub?)",
  "not a provisional item id",
  "captured_at must be an ISO time",
  "not connected to a Lexi Hub",
  "a station cannot stop the hub",
  "the capture agent runs on the scan station, not on the hub",
  "capture agent not started",
  "this shot was taken before an item was chosen",
  "source: camera, phone or tethered",
  "live camera only on a private network (this station is {a})",
  "live camera needs the cryptography package",
  "live camera unavailable: {a}",
  "the crash report address must start with https://",
  "this PDF page has no Tesseract text font — run OCR again",
  "kind must be one of {a}",
  "no S3 storage target {a}",
  "this item is being edited at {a} by {b} — you can look at it, but changes wait until they close it (or take it over)",
  "this item is being edited at {a} — you can look at it, but changes wait until they close it (or take it over)",  "{a}: it needs Lexi Digital Scan Pro — Settings → Licence",
  "{a}: the Pro licence has expired — Settings → Licence",
  "this Lexi Hub has no valid Pro licence — stations can view and export, changes wait until the licence is renewed (hub admin: Settings → Licence)",
  "the licence covers {a} PCs and {b} are paired — revoke one, or extend the licence",
  "the licence signature is not valid — use the file Lexi Core sent, unchanged",
  "not a Lexi licence file",
  "this build has no licence key — licences cannot be checked",
  "this item is {a} — it is never sent to an AI service",
  "out of AI credits for this month — buy a top-up (Settings → AI) or wait for the monthly credits; scanning, OCR and export keep working",
  "the Lexi AI service refused the licence: {a}",
  "the AI service answered {a}: {b}",
  "cannot reach the AI service — check the internet connection ({a})",
  "the eLibrary refused the token — check Settings → eLibrary",
  "this eLibrary has no author list yet — update the Lexi importer on the eLibrary server",
  "cannot reach the eLibrary ({a})",
  "the eLibrary answered {a}",
  "set the eLibrary address and token first (Settings → eLibrary)",
  "same name as {a} authority {b}",
  // overnight AI jobs (ai.batch_*)
  "overnight AI jobs run through the Lexi AI service — with your own Gemini key, use Check with AI",
  "nothing to check overnight — run OCR first (closed and restricted items are never sent)",
  "no such overnight job",
  // Pro by subscription (account.py, the Lexi account service)
  "enter the email and password of your Lexi account",
  "wrong email or password",
  "too many attempts — try again in 15 minutes",
  "no paid Pro subscription for {a} on this account — subscribe at {b}",
  "all {a} PCs of the subscription are in use ({b}) — sign one out in the app or at {c}, or add PCs",
  "a Lexi Hub uses all {a} PCs of the subscription — sign the other PCs out first ({b})",
  "cannot reach the Lexi account service — check the internet connection ({a})",
  "this licence belongs to another PC — sign in on this PC instead (Settings → Licence)",
  "the licence's signing certificate is not valid — sign in again (Settings → Licence)",
  "this PC is signed out of the Lexi account — sign in again",
  "the subscription payment did not go through — pay at {a}",
  "the Pro subscription has ended — renew at {a}",
  "this PC was signed out of the Lexi account",
  "this is a Lexi Core staff account — sign in with a customer account",
  "the account service's signing certificate has ended — Lexi Core is renewing it; Pro keeps working meanwhile",
  "the AI returned no answer we could read — try again",
  "Run OCR first — there is no text to check",
];

/** Values inside messages that are words we know: roles, item statuses, field names. */
const WORD = (v: string) => {
  const k = v.trim();
  const cap = k.charAt(0).toUpperCase() + k.slice(1);
  const tw = t(cap);
  return tw !== cap ? tw : t(k);
};

const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const COMPILED = TEMPLATES.map((tpl) => {
  const names: string[] = [];
  const re = esc(tpl).replace(/\\\{([abc])\\\}/g, (_, n) => { names.push(n); return "(.+?)"; });
  return { tpl, names, re: new RegExp(`^${re}$`, "s") };
});
// most specific first: a long template must win over a short one it contains ("{a} pages, …")
COMPILED.sort((x, y) => y.tpl.replace(/\{[abc]\}/g, "").length - x.tpl.replace(/\{[abc]\}/g, "").length);

export function trMsg(message: string | null | undefined): string {
  const m = String(message ?? "").split("\n")[0].trim();
  if (getLang() !== "km" || !m) return m;
  for (const c of COMPILED) {
    const hit = c.re.exec(m);
    if (!hit) continue;
    const vars: Record<string, string> = {};
    c.names.forEach((n, i) => {
      const v = hit[i + 1];
      const w = WORD(v);
      // a value can itself be a list of engine messages ("…; …") — translate each part
      vars[n] = w !== v ? w : v.split("; ").map((part) => trMsg(part)).join("; ");
    });
    const out = t(c.tpl, vars);
    return out === c.tpl ? m : out; // no translation yet → keep the engine's English
  }
  return m;
}

/** QC check names (qc.py `check`) */
export const checkLabel = (c: string) => t({ page_count: "Page count", duplicates: "Duplicates", blank: "Blank page", blurry: "Blurry", page_numbers: "Page numbers", metadata: "Metadata", grade: "Master grade", model: "3D model", decode: "Cannot decode", duplicate_item: "Possible duplicate item", other: "Other" }[c] ?? c);

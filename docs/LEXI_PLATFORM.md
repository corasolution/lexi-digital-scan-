# Lexi platform: licences, AI and updates shared by every Lexi Core app

Status: built and tested in Lexi Digital Scan v1.13 (first app); the customer portal (§7) was added on 22 Nov 2026, Pro by email subscription (§8) in v1.15, overnight AI jobs (§3) in v1.17 (metadata + summaries in v1.21), account email (§7) in v1.18, crash reports (§9) in v1.30, and tests in Cloudflare's own runtime (§3) in v1.31. Copy the pieces listed in §6 into the next Lexi app; do not invent a second scheme.

Decided with Bora (22 Nov 2026):
- Every app has a **Free** and a **Pro** plan in ONE installer. Free needs no account. Pro = sign in with the Lexi account email (subscription, §8), or a signed licence file (institutions, invoiced).
- **AI is Gemini only**, run by Lexi Core; customers never enter a key.
- **AI price = Gemini cost + 50 %.** It's sold as credits, and Pro includes a monthly allowance.
- **Updates and installers live on Cloudflare R2.** No VPS is needed: R2 serves the files and one Cloudflare Worker runs the AI service.

## 1. Pieces

| Piece | Where | What it does |
|---|---|---|
| Licence file `*.lexilic` | On each PC or hub (`<app config dir>/licence.lexilic`) | Says which apps a customer has, which plan, how many PCs, until when |
| Licence key pair (Ed25519) | Private key: offline, with Lexi Core. Public key: built into every app and into the Worker | Signs and verifies licence files |
| `scripts/issue-licence.py` | Lexi Core's release machine | Creates the key pair once; issues licence files |
| Lexi AI service | Cloudflare Worker `ai.lexicoretech.com` + D1 database (`platform/lexi-ai-worker/`) | Holds the Gemini key, checks the licence, meters credits per customer and app |
| Customer portal | The same Worker + D1 at `account.lexicoretech.com` (`src/portal.js`, §7) | Customers: licences, PCs, AI credits and usage, ABA top-ups. Lexi Core admins: customers, users, licences, revoking, margin |
| Account service | The same Worker: `/v1/account/*` (`src/account.js`, §8) | App sign-in with email, seats per PC, short licences signed by the online key the root key certified, ABA subscriptions charged daily |
| Crash reports | The same Worker: `POST /v1/crash-reports/<app>` (`src/crash.js`, §9) | Receives the apps' opt-in, scrubbed crash reports; Lexi Core admins read them grouped at `/admin/crashes` |
| Update storage | R2 bucket `lexi-updates` on `updates.lexicoretech.com` | Installers, signatures and `latest.json` for every app |
| Update keys | One key pair per app (Tauri updater) | Signs installers; each app accepts only its own key |

## 2. Licence file

```json
{"lexi_licence": 1, "id": "LXL-2026-0001", "issued": "2026-11-22",
 "customer": {"id": "mot", "name": "Ministry of Public Works and Transport"},
 "apps": {"lexi-digital-scan": {"plan": "pro", "pcs": 5, "expires": "2027-11-30", "features": ["*"], "ai_credits_month": 5000},
          "lexi-ereader":      {"plan": "pro", "pcs": 20, "expires": "2027-11-30", "features": ["*"], "ai_credits_month": 0}},
 "sig": "<base64 Ed25519 signature>"}
```

**How the licence is signed and read**
- **Signature:** the signature covers the canonical JSON of everything except `sig`: keys sorted at every level, no spaces, raw UTF-8. That's Python `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)`; the Worker's `canonical()` produces the same bytes.
- **One file, several apps:** one customer licence can cover several apps. Each app reads only its own entry under `apps.<app id>`. If its entry is missing, the app runs Free and shows "this file is for other Lexi apps".
- **Features:** `"*"`, or a list of the app's own feature names. Lexi Digital Scan's names are `ai`, `hub`, `library_formats`, `masters`, `qc`, `arrangement`, `storage` and `3d`.

**State**

| State | When | Features |
|---|---|---|
| `active` | Before `expires` | All features in the licence |
| `grace` | Up to 30 days after `expires` (7 for a subscription licence, §8) | Still all |
| `expired` | After the grace period | None, so the app runs Free |
| — | A damaged or forged file | Free, never a crash |

**PCs**
- A hub counts its paired stations against `pcs`.
- The Worker multiplies the monthly AI credits by `pcs`.
- A desktop doesn't count PCs; it trusts the licence.

**Rules for every app**
1. **The engine or backend enforces the licence,** never only the UI.
2. **Archive and user safety is never paid.** Reads, originals, history, recovery and a full export of the user's own data always work. Data made with Pro stays readable after a lapse.
3. **The public key is compiled in.** A frozen or release build never reads it from the environment. Lexi Digital Scan's `build-engine.sh` writes `_licence_key.py` from `LEXI_LICENCE_PUBKEY` and, with `LEXI_RELEASE=1`, refuses the test key. A source run may take the key from the environment, for tests and development only.
4. **Trials are licence files with `"plan": "trial"` and a short expiry,** issued by Lexi Core. There's no local trial clock to tamper with.

```bash
scripts/issue-licence.py --new-key ~/.lexi/licence.key        # once; prints the PUBLIC key; back the private key up offline
scripts/issue-licence.py --key ~/.lexi/licence.key --id LXL-2026-0001 --customer mot \
  --name "Ministry of Public Works and Transport" \
  --app lexi-digital-scan:pro:5:2027-11-30:5000 > mot.lexilic
#     --app <app>:<plan>:<pcs>:<expires>:<AI credits per PC per month>[:feature,feature]
```

## 3. Lexi AI service (Cloudflare Worker)

**Authentication on every call**
- `Authorization: Lexi-Licence <base64 of the licence file>`, plus `X-Lexi-Install: <install id>`.
- The Worker verifies the signature with the same public key and checks the app's entry, expiry plus grace, and the `ai` feature.
- It also checks the `revoked` table. A revoked licence is refused within one call; there's no waiting for expiry.

**`POST /v1/generate`**
- Request:
  ```
  {app, app_version, task, tier: "lite" | "quality", parts: [Gemini parts: {text} | {inline_data}], json: true, max_output_tokens}
  ```
- Response 200: `{text, model, usage: {input_tokens, output_tokens}, credits_charged, credits_left}`.
- Errors:
  - 402: out of credits
  - 401 or 403: licence missing, invalid, revoked or expired
  - 502: Gemini failed

**`GET /v1/credits?app=…`**
- Response: `{credits_left, included, included_left, bought_left, period, period_end}`.

**Credits: always cost + 50 %**
- `credits = gemini_cost_usd × 1000`, kept to 0.01 credit (minimum 0.01), where 1 credit is $0.0015. There is no rounding up to whole credits: an early version did that and charged a $0.0004 call as $0.0015, a 311% margin instead of 50%.
- `gemini_cost_usd` comes from the real token counts (input, plus output and thinking) × the model's price in `PRICES`.
- When Google changes a price, change `PRICES` in `wrangler.toml` and the margin stays exactly 50 %. Flash goes to $1.50 / $7.50 on 1 January 2027.

**Allowances**
- **Included credits:** `ai_credits_month × pcs` per customer and app, per UTC calendar month, with no rollover. They're spent first.
- **Top-ups:** spent next, the ones that expire soonest first, each valid 12 months.
- An app shows an estimate before a job and the real charge after.

**Models**
- `MODELS` maps each tier to a model: `lite` (volume work) is `gemini-3.1-flash-lite`, `quality` is `gemini-3.6-flash`.
- Use a **paid-tier** Gemini key only: on the free tier Google may use the data to improve its products.

**Logging:** every call goes into `calls` with customer, app, install, task, model, tokens and credits. That's the usage report per customer and app, and the margin check.

**Deploy:** `scripts/deploy-platform.sh` checks everything first and tells you what to fix (v1.32):

```bash
scripts/deploy-platform.sh            # no account needed: wrangler.toml placeholders + JSON vars, both test suites, Cloudflare bundle
cd platform/lexi-ai-worker
npx wrangler login                    # once, as Lexi Core's Cloudflare account (Workers Paid: Email Service needs it)
npx wrangler d1 create lexi-ai        # paste the id into wrangler.toml; also paste LICENCE_PUBKEY
npx wrangler d1 execute lexi-ai --remote --file schema.sql   # safe to run again: every table is IF NOT EXISTS
npx wrangler secret put GEMINI_KEY    # PAID-tier key
npx wrangler secret put SETUP_TOKEN   # a long random string, for the first admin
cd ../..
scripts/deploy-platform.sh --remote   # + signed in, secrets set (names only), every schema.sql table in D1
scripts/deploy-platform.sh --go       # all of that, then wrangler deploy, then a smoke test of both domains
```

- The smoke test expects `ai.lexicoretech.com/v1/credits` → 401 (asks for a licence), `account.lexicoretech.com/login` → 200, and an empty crash report → 400. These were checked against the Worker in workerd.
- Not blocking ("later" lines): the ABA merchant id and key (ABA is on hold, so the portal says PayWay is not set up), the sandbox `ABA_BASE`, and `SIGNER_CERT` / `SIGNER_KEY` (needed only for subscription licences).
- After the first deploy: open `/setup?token=<SETUP_TOKEN>` once to create the first admin, then point one test PC at `https://ai.lexicoretech.com/v1` and run one AI check.
- Cloudflare Email Service: onboard `lexicoretech.com` there before the first signup; until then sign-up emails fail and show in `mail_log`.

**Top-ups:** customers buy them in the portal (§7), and admins add invoiced credits there. The raw SQL, for emergencies:

```bash
wrangler d1 execute lexi-ai --remote --command \
  "INSERT INTO topups(customer, app, credits, bought, expires, payment_ref) VALUES('mot','lexi-digital-scan',10000,'2026-11-22','2027-11-22','ABA-…')"
```

**Revoking a licence:**

```bash
wrangler d1 execute lexi-ai --remote --command "INSERT INTO revoked VALUES('LXL-2026-0001','2026-11-22','refund')"
```

**Overnight jobs (v1.17): half the credits, results within a day**
- `POST /v1/batch` `{app, task, tier, requests: [{key, parts, max_output_tokens}], json, estimate}` → `{batch, status: "pending", requests, model}`. The Worker submits one Gemini Batch job (`models/<model>:batchGenerateContent`, inline requests) and keeps a `batches` row in D1. At most 500 requests per job; the app splits larger sets and stays under ~15 MB of inline requests per job (Gemini's limit is 20 MB).
- `GET /v1/batch/<id>` → `pending`, `done` (with `results: [{key, text | error}]` and `credits_charged`) or `failed` (nothing charged). `POST /v1/batch/<id>/cancel` cancels a pending job.
- **Price:** the credits of the same calls run at once, halved: `max(0.01, round(Σ credits / 2, 0.01))`. Google charges half for batch jobs, and that saving is passed on in full. The charge happens once, when the job first comes back done (a conditional `UPDATE … WHERE status='pending'`), and is logged in `calls` as `<task> (overnight)`.
- Gemini's documentation is inconsistent about where the state and the inline results live, so the Worker reads both forms (`metadata.state` or `state`; `response.inlinedResponses[.inlinedResponses]` or `dest.inlinedResponses`). It maps results by `metadata.key`, or by order when there is no key. **Check this against the real API before going live.**
- **Tasks so far (Lexi Digital Scan):** `page_check` (lite tier: page image + OCR text, one request per page) and, since v1.21, `catalogue` (quality tier: per item a `metadata:<item>` request for Dublin Core suggestions and/or a `summary:<item>` request for a Khmer + English summary; both kinds share one job because they use the same model). The Worker treats every task alike: the tier picks the model, `task` is only logged. Another Lexi app adds a task by sending its own keys and prompts.
- With the customer's own Gemini key there are no overnight jobs: the app says to use the immediate check.

**Local test harness:** `node --no-warnings dev-server.mjs` runs the same `src/index.js` and `src/portal.js` on Node's SQLite (`d1-shim.mjs` + `schema.sql`, so the real SQL runs), with stand-ins for Gemini and ABA. The Lexi Digital Scan suite and `npm test` drive it end to end.

**In Cloudflare's runtime (v1.31):** `npm run test:workerd` runs the same Worker in workerd (`wrangler dev --local`) with a local D1 built from `schema.sql`, and the stand-in Gemini over HTTP. It checks what Node cannot: the module loads, Web Crypto Ed25519 and PBKDF2, D1 itself, the `EMAIL` binding and the cron handler. Run both before every `wrangler deploy`. **`src/index.js` may export only the Worker** (`export default`); shared code lives in `src/lib.js`. A named constant exported from `index.js` stops the Worker from starting on Cloudflare; the Node harness doesn't notice, but this test does.

## 4. Updates on R2

**Layout for every app**

```
updates.lexicoretech.com/
  <app>/latest.json                         ← the updater reads this (Cache-Control: no-cache)
  <app>/<version>/<os-cpu>/<installer>      ← + .sig; e.g. lexi-digital-scan/1.13.0/windows-x86_64/…-setup.exe
```

- Editions are separate app ids: `lexi-digital-scan` (core) and `lexi-digital-scan-3d`.
- `scripts/update-manifest.mjs` builds the layout and `scripts/upload-release.py` uploads it. The upload rules:
  - Installers go first and every `latest.json` goes **last**, so a PC never sees a version whose file isn't there yet.
  - Only the newest 3 versions are kept, so you can roll back by pointing `latest.json` at the previous one.
- Credentials: `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`, with `R2_BUCKET=lexi-updates`.
- Cost: R2 has no egress fees and the free tier includes 10 GB of storage.

**What the app does**
- It checks 1 minute after start and every 6 hours, then downloads in the background.
- **Nothing is installed while someone is working.** The update installs when the app closes, or on "Restart now". The app offers that button only with no item or scan screen open and an empty processing queue.
- An admin sets the policy: automatic, notify only, or off.

**PCs without internet: updates through the Lexi Hub (v1.16)**
- The hub copies each app's newest release from R2 at start and every 6 hours: `<app>/latest.json` plus the installer for every platform. Files go first and its own manifest last; it keeps 2 versions.
- **A hub with no internet either** takes a release from a USB stick: `lexi-engine hub --root … --updates-import <folder>`. The folder has the same layout as on R2, for example the `dist-release/` folder that `release.sh` makes.
- A paired station asks its hub first: `GET <hub>/updates/<app>/latest.json` with `Authorization: Station <token>`, over the hub's pinned TLS. The manifest's URLs point at the hub, and its signatures are the release's own.
- The station's updater checks each signature against the update key built into the app, exactly as for R2. A hub cannot change an installer.
- When the hub has nothing newer, or can't be reached, the station asks R2 as before.
- Only paired stations get files; nothing outside the mirror folder is ever served.
- Admins see what the hub holds in Settings → Lexi Hub → Updates for the stations (RPC `hub.updates`, `hub.updates_sync`).
- Turn it off with `--no-update-mirror`. The mirror folder is `<hub secrets dir>/hub-updates`, or `LEXI_HUB_UPDATES_DIR`; the R2 address is `LEXI_UPDATES_URL`.
- Code: `engine/lexi_engine/update_mirror.py` (hub) and `app/src-tauri/src/updates.rs` (station: `update_check`, `update_download` and `update_install`, used by `AutoUpdate.tsx` and Settings → Updates).

## 5. Costs

| Item | Cost |
|---|---|
| R2 (updates) | $0 within the free tier, then $0.015/GB-month; downloads free |
| Worker + D1 | Workers Free or Paid plan; check current Cloudflare pricing before launch |
| Gemini | Pass-through + 50 % via credits (§3) |

## 6. Reusing this in the next Lexi app

1. **Pick an app id,** such as `lexi-ereader`. Use it in licences, the update layout and AI calls.
2. **Copy the licence module.** Copy `engine/lexi_engine/licence.py` (Python apps), or port `verify` and `evaluate`; keep the canonical JSON identical. Change `APP_ID`, the feature names and `LABEL`.
3. **Build the public key in** at build time, and refuse the test key in release builds.
4. **Call the AI service** with `Lexi-Licence` auth; never ship a Gemini key. Show estimate → confirm → actual charge, and never send private or restricted user data.
5. **Generate a new Tauri update key** for the app, set its endpoint to `https://updates.lexicoretech.com/<app>/latest.json`, and copy `AutoUpdate.tsx`.
6. **Add the app to the release:** `scripts/upload-release.py dist-release <app>`.
7. **Crash reports:** add the app id to `CRASH_APPS` in `wrangler.toml` and post reports (schema `lexi-<app>/crash@1`, §9) to `https://ai.lexicoretech.com/v1/crash-reports/<app>`, opt-in only.

## 7. Customer portal (`account.lexicoretech.com`)

The same Worker and D1 database as the AI service (`src/portal.js`). It's server-rendered HTML with no build step. Customer pages are in English and Khmer; admin pages are in English.

**Customers can:**
- see each Lexi app on their licence, with plan, PCs and expiry (grace or expired is flagged), and download the licence file;
- see their AI credits: included this month, top-ups, and use by month;
- buy a top-up with **ABA PayWay**, and see their payments.

**Lexi Core admins can:**
- create customers and their user accounts, and reset passwords (this ends that user's sessions);
- **upload licence files**, revoke a licence, and add credits by hand (for invoices or bank transfers);
- see AI use per customer, app and model, with Gemini cost and the margin;
- re-check a pending payment with ABA.

**The licence private key never lives here.** Licences are still issued offline with `scripts/issue-licence.py`. The portal only checks that an uploaded file's signature is valid and that it's for this customer.

**Payments: an ABA top-up is credited only when ABA's Check Transaction confirms it**
1. "Buy" saves a `payments` row (`pending`, `tran_id`) and shows a form that posts to PayWay's purchase API. The form's hash is HMAC-SHA512 with the merchant API key, Base64, over PayWay's field order; fields not sent are empty strings.
2. PayWay calls back `return_url` = `/aba/pushback`, and the customer returns to `/payment/<tran_id>`. Neither is trusted on its own: both only trigger the check in step 3.
3. The Worker calls **Check Transaction** (`/api/payment-gateway/v1/payments/check-transaction-2`, hash over `req_time + merchant_id + tran_id`). It credits the top-up only when `payment_status_code` is 0 (APPROVED) **and** the amount and currency match.
4. Each top-up is credited once: `topups.payment_ref = "ABA-<tran_id>"` has a unique index.

Declined, refunded and cancelled payments are marked failed. A payment stuck as pending can be re-checked from its customer's admin page.

**Security**
- **Passwords:** PBKDF2-SHA256 with 100,000 iterations (the Workers maximum). Five wrong passwords lock the account for 15 minutes.
- **Sessions:** a random 32-byte token in an `HttpOnly; Secure; SameSite=Lax` cookie, valid 7 days. Only its SHA-256 is stored.
- **Forms:** every POST must carry this site's `Origin`. The ABA callback is the only exception, and it only triggers a check.
- **Pages:** all output is HTML-escaped, with a strict CSP and `frame-ancestors 'none'`.
- **First admin:** created once at `/setup?token=<SETUP_TOKEN>`, and only while there is no admin.

**Setting it up:**
```bash
wrangler d1 execute lexi-ai --remote --file schema.sql      # the same schema file (adds the portal tables)
wrangler secret put ABA_API_KEY                              # from ABA when the merchant account is approved
wrangler secret put SETUP_TOKEN                              # a long random string; open /setup?token=… once
# wrangler.toml: ABA_MERCHANT_ID, ABA_BASE (sandbox until ABA gives the production URL), TOPUP, PORTAL_URL
wrangler deploy
```

**Before going live with ABA:**
- In the PayWay sandbox, check that `return_url` is accepted as sent; some older merchant setups expect it Base64-encoded.
- Whitelist `account.lexicoretech.com` with ABA.
- Ask ABA for the production base URL.

**Account email (v1.18, `src/mail.js`)**
- Sent with **Cloudflare Email Service** (beta; Workers Paid plan): the `EMAIL` binding (`[[send_email]]` in wrangler.toml) from `MAIL_FROM`, an address on a domain onboarded to Email Service. Every message is in English and Khmer, as text and HTML. Each send is logged in `mail_log` (ok or the error). The sender is one function (`send`), so another provider can replace it.
- **Confirm the address:** signup emails a link (48 hours). A customer can sign in and look around, but **subscribing needs a confirmed email**, and the home page offers "Send the link again" (3 an hour).
- **Forgot your password?** (`/forgot`, also linked from the app's sign-in): the same answer whether or not the address has an account, so nobody can probe for accounts. At most 3 links an hour per user, each valid 1 hour and usable once. Choosing a new password also confirms the address, ends that user's portal sessions and kills their other reset links. PCs that are signed in keep working (their device token is separate).
- **Invitations:** an admin who adds a user with no password sends them a link (7 days) to choose one, so no password goes over Telegram. "Email a reset link" on the customer's admin page.
- **Notices:** a receipt for each paid top-up and subscription payment (to confirmed users), and an email for each declined renewal ("we try again tomorrow", then "will not be tried again").
- Links carry a random 32-byte token; only its SHA-256 is stored (`email_tokens`), and using it is a conditional update, so it works exactly once.
- **Before going live:** onboard lexicoretech.com in Email Service (it adds the DNS records), and send a test to Gmail, Outlook and a ministry address to check they don't land in spam.

**Tests:** `cd platform/lexi-ai-worker && npm test` runs the real Worker under `dev-server.mjs`. D1 is Node's built-in SQLite with `schema.sql`, behind `d1-shim.mjs`, with stand-ins for Gemini and PayWay. The engine suite also runs these tests.

## 8. Pro by subscription: sign in with email (v1.15)

**Free needs no account and no login.** Operator PINs stay optional, as before. **Pro** comes one of two ways:
- **Subscription (most customers):** subscribe at `account.lexicoretech.com`, then sign in with that email in the app (Settings → Licence) on each PC.
- **Licence file (institutions that pay by invoice, such as MoT):** signed offline and installed as before (§2). Both work side by side.

**How it works**
1. The customer creates an account at `/signup` (no admin needed) and subscribes: number of PCs, monthly or yearly.
2. **Monthly:** the first payment links the customer's ABA account or card. It uses PayWay's Subscription API (`token_flag=CITR_FIX`, `frequency=1M`, `ctid` = one id per subscription). PayWay then sends the saved token (`pwt`) to `/aba/cof`. A daily cron (`[triggers]`, 08:00 Phnom Penh) charges that token when the subscription ends within a day: Payment API `v3/purchase/payment-credential`, `token_flag=MITR_FIX`. **Yearly:** one ordinary payment a year with no saved token; the customer renews in the portal.
3. Every payment counts only after **Check Transaction** confirms it (§7), and each is applied once. A subscription payment adds one month (or 12) from the paid date, so paying early loses nothing.
4. **App sign-in** (`POST /v1/account/signin`) checks the password, using the same lockout as the portal, then the subscription and the free seats. It returns a device token and a licence. The password is never stored on the PC.
5. The app renews quietly: at start, every 12 hours, at most once a day, and sooner when fewer than 25 days are left. Calls are `POST /v1/account/refresh` with `Authorization: Device <token>`.

**The licence a PC gets**
- It is the normal licence format (§2), plus `account`, `device`, `install` (this PC's install id) and `signer`.
- `expires` = the paid date, at most 35 days ahead.
- It is **bound to the PC**: copied to another PC it is Free ("belongs to another PC").
- Grace is **7 days**, not 30, because it renews itself. A week covers a long time offline.

**Seats**
- One PC signed in = one seat. Signing in again on the same PC takes no new seat.
- When all seats are taken, the app names the PCs using them.
- A seat is freed by signing out in the app, or with "Sign this PC out" in the portal. That PC's AI calls stop at once, and its licence goes at its next refresh.
- A **Lexi Hub** signs in with `lexi-engine hub --root … --signin <email>` and takes **all** the seats; its stations then use the hub's licence. The hub renews itself every 12 hours.

**The signing key: the root key stays offline**
- The account service signs with an **online key** (`SIGNER_KEY`).
- The root key gives that key a **certificate** (`SIGNER_CERT`, made by `scripts/issue-licence.py --signer`). The certificate allows only licences of at most `max_days` (40) per app entry, issued while it is valid (120 days), for its listed apps.
- The engine and the Worker check all of this (`licence.py _check_signer`, `index.js verifyLicence`).
- If the online key is ever stolen, the thief can only make short licences until the certificate ends. Make a new certificate about every 4 months; the admin home page warns 30 days before it ends.

```bash
scripts/issue-licence.py --key ~/.lexi/licence.key --signer --signer-days 120 --max-days 40 \
    --signer-apps lexi-digital-scan,lexi-digital-scan-3d > signer.json
wrangler secret put SIGNER_CERT     # the "cert" object, as JSON
wrangler secret put SIGNER_KEY      # "private_key"
rm signer.json
```

**Payment problems**
- **Declined:** a declined renewal makes the subscription `past_due`, and it is retried the next day. After 3 declines it is `lapsed` and never charged again. Pro then ends with the paid date plus 7 days of grace, and the app says to pay in the portal.
- **Cancel:** stops the charges, and Pro runs until the paid date. "Keep the subscription" undoes a cancel.
- **Pending:** a renewal ABA has not confirmed yet is re-checked, never charged twice.
- **Saved token:** a token callback can replace an already-saved token only with a valid `X-PAYWAY-HMAC-SHA512` signature. A token whose status is removed or frozen stops the charges.

**Changing PCs** (v1.22, "Change PCs" in the portal):
- **More PCs:** the customer pays now only for the days left of the paid period: price × extra PCs × days left ÷ days in the period, to the cent (1 PC added on 25 Dec, paid until 15 Jan = $20 × 21/31 = $13.55). It is a one-off ABA payment (kind `sub-addpcs`, no token flag; the saved token stays for renewals). When Check Transaction confirms it, the PCs count at once and the paid date does not move; the next payment is the full price for the new number. Each payment adds the PCs it was priced for, once.
- Under `PRORATE_MIN` (default $1.00, e.g. on the last day) the PCs are added at once with no payment.
- **Fewer PCs:** set as `pcs_next` and applied with the next payment (the monthly renewal, or the next yearly payment). Refused while more PCs are signed in than the new number; the portal says how many to sign out.
- A yearly subscription also keeps "Renew for a year"; a monthly one with no saved ABA account gets "Pay the next month now".
- Lexi Core can set any subscription by hand on the customer's admin page, for invoices or corrections.

**Prices** are in `PLANS` (wrangler.toml): $20 per PC a month or $240 per PC a year, with 5,000 AI credits per PC a month. AI included = credits × PCs, as with licence files.

**Before going live (ABA sandbox)**
- ABA must enable **Credentials on File** on the merchant account (error 30 means it isn't).
- Set the token callback URL (Outlet Profile → Services → Credential on File) to `https://account.lexicoretech.com/aba/cof`.
- Confirm three things that ABA's documentation leaves open:
  - the Subscription hash order (ours follows the documented 25 fields; `ctid` is sent but not hashed);
  - the token callback's field names;
  - whether `amount` is hashed as sent (`40.00`).

**Tests**
- `npm test` covers the whole flow (`test/subscription.test.mjs`):
  - signup, and the Subscription form and its hash;
  - Pro only after ABA confirms, applied once;
  - the token callback, and an unsigned replacement refused;
  - seats, including the hub taking all seats;
  - licences that are short, bound to the PC and certified, with long, backdated, wrong-app and uncertified ones refused;
  - AI credits, sign-out, renewal by token, three declines leading to lapsed, cancel and resume, yearly, and the admin's manual subscription.
  - PCs mid-period: the part-period price, seats at once, applied once, the paid date unchanged; fewer PCs refused while signed in, then applied at renewal; under $1 added free.
- The engine suite (`test_pro_subscription_…`) runs the app side against the real Worker: sign-in, copy to another PC, refresh, lapsed, signed out in the portal, sign-out, offline and the 7-day grace.

## 9. Crash reports (v1.30)

Every Lexi app may send **opt-in** crash reports (off until a station's admin turns them on). The app writes each report on the PC first, the admin can read it there, and only then does it leave.

**Endpoint.** `POST https://ai.lexicoretech.com/v1/crash-reports/<app>` with JSON, at most 16 KB. No licence or account is needed, because Free stations send reports too. The app id must be in `CRASH_APPS` (`wrangler.toml`; default `lexi-digital-scan`, `lexi-digital-scan-3d`, `lexi-ereader`).

| Answer | Meaning | What the app does |
|---|---|---|
| `202 {ok, group}` | Stored | Deletes its copy |
| `400` / `404` / `405` / `413` | Not a report, an unknown app, not POST, or too large | Keeps it (the user can clear it) |
| `429` | More than 50 reports today from this PC, or 5,000 today in all | Keeps it and tries again later |

**What a report holds** (schema `lexi-scan/crash@1`, written by `engine/lexi_engine/crash.py` and the Rust panic hook):
- `kind`: `engine` or `app`, and the time (`at`, or `at_unix` from Rust);
- `install_id`: random, per PC;
- versions: `app_version`, `os`, `machine`, `python`, `frozen`;
- `method` and `param_names`: the call's name and its parameter names, never their values;
- the error: `exception`, a scrubbed `message`, and `frames` (module, line, function; Lexi's own code only).

**What the service keeps.** It trusts nothing it receives:
- **Fields:** only the ones above. Each is clamped to its shape, the message is scrubbed again (paths, URLs and email addresses removed), and frames that look like file paths are dropped.
- **PCs:** the install id is stored only as a one-way hash, and the sender's IP address is never stored.
- **Grouping:** reports are grouped by app, kind, exception and the module and function of each frame. Line numbers are left out, so the same bug in a later version stays in the same group.
- **Volume:** each group keeps its last 20 reports, plus a count, the range of versions, and first and last seen.

**Admin view** (`account.lexicoretech.com/admin/crashes`, Lexi Core admins only):
- The list shows groups that are not fixed, or all of them.
- Each group shows where it happens, its versions, how many reports and how many PCs, and the latest reports.
- **Mark fixed in version X:** a later report from X or a newer version reopens it as "came back"; a report from an older version leaves it fixed.

**Tests:**
- `test/crash.test.mjs`: refusals, cleaning, hashing, grouping across versions, the Rust shape, the daily limits, keeping 20, and the admin pages, including fix, came back and reopen.
- The engine suite's `test_crash_reports_reach_the_real_lexi_service` sends real engine reports to the real Worker.

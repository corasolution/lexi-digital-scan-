-- D1 schema for the Lexi AI service (wrangler d1 execute lexi-ai --file schema.sql)
CREATE TABLE IF NOT EXISTS usage   (customer TEXT, app TEXT, period TEXT, used REAL NOT NULL DEFAULT 0,
                                    PRIMARY KEY (customer, app, period));
CREATE TABLE IF NOT EXISTS topups  (id INTEGER PRIMARY KEY, customer TEXT, app TEXT, credits INTEGER, used REAL DEFAULT 0,
                                    bought TEXT, expires TEXT, payment_ref TEXT);
CREATE TABLE IF NOT EXISTS revoked (licence_id TEXT PRIMARY KEY, at TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS calls   (ts TEXT, customer TEXT, app TEXT, install TEXT, task TEXT, model TEXT,
                                    in_tok INTEGER, out_tok INTEGER, credits REAL);
CREATE INDEX IF NOT EXISTS calls_customer ON calls(customer, app, ts);

-- Customer portal (v1.15, src/portal.js): account.lexicoretech.com
CREATE TABLE IF NOT EXISTS customers (id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT);
CREATE TABLE IF NOT EXISTS users     (id TEXT PRIMARY KEY, customer TEXT, email TEXT UNIQUE NOT NULL, name TEXT,
                                      pw_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'customer', created TEXT,
                                      failed INTEGER NOT NULL DEFAULT 0, locked_until TEXT, email_verified TEXT);
CREATE TABLE IF NOT EXISTS sessions  (token_hash TEXT PRIMARY KEY, user TEXT NOT NULL, expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS licences  (id TEXT PRIMARY KEY, customer TEXT NOT NULL, doc TEXT NOT NULL, issued TEXT, uploaded TEXT);
CREATE TABLE IF NOT EXISTS payments  (tran_id TEXT PRIMARY KEY, customer TEXT NOT NULL, app TEXT NOT NULL, user TEXT,
                                      kind TEXT NOT NULL, credits INTEGER, amount TEXT NOT NULL, currency TEXT NOT NULL,
                                      status TEXT NOT NULL, created TEXT, paid TEXT, aba_status TEXT, topup_id INTEGER,
                                      sub_id INTEGER, months INTEGER, pcs INTEGER);
CREATE INDEX IF NOT EXISTS payments_customer ON payments(customer, created);
CREATE UNIQUE INDEX IF NOT EXISTS topups_payment ON topups(payment_ref) WHERE payment_ref IS NOT NULL;

-- Pro by subscription (v1.15, src/account.js): sign in with email in the app; a PC = a seat
CREATE TABLE IF NOT EXISTS subscriptions (id INTEGER PRIMARY KEY, customer TEXT NOT NULL, app TEXT NOT NULL,
                                      plan TEXT NOT NULL DEFAULT 'pro', pcs INTEGER NOT NULL DEFAULT 1, pcs_next INTEGER,
                                      billing TEXT NOT NULL DEFAULT 'month', status TEXT NOT NULL DEFAULT 'pending',
                                      paid_until TEXT, ai_credits_month INTEGER NOT NULL DEFAULT 0,
                                      ctid TEXT UNIQUE, pwt TEXT, card TEXT, retries INTEGER NOT NULL DEFAULT 0, last_try TEXT,
                                      created TEXT, cancelled TEXT, note TEXT, UNIQUE (customer, app));
CREATE TABLE IF NOT EXISTS devices   (id TEXT PRIMARY KEY, customer TEXT NOT NULL, app TEXT NOT NULL, user TEXT,
                                      install TEXT NOT NULL, name TEXT, kind TEXT NOT NULL DEFAULT 'pc',
                                      token_hash TEXT UNIQUE NOT NULL, created TEXT, last_seen TEXT, signed_out TEXT);
CREATE INDEX IF NOT EXISTS devices_customer ON devices(customer, app, signed_out);

-- Overnight AI jobs (v1.17): Gemini Batch API, half price; results kept until fetched + 7 days
CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, gemini_name TEXT NOT NULL, customer TEXT NOT NULL, app TEXT NOT NULL,
                                    install TEXT, task TEXT, model TEXT, n INTEGER, status TEXT NOT NULL, created TEXT,
                                    done TEXT, credits REAL, keys TEXT, results TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS batches_customer ON batches(customer, app, created);

-- Account email (v1.18, src/mail.js): verify an address, reset or set a password; only the token's SHA-256 is kept
CREATE TABLE IF NOT EXISTS email_tokens (token_hash TEXT PRIMARY KEY, user TEXT NOT NULL, kind TEXT NOT NULL,
                                         created TEXT NOT NULL, expires TEXT NOT NULL, used TEXT);
CREATE INDEX IF NOT EXISTS email_tokens_user ON email_tokens(user, kind, created);
CREATE TABLE IF NOT EXISTS mail_log (id INTEGER PRIMARY KEY, ts TEXT, to_addr TEXT, kind TEXT, ok INTEGER, error TEXT);

-- Crash reports from the apps (v1.30, src/crash.js): grouped by fingerprint; the last 20 reports per group kept
CREATE TABLE IF NOT EXISTS crash_groups (fp TEXT PRIMARY KEY, app TEXT NOT NULL, kind TEXT, exception TEXT, message TEXT,
                                         frames TEXT, place TEXT, first_seen TEXT, last_seen TEXT, count INTEGER NOT NULL DEFAULT 0,
                                         first_version TEXT, last_version TEXT, status TEXT NOT NULL DEFAULT 'open',   -- versions: lowest–highest seen
                                         resolved_in TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS crash_reports (id INTEGER PRIMARY KEY, fp TEXT NOT NULL, received TEXT NOT NULL, at TEXT,
                                          install TEXT, app_version TEXT, os TEXT, machine TEXT, python TEXT, frozen INTEGER,
                                          method TEXT, param_names TEXT, message TEXT, frames TEXT);
CREATE INDEX IF NOT EXISTS crash_reports_fp ON crash_reports(fp, id);
CREATE INDEX IF NOT EXISTS crash_reports_day ON crash_reports(received);

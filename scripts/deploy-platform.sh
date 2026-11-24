#!/usr/bin/env bash
# Lexi platform (platform/lexi-ai-worker): checks before a deploy, then the deploy itself (v1.32).
#
#   scripts/deploy-platform.sh            offline checks: placeholders, tests, Cloudflare bundle (no account needed)
#   scripts/deploy-platform.sh --remote   + signed-in checks: secrets set, D1 database exists and has every table
#   scripts/deploy-platform.sh --go       all of the above, then `wrangler deploy`, then a smoke test of both domains
#
# Sign in first for --remote / --go:  npx wrangler login   (or CLOUDFLARE_API_TOKEN for CI)
# Nothing here reads or prints a secret's value: `wrangler secret list` returns names only.
set -euo pipefail
cd "$(dirname "$0")/../platform/lexi-ai-worker"

MODE=offline
case "${1:-}" in
  "") ;;
  --remote) MODE=remote ;;
  --go) MODE=go ;;
  *) echo "usage: $0 [--remote|--go]" >&2; exit 2 ;;
esac

fail=0
ok()   { printf '  \033[32mok\033[0m    %s\n' "$*"; }
warn() { printf '  \033[33mlater\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31mFIX\033[0m   %s\n' "$*"; fail=1; }
step() { printf '\n%s\n' "$*"; }
WR="npx --no-install wrangler"

# ---------------------------------------------------------------- 1. wrangler.toml
step "1. wrangler.toml"
grep -q 'database_id = "REPLACE' wrangler.toml && bad "database_id: run 'npx wrangler d1 create lexi-ai' and paste the id" || ok "D1 database id set"
if grep -q 'LICENCE_PUBKEY = "REPLACE' wrangler.toml; then
  bad "LICENCE_PUBKEY: paste Lexi Core's licence PUBLIC key (scripts/issue-licence.py --new-key prints it)"
else
  key=$(sed -n 's/^LICENCE_PUBKEY = "\(.*\)"/\1/p' wrangler.toml)
  # an Ed25519 public key is 32 bytes = 44 base64 characters
  if [ "$(printf %s "$key" | base64 -d 2>/dev/null | wc -c)" = 32 ]; then ok "LICENCE_PUBKEY is a 32-byte key"; else bad "LICENCE_PUBKEY is not a base64 Ed25519 public key"; fi
fi
# ABA is on hold: the portal shows "ABA PayWay is not set up" until these exist, everything else works
grep -q 'ABA_MERCHANT_ID = "REPLACE' wrangler.toml && warn "ABA_MERCHANT_ID not set: online payment stays off (ABA is on hold)" || ok "ABA merchant id set"
grep -q 'checkout-sandbox' wrangler.toml && warn "ABA_BASE is the sandbox" || ok "ABA_BASE is production"
node -e '
  const t = require("fs").readFileSync("wrangler.toml", "utf8");
  for (const k of ["MODELS", "PRICES", "CRASH_APPS", "TOPUP", "PLANS"]) {
    const m = t.match(new RegExp("^" + k + " = \x27(.*)\x27", "m"));
    if (!m) { console.log("missing " + k); process.exit(1); }
    JSON.parse(m[1]);
  }
  const M = JSON.parse(t.match(/^MODELS = \x27(.*)\x27/m)[1]), P = JSON.parse(t.match(/^PRICES = \x27(.*)\x27/m)[1]);
  for (const m of Object.values(M)) if (!P[m]) { console.log("no price for " + m); process.exit(1); }
' && ok "MODELS / PRICES / CRASH_APPS / TOPUP / PLANS are valid JSON, every model has a price" || bad "a JSON var in wrangler.toml is broken (see above)"

# ---------------------------------------------------------------- 2. tests
step "2. tests"
npm test --silent >/tmp/lexi-deploy-node.log 2>&1 && ok "Node tests" || bad "Node tests failed: /tmp/lexi-deploy-node.log"
npm run --silent test:workerd >/tmp/lexi-deploy-workerd.log 2>&1 && ok "Cloudflare-runtime test (workerd)" || bad "workerd test failed: /tmp/lexi-deploy-workerd.log"

# ---------------------------------------------------------------- 3. bundle
step "3. Cloudflare bundle"
out=$(mktemp -d)
if $WR deploy --dry-run --outdir "$out" >/tmp/lexi-deploy-dry.log 2>&1; then
  size=$(gzip -c "$out/index.js" | wc -c)
  # Workers limit (gzip): 3 MB free plan, 10 MB paid. Email Service needs the paid plan anyway.
  [ "$size" -lt 3000000 ] && ok "bundles: $((size / 1024)) KiB gzip (limit 10 MiB on Workers Paid)" || bad "bundle is $((size / 1024)) KiB gzip"
else
  bad "wrangler could not bundle the Worker: /tmp/lexi-deploy-dry.log"
fi
rm -rf "$out"

# ---------------------------------------------------------------- 4. account (signed in)
if [ "$MODE" != offline ]; then
  step "4. Cloudflare account"
  if ! $WR whoami 2>/dev/null | grep -qi "associated with"; then
    bad "not signed in: run 'npx wrangler login' (or set CLOUDFLARE_API_TOKEN)"
  else
    ok "signed in"
    secrets=$($WR secret list --format json 2>/dev/null || echo "[]")
    has() { printf %s "$secrets" | grep -q "\"name\": *\"$1\""; }
    has GEMINI_KEY  && ok "secret GEMINI_KEY (must be a PAID-tier key)" || bad "secret GEMINI_KEY: npx wrangler secret put GEMINI_KEY"
    has SETUP_TOKEN && ok "secret SETUP_TOKEN" || bad "secret SETUP_TOKEN: npx wrangler secret put SETUP_TOKEN (a long random string)"
    { has SIGNER_CERT && has SIGNER_KEY; } && ok "signer certificate (subscription licences)" \
      || warn "SIGNER_CERT / SIGNER_KEY not set: the portal cannot issue subscription licences yet (scripts/issue-licence.py --signer)"
    has ABA_API_KEY && ok "secret ABA_API_KEY" || warn "ABA_API_KEY not set (ABA is on hold)"
    tables=$($WR d1 execute lexi-ai --remote --json --command "SELECT name FROM sqlite_master WHERE type='table'" 2>/dev/null || true)
    if [ -z "$tables" ]; then
      bad "cannot read D1 'lexi-ai': create it (npx wrangler d1 create lexi-ai)"
    else
      missing=""
      for t in $(sed -n 's/^CREATE TABLE IF NOT EXISTS \([a-z_]*\).*/\1/p' schema.sql); do
        printf %s "$tables" | grep -q "\"$t\"" || missing="$missing $t"
      done
      # schema.sql is all IF NOT EXISTS, so applying it again is safe and adds only what is missing
      [ -z "$missing" ] && ok "D1 has every table in schema.sql" \
        || bad "D1 is missing:$missing — run: npx wrangler d1 execute lexi-ai --remote --file schema.sql"
    fi
  fi
fi

if [ "$fail" != 0 ]; then
  printf '\n\033[31mNot ready.\033[0m Fix the FIX lines above and run this again.\n'; exit 1
fi
if [ "$MODE" != go ]; then
  printf '\n\033[32mReady\033[0m for the next step (%s).\n' "$([ "$MODE" = offline ] && echo "--remote, after npx wrangler login" || echo "--go deploys")"
  exit 0
fi

# ---------------------------------------------------------------- 5. deploy + smoke test
step "5. deploy"
$WR deploy
step "6. smoke test"
sleep 5
code() { curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$1"; }
c=$(code https://ai.lexicoretech.com/v1/credits)
[ "$c" = 401 ] && ok "ai.lexicoretech.com answers and asks for a licence (401)" || bad "ai.lexicoretech.com/v1/credits gave $c, expected 401"
c=$(code https://account.lexicoretech.com/login)
[ "$c" = 200 ] && ok "account.lexicoretech.com/login (200)" || bad "account.lexicoretech.com/login gave $c, expected 200"
c=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -X POST -H 'content-type: application/json' -d '{}' https://ai.lexicoretech.com/v1/crash-reports/lexi-digital-scan)
[ "$c" = 400 ] && ok "crash endpoint rejects an empty report (400)" || bad "crash endpoint gave $c, expected 400"
if [ "$fail" != 0 ]; then
  printf '\n\033[31mDeployed, but the smoke test failed.\033[0m New domains can take a few minutes; run: npx wrangler tail\n'; exit 1
fi
cat <<'EOF'

Live. Next, once:
  1. open https://account.lexicoretech.com/setup?token=<SETUP_TOKEN> and create the first admin
  2. in the app (Settings → AI), point a test PC at https://ai.lexicoretech.com/v1 and run one OCR correction
  3. watch it in the portal: Admin → Customers → usage, and Admin → Crashes
EOF

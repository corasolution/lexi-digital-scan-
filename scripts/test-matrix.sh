#!/usr/bin/env bash
# Run the engine suite on BOTH catalogue databases. PostgreSQL: a throwaway test server.
#   PG_URL=postgresql://user@host:5432/lexi_test scripts/test-matrix.sh      (never a production hub)
set -euo pipefail
cd "$(dirname "$0")/../engine"
: "${LEXI_FIXTURES:=/tmp/lexi-fixtures}"
[ -d "$LEXI_FIXTURES" ] || python tests/make_fixtures.py "$LEXI_FIXTURES"
export LEXI_FIXTURES
echo "== SQLite"
env -u LEXI_DB_URL -u LEXI_DB_NEW LEXI_PG_TEST_URL="${PG_URL:-}" python -m pytest tests -q -p no:cacheprovider
if [ -n "${PG_URL:-}" ]; then
  echo "== PostgreSQL ($PG_URL)"
  LEXI_DB_URL="$PG_URL" LEXI_DB_NEW=postgresql python -m pytest tests -q -p no:cacheprovider
else
  echo "(PG_URL not set: PostgreSQL leg skipped)"
fi

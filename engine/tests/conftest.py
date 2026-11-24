"""PostgreSQL runs: drop the per-archive schemas THIS test session created (never anything older).
Use a dedicated test database — never point the suite at a production Lexi Hub."""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from licence_helpers import make as _make_licence   # noqa: E402
from licence_test_key import TEST_PUBLIC             # noqa: E402

# The suite runs as Pro by default (every feature reachable); licence tests switch per process.
# A source engine reads the test public key from the environment; a frozen TEST sidecar has it built in
# (LEXI_LICENCE_PUBKEY at build time, scripts/build-engine.sh).
os.environ.setdefault("LEXI_LICENCE_PUBKEY", TEST_PUBLIC)
os.environ.setdefault("LEXI_UPDATES_URL", "http://127.0.0.1:9")   # hubs in tests never reach the real R2
if "LEXI_LICENCE_FILE" not in os.environ:
    _lic = Path(tempfile.mkdtemp(prefix="lexi-lic-")) / "licence.lexilic"
    _lic.write_text(json.dumps(_make_licence(pcs=50)))
    os.environ["LEXI_LICENCE_FILE"] = str(_lic)


def _schemas(url):
    import psycopg

    with psycopg.connect(url, autocommit=True) as c:
        return {s for (s,) in c.execute(
            "SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'lx\\_%'").fetchall()}


@pytest.fixture(scope="session", autouse=True)
def _drop_test_schemas():
    url = os.environ.get("LEXI_PG_TEST_URL") or os.environ.get("LEXI_DB_URL")
    try:
        before = _schemas(url) if url else None
    except Exception:
        before = None
    yield
    if before is None or os.environ.get("LEXI_KEEP_SCHEMAS"):
        return
    import psycopg

    with psycopg.connect(url, autocommit=True) as c:
        for s in sorted(_schemas(url) - before):
            c.execute(f"DROP SCHEMA {s} CASCADE")

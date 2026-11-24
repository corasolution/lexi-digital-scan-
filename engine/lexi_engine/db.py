"""Catalogue database: SQLite (one station, the default) or PostgreSQL (Lexi Hub, multi-station).

Every SQL statement in the engine is written once, in SQLite dialect, and goes through
``Catalog.conn()``. For SQLite that is the plain ``sqlite3`` connection, unchanged since v1.0.
For PostgreSQL ``conn()`` hands out a :class:`PgConn` that translates each statement once
(cached) and returns rows that behave like ``sqlite3.Row`` (``r["col"]``, ``r[0]``, ``dict(r)``,
iteration over values).

Translation (``translate``):
  ``?``                       → ``%s`` (literal ``%`` doubled)
  ``INSERT OR IGNORE INTO``   → ``INSERT INTO … ON CONFLICT DO NOTHING``
  ``json_extract(x,'$.k')``   → ``(x::jsonb->>'k')``
  ``x COLLATE NOCASE``        → ``lower(x)``
  ``LIKE``                    → ``ILIKE`` (SQLite's LIKE ignores ASCII case)
  ``rowid``                   → ``seq`` (premis_events has an explicit insertion counter on PostgreSQL)
  ``x IS ?`` / ``IS NOT ?``    → ``IS [NOT] DISTINCT FROM`` (null-safe comparison)
Schema (``pg_schema``): AUTOINCREMENT → BIGSERIAL, the FTS5 table → a plain table searched with
ILIKE (substring search also works for Khmer, which has no spaces between words), the
append-only triggers → a PL/pgSQL function.

Which database an archive uses is recorded in ``archive.json`` → ``catalog``:
``{"engine": "postgresql", "schema": "lx_…", "root": "<archive folder>"}``. The connection URL is
NOT stored there (archive.json is replicated): it comes from ``LEXI_DB_URL`` or the per-computer
secrets file (``database_url``). A copied archive.json whose ``root`` is another folder (a DIP or
restore drill working copy) never attaches to the original's schema.

New archives use PostgreSQL only when ``LEXI_DB_URL`` is set AND ``LEXI_DB_NEW=postgresql``
(the CI matrix and the hub set both); otherwise SQLite as before.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import sqlite3
import threading
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

SQLITE, POSTGRES = "sqlite", "postgresql"


# ------------------------------------------------------------------ SQL translation

_QUOTED = re.compile(r"('(?:[^']|'')*')")


@lru_cache(maxsize=2048)
def translate(sql: str) -> str:
    s = sql
    if re.match(r"\s*INSERT\s+OR\s+IGNORE\s+INTO", s, re.I):
        s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, count=1, flags=re.I).rstrip().rstrip(";")
        s += " ON CONFLICT DO NOTHING"
    s = re.sub(r"json_extract\(\s*([\w.]+)\s*,\s*'\$\.(\w+)'\s*\)", r"(\1::jsonb->>'\2')", s)
    s = re.sub(r"([\w.]+)\s+COLLATE\s+NOCASE", r"lower(\1)", s, flags=re.I)
    s = re.sub(r"\bNOT\s+LIKE\b", "NOT ILIKE", s, flags=re.I)
    s = re.sub(r"(?<!I)\bLIKE\b", "ILIKE", s, flags=re.I)
    s = re.sub(r"\browid\b", "seq", s)
    s = re.sub(r"\bIS\s+NOT\s+\?", "IS DISTINCT FROM ?", s, flags=re.I)      # SQLite null-safe compare
    s = re.sub(r"\bIS\s+\?", "IS NOT DISTINCT FROM ?", s, flags=re.I)
    # placeholders: outside quotes only; every literal % doubled (psycopg's paramstyle)
    parts = _QUOTED.split(s)
    for i, p in enumerate(parts):
        p = p.replace("%", "%%")
        parts[i] = p if i % 2 else p.replace("?", "%s")
    return "".join(parts)


def pg_schema(sqlite_schema: str) -> list[str]:
    """SQLite DDL → PostgreSQL statements (idempotent)."""
    s = re.sub(r"PRAGMA[^;]*;", "", sqlite_schema)
    s = re.sub(r"--[^\n]*", "", s)
    s = s.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    s = re.sub(r"CREATE TRIGGER[^;]*;\s*END;", "", s, flags=re.S)
    s = re.sub(r"CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5\([^)]*\);",
               "CREATE TABLE IF NOT EXISTS search (item_id TEXT NOT NULL, title TEXT, body TEXT);"
               "CREATE INDEX IF NOT EXISTS search_item ON search(item_id);", s)
    # premis_events keeps insertion order explicitly (SQLite's rowid)
    s = s.replace("CREATE TABLE IF NOT EXISTS premis_events (\n  id TEXT PRIMARY KEY,",
                  "CREATE TABLE IF NOT EXISTS premis_events (\n  seq BIGSERIAL,\n  id TEXT PRIMARY KEY,")
    stmts = [x.strip() for x in s.split(";") if x.strip()]
    stmts += [
        """CREATE OR REPLACE FUNCTION premis_append_only() RETURNS trigger LANGUAGE plpgsql AS
           $$ BEGIN RAISE EXCEPTION 'PREMIS events are append-only'; END $$""",
        "DROP TRIGGER IF EXISTS premis_no_change ON premis_events",
        """CREATE TRIGGER premis_no_change BEFORE UPDATE OR DELETE ON premis_events
           FOR EACH ROW EXECUTE FUNCTION premis_append_only()""",
    ]
    return stmts


# ------------------------------------------------------------------ rows / cursor / connection

class Row:
    """Behaves like sqlite3.Row: r["name"], r[0], keys(), dict(r), iteration over values."""
    __slots__ = ("_keys", "_vals", "_idx")

    def __init__(self, keys, vals):
        self._keys, self._vals = keys, vals
        self._idx = {k: i for i, k in enumerate(keys)}

    def __getitem__(self, k):
        return self._vals[k] if isinstance(k, (int, slice)) else self._vals[self._idx[k]]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def __repr__(self):
        return f"Row({dict(zip(self._keys, self._vals))})"


def _fix(v):
    # PostgreSQL returns booleans for comparisons in SELECT lists; SQLite returns 0/1
    return int(v) if isinstance(v, bool) else v


class PgCursor:
    def __init__(self, cur):
        self._cur = cur
        self._keys = [d.name for d in cur.description] if cur.description else None

    def _row(self, t):
        return Row(self._keys, tuple(_fix(v) for v in t))

    def fetchone(self):
        t = self._cur.fetchone() if self._keys else None
        return self._row(t) if t is not None else None

    def fetchall(self):
        return [self._row(t) for t in self._cur.fetchall()] if self._keys else []

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def lastrowid(self):
        raise NotImplementedError("use INSERT … RETURNING id (works on SQLite and PostgreSQL)")


def _adapt(params):
    out = []
    for p in params or ():
        out.append(int(p) if isinstance(p, bool) else p)
    return out


class PgConn:
    dialect = POSTGRES

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        cur = self.raw.cursor()
        if params or "?" in sql:
            cur.execute(translate(sql), _adapt(params))
        else:
            # no parameters: psycopg does not interpret % — translate everything but %
            cur.execute(translate(sql).replace("%%", "%"))
        return PgCursor(cur)

    def executemany(self, sql, seq):
        cur = self.raw.cursor()
        cur.executemany(translate(sql), [_adapt(p) for p in seq])
        return PgCursor(cur)

    def executescript(self, script):
        for st in [x for x in script.split(";") if x.strip() and not x.strip().upper().startswith("PRAGMA")]:
            self.execute(st)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()


# ------------------------------------------------------------------ databases

class SqliteDB:
    dialect = SQLITE

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def describe(self) -> dict:
        return {"engine": SQLITE, "path": str(self.path)}


class PostgresDB:
    """One schema per archive. A small pool: connections are reused across calls and threads."""
    dialect = POSTGRES

    def __init__(self, url: str, schema: str, pool_size: int = 8):
        try:
            import psycopg  # noqa: F401
        except ImportError:
            raise RuntimeError("PostgreSQL support is not installed in this edition — run this on the Lexi Hub "
                               "(pip install \"lexi-engine[hub]\")") from None

        if not re.fullmatch(r"lx_[a-z0-9_]{4,40}", schema):
            raise ValueError(f"bad catalogue schema name {schema!r}")
        self.url, self.schema = url, schema
        self._pool: queue.LifoQueue = queue.LifoQueue(maxsize=pool_size)
        self._lock = threading.Lock()
        with self.connect() as c:
            c.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")

    def _new(self):
        import psycopg

        raw = psycopg.connect(self.url, autocommit=False, connect_timeout=10)
        raw.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
        raw.execute(f"SET search_path TO {self.schema}")
        raw.commit()
        return raw

    @contextmanager
    def connect(self):
        try:
            raw = self._pool.get_nowait()
            if raw.closed:
                raw = self._new()
        except queue.Empty:
            raw = self._new()
        c = PgConn(raw)
        try:
            yield c
            raw.commit()
        except BaseException:
            try:
                raw.rollback()
            except Exception:
                raw.close()
            raise
        finally:
            if not raw.closed:
                try:
                    self._pool.put_nowait(raw)
                except queue.Full:
                    raw.close()

    def init_schema(self, sqlite_schema: str) -> None:
        with self.connect() as c:
            c.raw.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.schema,))
            for st in pg_schema(sqlite_schema):
                c.raw.execute(st)

    def drop(self) -> None:
        with self.connect() as c:
            c.raw.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")

    def close(self) -> None:
        while True:
            try:
                self._pool.get_nowait().close()
            except queue.Empty:
                break

    def describe(self) -> dict:
        import psycopg

        info = psycopg.conninfo.conninfo_to_dict(self.url)
        return {"engine": POSTGRES, "schema": self.schema,
                "host": info.get("host"), "port": info.get("port"), "dbname": info.get("dbname")}


def _url() -> str | None:
    if os.environ.get("LEXI_DB_URL"):
        return os.environ["LEXI_DB_URL"]
    try:
        from .storage_backends import secrets_path

        p = secrets_path()
        return json.loads(p.read_text()).get("database_url") if p.exists() else None
    except Exception:
        return None


def schema_for(root: Path) -> str:
    return "lx_" + hashlib.sha1(str(Path(root).resolve()).encode()).hexdigest()[:16]


def open_for(root: Path):
    """Pick the catalogue database of the archive at `root` (see module docstring)."""
    root = Path(root).resolve()
    settings = root / "archive.json"
    cfg = {}
    if settings.exists():
        try:
            cfg = (json.loads(settings.read_text(encoding="utf-8")) or {}).get("catalog") or {}
        except ValueError:
            cfg = {}
    if cfg.get("engine") == POSTGRES and cfg.get("root") == str(root):
        url = _url()
        if not url:
            raise RuntimeError("this archive's catalogue is on a PostgreSQL server: set the server address "
                               "(LEXI_DB_URL or database_url in this computer's settings)")
        return PostgresDB(url, cfg["schema"])
    if (root / "catalog.db").exists() or not (os.environ.get("LEXI_DB_NEW") == POSTGRES and _url()):
        return SqliteDB(root / "catalog.db")
    db = PostgresDB(_url(), schema_for(root))
    s = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    s["catalog"] = {"engine": POSTGRES, "schema": db.schema, "root": str(root)}
    settings.write_text(json.dumps(s, indent=2), encoding="utf-8")
    return db


# ------------------------------------------------------------------ SQLite → PostgreSQL (hub phase 4)

# FK-safe order; units are inserted parents first
TABLES = ("meta", "items", "versions", "files", "jobs", "operators", "premis_events", "capture_sessions",
          "qc", "units", "unit_items", "authorities", "storage_copies", "search")


def _units_in_order(rows: list) -> list:
    by_parent: dict = {}
    for r in rows:
        by_parent.setdefault(r["parent_id"], []).append(r)
    out, todo = [], [None]
    while todo:
        p = todo.pop(0)
        for r in by_parent.get(p, []):
            out.append(r)
            todo.append(r["id"])
    if len(out) != len(rows):
        raise ValueError("arrangement tree has a cycle or a missing parent — fix it before moving the catalogue")
    return out


def _fingerprint(c, table: str, cols: list[str], order: str) -> str:
    h = hashlib.sha256()
    for r in c.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY {order}"):
        h.update(json.dumps([None if v is None else str(v) for v in r], ensure_ascii=False).encode())
    return h.hexdigest()


def migrate_sqlite_to_postgres(root: Path, url: str, schema_sql: str, progress=None) -> dict:
    """Copy an archive's SQLite catalogue into a new PostgreSQL schema, verify every table
    (row count + content fingerprint), then switch archive.json to it. catalog.db is kept,
    renamed catalog.db.moved-to-postgresql (read-only), so nothing is lost if this is undone."""
    root = Path(root).resolve()
    src = root / "catalog.db"
    if not src.exists():
        raise ValueError("this archive has no SQLite catalogue to move")
    pg = PostgresDB(url, schema_for(root))
    with pg.connect() as c:
        c.raw.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (pg.schema,))
        exists = c.raw.execute("SELECT 1 FROM information_schema.tables WHERE table_schema=%s AND table_name='items'",
                               (pg.schema,)).fetchone()
        if exists and c.raw.execute(f"SELECT count(*) FROM {pg.schema}.items").fetchone()[0]:
            raise ValueError(f"the server already has a catalogue for this archive ({pg.schema}); not overwriting it")
    pg.init_schema(schema_sql)
    lite = SqliteDB(src)
    report = {}
    with lite.connect() as s, pg.connect() as d:
        # the target is empty: drop the append-only guard only for the copy, inside this transaction
        d.raw.execute("ALTER TABLE premis_events DISABLE TRIGGER premis_no_change")
        d.raw.execute("DELETE FROM meta")
        for i, t in enumerate(TABLES):
            if progress:
                progress(i, len(TABLES), t)
            order = "rowid" if t != "search" else "item_id"
            rows = s.execute(f"SELECT * FROM {t} ORDER BY {order}").fetchall()
            if t == "units":
                rows = _units_in_order(rows)
            if rows:
                cols = rows[0].keys()
                d.executemany(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                              [tuple(r) for r in rows])
            report[t] = len(rows)
        d.raw.execute("SELECT setval(pg_get_serial_sequence('jobs','id'), COALESCE((SELECT max(id) FROM jobs), 0) + 1, false)")
        d.raw.execute("ALTER TABLE premis_events ENABLE TRIGGER premis_no_change")
    # verify: counts and content, table by table
    with lite.connect() as s, pg.connect() as d:
        for t in TABLES:
            cols = [r[1] for r in s.execute(f"PRAGMA table_info({t})")]
            key = {"meta": "key", "search": "item_id, title", "unit_items": "item_id",
                   "storage_copies": "item_id, target_id", "qc": "item_id"}.get(t, "id")
            if d.execute(f"SELECT count(*) FROM {t}").fetchone()[0] != report[t] or \
                    _fingerprint(s, t, cols, key) != _fingerprint(d, t, cols, key):
                raise RuntimeError(f"verification failed for table {t}: the server copy differs — catalogue NOT switched")
    settings = root / "archive.json"
    cfg = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    cfg["catalog"] = {"engine": POSTGRES, "schema": pg.schema, "root": str(root)}
    tmp = settings.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(settings)
    moved = root / "catalog.db.moved-to-postgresql"
    for ext in ("", "-wal", "-shm"):
        p = Path(str(src) + ext)
        if p.exists():
            p.replace(Path(str(moved) + ext))
    os.chmod(moved, 0o444)
    pg.close()
    return {"schema": pg.schema, "rows": report, "kept": moved.name}

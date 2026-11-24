"""Archive catalog: SQLite index + on-disk version store.

Layout under the archive root:

    catalog.db
    items/<item_id>/v1/pages/0001.jpg          original capture (read-only)
    items/<item_id>/v1/source/original.pdf     imported PDF kept byte-for-byte
    items/<item_id>/v2/pages/0001.jpg          enhanced copy (new version)
    items/<item_id>/v<N>/derivatives/item.pdf  searchable PDF, full text, hOCR
    inbox/<session>/                           phone uploads waiting to be assigned
    exports/                                   BagIt packages for the eLibrary

Rules
- v1 is the original and is never rewritten: files are chmod 0444 and every
  file carries a SHA-256 in the `files` table.
- Every enhancement creates v(N+1) with parent_version and the exact params,
  so any version can be reproduced from its parent.
- OCR / PDF are derivatives attached to an existing version (they don't
  change the images, so they don't need a new version).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,
  accession TEXT UNIQUE NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('photo','book','map','document','pdf','object')),
  title TEXT,
  collection TEXT,
  status TEXT NOT NULL DEFAULT 'draft',   -- draft | qc | approved | published (QC workflow)
  metadata TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
  id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  number INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('original','enhanced','edited','reconstructed','ai-restored')),
  label TEXT,
  parent_version_id TEXT REFERENCES versions(id),
  params TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  UNIQUE (item_id, number)
);
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK (role IN ('page','source','pdf','text','hocr','thumb','model','model-part','preview')),
  seq INTEGER,
  path TEXT NOT NULL,
  mime TEXT,
  bytes INTEGER,
  width INTEGER,
  height INTEGER,
  sha256 TEXT NOT NULL,
  ocr_text TEXT,
  ocr_conf REAL,
  extra TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS files_version ON files(version_id, role, seq);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch TEXT,
  item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  params TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'queued',
  done INTEGER NOT NULL DEFAULT 0,
  total INTEGER NOT NULL DEFAULT 0,
  message TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id);
CREATE TABLE IF NOT EXISTS operators (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('operator','cataloguer','approver','admin')),
  pin_hash TEXT NOT NULL,
  salt TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS premis_events (
  id TEXT PRIMARY KEY,
  item_id TEXT,              -- no FK: the audit trail outlives deleted items
  version_id TEXT,
  file_id TEXT,
  type TEXT NOT NULL,
  datetime TEXT NOT NULL,
  detail TEXT,
  outcome TEXT NOT NULL,
  outcome_detail TEXT,
  actor_id TEXT,
  actor_name TEXT,
  actor_role TEXT,
  software TEXT
);
CREATE INDEX IF NOT EXISTS premis_item ON premis_events(item_id, datetime);
CREATE INDEX IF NOT EXISTS premis_time ON premis_events(datetime);
CREATE TRIGGER IF NOT EXISTS premis_no_update BEFORE UPDATE ON premis_events
  BEGIN SELECT RAISE(ABORT, 'PREMIS events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS premis_no_delete BEFORE DELETE ON premis_events
  BEGIN SELECT RAISE(ABORT, 'PREMIS events are append-only'); END;
CREATE TABLE IF NOT EXISTS capture_sessions (
  id TEXT PRIMARY KEY,
  started_at TEXT NOT NULL,
  ended_at TEXT,
  operator_id TEXT,
  device TEXT,
  lighting TEXT,
  ppi REAL,
  ppi_method TEXT,
  target TEXT NOT NULL DEFAULT '{}',
  notes TEXT
);
CREATE TABLE IF NOT EXISTS qc (
  item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
  expected_pages INTEGER,
  checks TEXT NOT NULL DEFAULT '{}',
  submitted_by TEXT,
  submitted_at TEXT,
  reviewed_by TEXT,
  reviewed_at TEXT,
  decision TEXT,
  reason TEXT
);
CREATE TABLE IF NOT EXISTS units (           -- archival arrangement (ISAD(G))
  id TEXT PRIMARY KEY,
  parent_id TEXT REFERENCES units(id),
  level TEXT NOT NULL CHECK (level IN ('fonds','subfonds','series','subseries','file')),
  code TEXT NOT NULL,                         -- local segment, e.g. F01 / S02 / 003
  title TEXT NOT NULL,
  position INTEGER NOT NULL DEFAULT 0,
  fields TEXT NOT NULL DEFAULT '{}',          -- ISAD(G) elements (see arrangement.ISAD)
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS units_parent ON units(parent_id, position);
CREATE TABLE IF NOT EXISTS unit_items (       -- an item belongs to at most one unit (kept apart from items
  item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,  -- so old-archive rebuilds stay simple)
  unit_id TEXT NOT NULL REFERENCES units(id),
  position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS authorities (      -- v7: names / subjects / places / genres (authority control)
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('person','corporate','family','topic','place','genre')),
  label TEXT NOT NULL,                          -- authorised form (Latin / ALA-LC)
  label_vernacular TEXT,                        -- Khmer form → MARC 880
  label_romanized TEXT,
  variants TEXT NOT NULL DEFAULT '[]',          -- JSON list of other forms people type
  uri TEXT,                                     -- id.loc.gov / other scheme; NULL = local
  source TEXT NOT NULL DEFAULT 'local',
  dates TEXT, note TEXT, created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS authorities_label ON authorities(label);
CREATE TABLE IF NOT EXISTS storage_copies (   -- OAIS: one row per AIP copy on a storage target
  item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  target_id TEXT NOT NULL,
  aip_version INTEGER NOT NULL,
  aip_path TEXT NOT NULL,
  state_hash TEXT NOT NULL,                   -- catalogue state the AIP was built from (new AIP version when it changes)
  manifest_sha256 TEXT NOT NULL,              -- SHA-256 of the AIP's manifest-sha256.txt
  bytes INTEGER NOT NULL,
  copied_at TEXT NOT NULL,
  verified_at TEXT,
  status TEXT NOT NULL DEFAULT 'ok',          -- ok | damaged | missing
  PRIMARY KEY (item_id, target_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(item_id UNINDEXED, title, body, tokenize='unicode61');
"""

ITEM_TYPES = ("photo", "book", "map", "document", "pdf", "object")
SCHEMA_VERSION = 7

# Dublin Core (15 elements) + local fields the eLibrary import needs.
DC_FIELDS = ("title", "alternative", "creator", "contributor", "subject", "description",
             "publisher", "date", "type", "format", "identifier", "source", "language",
             "relation", "coverage", "rights")
LOCAL_FIELDS = ("collection", "physical_location", "extent", "condition", "notes",
                "scale", "call_number",
                # 3D objects
                "dimensions", "material", "technique", "object_number",
                # library cataloguing (v1.4): ALA-LC romanisation, rights statement URI, genre/form, ARK
                "title_romanized", "creator_romanized", "rights_uri", "genre", "ark",
                # access control (v1.4): open | restricted | closed, embargo end, reason
                "access_level", "access_until", "access_reason")
REQUIRED_FOR_EXPORT = ("title", "type", "language", "rights")
LIST_FIELDS = ("creator", "contributor", "subject", "language", "creator_romanized", "genre")

MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".tif": "image/tiff",
        ".tiff": "image/tiff", ".webp": "image/webp", ".heic": "image/heic", ".pdf": "application/pdf",
        ".txt": "text/plain", ".hocr": "text/html", ".bmp": "image/bmp", ".dng": "image/x-adobe-dng",
            ".cr2": "image/x-canon-cr2", ".cr3": "image/x-canon-cr3", ".nef": "image/x-nikon-nef",
            ".arw": "image/x-sony-arw", ".raf": "image/x-fuji-raf", ".orf": "image/x-olympus-orf",
            ".rw2": "image/x-panasonic-rw2", ".pef": "image/x-pentax-pef",
        ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".obj": "model/obj", ".mtl": "model/mtl",
        ".ply": "application/ply", ".stl": "model/stl", ".usdz": "model/vnd.usdz+zip", ".bin": "application/octet-stream",
        ".zip": "application/zip", ".heic": "image/heic", ".heif": "image/heif"}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_readonly(path: Path) -> None:
    os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)


def normalize_metadata(md: dict) -> dict:
    out = {}
    for k, v in (md or {}).items():
        if k not in DC_FIELDS and k not in LOCAL_FIELDS:
            continue
        if k in LIST_FIELDS:
            if isinstance(v, str):
                v = [s.strip() for s in v.replace(";", "\n").splitlines() if s.strip()]
            v = [str(s).strip() for s in (v or []) if str(s).strip()]
        elif v is not None:
            v = str(v).strip()
        if v not in (None, "", []):
            out[k] = v
    return out


def missing_required(md: dict) -> list[str]:
    return [f for f in REQUIRED_FOR_EXPORT if not md.get(f)]


class Catalog:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        for sub in ("items", "inbox", "exports", "sessions"):
            (self.root / sub).mkdir(exist_ok=True)
        self.db_path = self.root / "catalog.db"
        from . import db as _db

        self.db = _db.open_for(self.root)
        self.dialect = self.db.dialect
        if self.dialect == _db.POSTGRES:
            self.db.init_schema(SCHEMA)
        with self.conn() as c:
            if self.dialect == _db.SQLITE:
                c.executescript(SCHEMA)
            c.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            if self.dialect == _db.SQLITE:
                self._migrate(c)
            c.execute("INSERT OR IGNORE INTO meta VALUES ('archive_id', ?)", (uuid.uuid4().hex,))

    # ------------------------------------------------------------ plumbing
    @contextmanager
    def conn(self):
        """One transaction. SQLite: the plain sqlite3 connection; PostgreSQL: db.PgConn (same SQL)."""
        with self.db.connect() as c:
            yield c

    def abs(self, rel: str) -> Path:
        return self.root / rel

    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(self.root))

    def _migrate(self, c) -> None:
        """v1 -> v2: 3D objects. SQLite can't ALTER a CHECK constraint, so the three tables
        are rebuilt from the new SCHEMA and the rows copied across, in one transaction."""
        v = int(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
        if v >= SCHEMA_VERSION:
            return
        # v1→v2 (3D roles/types) and v3→v4 (ai-restored kind) change CHECK constraints → rebuild.
        # (v2→v3 jobs, v4→v5 operators/PREMIS/sessions/QC, v5→v6 units/unit_items/storage_copies, v6→v7 authorities only ADD tables.)
        if v >= 4:
            c.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
            return
        c.commit()
        steps = ["PRAGMA foreign_keys=OFF;", "PRAGMA legacy_alter_table=ON;", "BEGIN;"]
        steps += [f"ALTER TABLE {t} RENAME TO _old_{t};" for t in ("items", "versions", "files")]
        steps += ["DROP INDEX IF EXISTS files_version;", SCHEMA.replace("PRAGMA journal_mode=WAL;", "")]
        for t in ("items", "versions", "files"):
            steps += [f"INSERT INTO {t} SELECT * FROM _old_{t};", f"DROP TABLE _old_{t};"]
        steps += [f"UPDATE meta SET value='{SCHEMA_VERSION}' WHERE key='schema_version';", "COMMIT;",
                  "PRAGMA legacy_alter_table=OFF;", "PRAGMA foreign_keys=ON;"]
        c.executescript("\n".join(steps))  # one script: all-or-nothing

    # ------------------------------------------------------------ items
    def _next_accession(self, c) -> str:
        year = dt.date.today().year
        prefix = f"LDS-{year}-"
        row = c.execute("SELECT accession FROM items WHERE accession LIKE ? ORDER BY accession DESC LIMIT 1",
                        (prefix + "%",)).fetchone()
        n = int(row["accession"].rsplit("-", 1)[1]) + 1 if row else 1
        return f"{prefix}{n:06d}"

    def create_item(self, type: str, title: str | None = None, metadata: dict | None = None,
                    collection: str | None = None) -> dict:
        if type not in ITEM_TYPES:
            raise ValueError(f"type must be one of {ITEM_TYPES}")
        md = normalize_metadata(metadata or {})
        if title:
            md["title"] = title.strip()
        md.setdefault("type", {"photo": "Photograph", "book": "Book", "map": "Map",
                               "document": "Document", "pdf": "Document", "object": "PhysicalObject"}[type])
        item_id = uuid.uuid4().hex
        ts = now()
        with self.conn() as c:
            acc = self._next_accession(c)
            md.setdefault("identifier", acc)
            c.execute("INSERT INTO items (id, accession, type, title, collection, metadata, created_at, updated_at)"
                      " VALUES (?,?,?,?,?,?,?,?)",
                      (item_id, acc, type, md.get("title"), collection, json.dumps(md, ensure_ascii=False), ts, ts))
            vid = uuid.uuid4().hex
            c.execute("INSERT INTO versions (id, item_id, number, kind, label, created_at) VALUES (?,?,?,?,?,?)",
                      (vid, item_id, 1, "original", "Original capture", ts))
            self._reindex(c, item_id)
        (self.root / "items" / item_id / "v1" / "pages").mkdir(parents=True, exist_ok=True)
        return self.get_item(item_id)

    def list_items(self, q: str | None = None, type: str | None = None, limit: int = 200,
                   offset: int = 0) -> list[dict]:
        sql = ("SELECT i.*, (SELECT MAX(number) FROM versions v WHERE v.item_id=i.id) AS latest_version,"
               " (SELECT COUNT(*) FROM files f JOIN versions v ON v.id=f.version_id"
               "   WHERE v.item_id=i.id AND v.number=1 AND f.role='page') AS page_count,"
               " (SELECT COUNT(*) FROM files f JOIN versions v ON v.id=f.version_id"
               "   WHERE v.item_id=i.id AND f.role='pdf') AS pdf_count"
               " FROM items i")
        args: list = []
        where = []
        if q and self.dialect == "sqlite":
            where.append("i.id IN (SELECT item_id FROM search WHERE search MATCH ?)")
            args.append(" ".join(f'"{t}"' for t in q.replace('"', " ").split()))
        elif q:  # PostgreSQL: every term as a substring (Khmer has no spaces between words)
            for t in q.replace('"', " ").split():
                where.append("i.id IN (SELECT item_id FROM search WHERE (COALESCE(title,'') || ' ' || COALESCE(body,'')) LIKE ?)")
                args.append("%" + t.replace("\\", "").replace("%", "").replace("_", "") + "%")
        if type:
            where.append("i.type = ?")
            args.append(type)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY i.updated_at DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self.conn() as c:
            rows = c.execute(sql, args).fetchall()
            out = []
            for r in rows:
                d = self._item_row(r)
                d["latest_version"] = r["latest_version"]
                d["page_count"] = r["page_count"]
                d["has_pdf"] = r["pdf_count"] > 0
                thumb = c.execute(
                    "SELECT f.path FROM files f JOIN versions v ON v.id=f.version_id WHERE v.item_id=?"
                    " AND (f.role='page' OR (f.role='preview' AND json_extract(f.extra,'$.view')='iso'))"
                    " ORDER BY v.number DESC, f.role='page', f.seq LIMIT 1", (r["id"],)).fetchone()
                d["cover_path"] = str(self.abs(thumb["path"])) if thumb else None
                crop = self.abs(str(Path(thumb["path"]).parent.parent / "cropped" / (Path(thumb["path"]).stem + ".jpg"))) if thumb else None
                if crop is not None and crop.exists():  # capture-time crop: only the book
                    d["cover_path"] = str(crop)
                elif thumb and Path(thumb["path"]).suffix.lower() in (".heic", ".heif", ".tif", ".tiff"):
                    disp = Path(thumb["path"]).parent.parent / "display" / (Path(thumb["path"]).stem + ".jpg")
                    d["cover_path"] = str(self.abs(str(disp))) if self.abs(str(disp)).exists() else None
                out.append(d)
            return out

    def _item_row(self, r) -> dict:
        md = json.loads(r["metadata"])
        return {"id": r["id"], "accession": r["accession"], "type": r["type"], "title": r["title"],
                "collection": r["collection"], "status": r["status"], "metadata": md,
                "missing": missing_required(md), "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def get_item(self, item_id: str) -> dict:
        with self.conn() as c:
            r = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            if not r:
                raise KeyError(f"item {item_id} not found")
            item = self._item_row(r)
            item["versions"] = []
            for v in c.execute("SELECT * FROM versions WHERE item_id=? ORDER BY number", (item_id,)):
                files = [self._file_row(f) for f in c.execute(
                    "SELECT * FROM files WHERE version_id=? ORDER BY role, seq", (v["id"],))]
                item["versions"].append({
                    "id": v["id"], "number": v["number"], "kind": v["kind"], "label": v["label"],
                    "parent_version_id": v["parent_version_id"], "params": json.loads(v["params"]),
                    "created_at": v["created_at"], "locked": v["kind"] == "original",
                    "pages": [f for f in files if f["role"] == "page"],
                    "derivatives": [f for f in files if f["role"] != "page"],
                })
            return item

    def _file_row(self, f) -> dict:
        extra = json.loads(f["extra"] or "{}")
        # the whole frame as a browser can show it: a JPEG display copy for HEIC/TIFF/RAW originals
        full = str(self.abs(extra["display"])) if extra.get("display") else str(self.abs(f["path"]))
        cropped = self.abs(extra["cropped"]) if extra.get("cropped") else None
        return {"id": f["id"], "role": f["role"], "seq": f["seq"], "path": str(self.abs(f["path"])),
                # what the UI should show: the capture-time crop (only the book) when there is one
                "display_path": str(cropped) if cropped and cropped.exists() else full,
                "full_path": full,  # crop / redact editors draw on the whole frame
                "rel_path": f["path"], "mime": f["mime"], "bytes": f["bytes"], "width": f["width"],
                "height": f["height"], "sha256": f["sha256"], "ocr_text": f["ocr_text"],
                "ocr_conf": f["ocr_conf"], "extra": extra}

    def set_metadata(self, item_id: str, metadata: dict, replace: bool = False) -> dict:
        with self.conn() as c:
            r = c.execute("SELECT metadata FROM items WHERE id=?", (item_id,)).fetchone()
            if not r:
                raise KeyError(item_id)
            md = {} if replace else json.loads(r["metadata"])
            incoming = normalize_metadata(metadata)
            # explicit empties clear a field
            for k, v in (metadata or {}).items():
                if (k in DC_FIELDS or k in LOCAL_FIELDS) and v in ("", None, []):
                    md.pop(k, None)
            md.update(incoming)
            c.execute("UPDATE items SET metadata=?, title=?, collection=?, updated_at=? WHERE id=?",
                      (json.dumps(md, ensure_ascii=False), md.get("title"), md.get("collection"), now(), item_id))
            self._reindex(c, item_id)
        return self.get_item(item_id)

    def delete_item(self, item_id: str) -> dict:
        d = self.root / "items" / item_id
        if d.exists():
            for p in d.rglob("*"):
                if p.is_file():
                    os.chmod(p, stat.S_IWUSR | stat.S_IRUSR)
            shutil.rmtree(d)
        with self.conn() as c:
            c.execute("DELETE FROM search WHERE item_id=?", (item_id,))
            c.execute("DELETE FROM items WHERE id=?", (item_id,))
        return {"deleted": item_id}

    def _reindex(self, c, item_id: str) -> None:
        r = c.execute("SELECT metadata FROM items WHERE id=?", (item_id,)).fetchone()
        md = json.loads(r["metadata"]) if r else {}
        texts = [row["ocr_text"] or "" for row in c.execute(
            "SELECT f.ocr_text FROM files f JOIN versions v ON v.id=f.version_id WHERE v.item_id=?"
            " AND f.role='page' AND f.ocr_text IS NOT NULL", (item_id,))]
        meta_text = " ".join(" ".join(v) if isinstance(v, list) else str(v) for v in md.values())
        c.execute("DELETE FROM search WHERE item_id=?", (item_id,))
        c.execute("INSERT INTO search (item_id, title, body) VALUES (?,?,?)",
                  (item_id, md.get("title", ""), meta_text + "\n" + "\n".join(texts)))

    def reindex(self, item_id: str) -> None:
        with self.conn() as c:
            self._reindex(c, item_id)

    # ------------------------------------------------------------ versions & files
    def version(self, item_id: str, number: int | None = None) -> dict:
        item = self.get_item(item_id)
        vs = item["versions"]
        if number is None:
            return vs[-1]
        for v in vs:
            if v["number"] == number:
                return v
        raise KeyError(f"version {number} not found for item {item_id}")

    def version_dir(self, item_id: str, number: int) -> Path:
        return self.root / "items" / item_id / f"v{number}"

    def new_version(self, item_id: str, kind: str, label: str, parent_number: int, params: dict) -> dict:
        with self.conn() as c:
            n = c.execute("SELECT MAX(number) AS n FROM versions WHERE item_id=?", (item_id,)).fetchone()["n"] + 1
            parent = c.execute("SELECT id FROM versions WHERE item_id=? AND number=?",
                               (item_id, parent_number)).fetchone()
            vid = uuid.uuid4().hex
            c.execute("INSERT INTO versions (id,item_id,number,kind,label,parent_version_id,params,created_at)"
                      " VALUES (?,?,?,?,?,?,?,?)",
                      (vid, item_id, n, kind, label, parent["id"] if parent else None,
                       json.dumps(params, ensure_ascii=False), now()))
            c.execute("UPDATE items SET updated_at=? WHERE id=?", (now(), item_id))
        (self.version_dir(item_id, n) / "pages").mkdir(parents=True, exist_ok=True)
        return {"id": vid, "number": n}

    def update_version_params(self, version_id: str, patch: dict) -> None:
        with self.conn() as c:
            r = c.execute("SELECT params FROM versions WHERE id=?", (version_id,)).fetchone()
            params = json.loads(r["params"]) if r else {}
            params.update(patch)
            c.execute("UPDATE versions SET params=? WHERE id=?", (json.dumps(params, ensure_ascii=False), version_id))

    def add_file(self, version_id: str, role: str, path: Path, seq: int | None = None,
                 width: int | None = None, height: int | None = None, readonly: bool = False,
                 extra: dict | None = None) -> dict:
        path = Path(path)
        if readonly:
            make_readonly(path)
        fid = uuid.uuid4().hex
        with self.conn() as c:
            c.execute("INSERT INTO files (id,version_id,role,seq,path,mime,bytes,width,height,sha256,extra,created_at)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (fid, version_id, role, seq, self.rel(path), MIME.get(path.suffix.lower()),
                       path.stat().st_size, width, height, sha256_file(path),
                       json.dumps(extra or {}), now()))
        return {"id": fid, "path": str(path)}

    def replace_derivative(self, version_id: str, role: str, path: Path, extra: dict | None = None):
        with self.conn() as c:
            c.execute("DELETE FROM files WHERE version_id=? AND role=?", (version_id, role))
        return self.add_file(version_id, role, path, extra=extra)

    def update_file_extra(self, file_id: str, extra: dict, merge: bool = False) -> None:
        with self.conn() as c:
            if merge:
                cur = c.execute("SELECT extra FROM files WHERE id=?", (file_id,)).fetchone()
                extra = {**json.loads(cur["extra"] or "{}"), **extra}
            c.execute("UPDATE files SET extra=? WHERE id=?", (json.dumps(extra, ensure_ascii=False), file_id))

    def set_page_ocr(self, file_id: str, text: str, conf: float | None) -> None:
        with self.conn() as c:
            c.execute("UPDATE files SET ocr_text=?, ocr_conf=? WHERE id=?", (text, conf, file_id))

    def next_page_seq(self, version_id: str) -> int:
        with self.conn() as c:
            r = c.execute("SELECT MAX(seq) AS s FROM files WHERE version_id=? AND role='page'",
                          (version_id,)).fetchone()
            return (r["s"] or 0) + 1

    def reorder_pages(self, item_id: str, file_ids: list[str]) -> dict:
        v1 = self.version(item_id, 1)
        ids = {p["id"] for p in v1["pages"]}
        if set(file_ids) != ids:
            raise ValueError("file_ids must list every page of v1 exactly once")
        with self.conn() as c:
            for i, fid in enumerate(file_ids, 1):
                c.execute("UPDATE files SET seq=? WHERE id=?", (-i, fid))
            c.execute("UPDATE files SET seq=-seq WHERE version_id=? AND role='page'", (v1["id"],))
        return self.get_item(item_id)

    def discard_page(self, item_id: str, file_id: str, reason: str = "") -> dict:
        """Take a mis-capture (blurry, wrong page) out of the ORIGINAL version — allowed only while
        the item is still a draft (no derived versions, never exported). The file is moved to
        items/<id>/discarded/, never deleted, and logged with its checksum."""
        item = self.get_item(item_id)
        if len(item["versions"]) > 1:
            raise ValueError("pages can only be discarded before processing — originals of processed items are locked")
        v1 = item["versions"][0]
        f = next((x for x in v1["pages"] if x["id"] == file_id), None)
        if not f:
            raise KeyError("page not found in the original version")
        ddir = self.root / "items" / item_id / "discarded"
        ddir.mkdir(exist_ok=True)
        src = Path(f["path"])
        dest = ddir / f"{now().replace(':', '')}-{src.name}"
        os.chmod(src, stat.S_IWUSR | stat.S_IRUSR)
        shutil.move(src, dest)
        make_readonly(dest)
        log = ddir / "discarded.json"
        entries = json.loads(log.read_text()) if log.exists() else []
        entries.append({"file": dest.name, "seq": f["seq"], "sha256": f["sha256"], "reason": reason, "at": now()})
        log.write_text(json.dumps(entries, indent=2))
        with self.conn() as c:
            c.execute("DELETE FROM files WHERE id=?", (file_id,))
            # close the gap so pages stay 1..N
            rows = c.execute("SELECT id FROM files WHERE version_id=? AND role='page' ORDER BY seq", (v1["id"],)).fetchall()
            for i, r in enumerate(rows, 1):
                c.execute("UPDATE files SET seq=? WHERE id=?", (-i, r["id"]))
            c.execute("UPDATE files SET seq=-seq WHERE version_id=? AND role='page'", (v1["id"],))
        self.reindex(item_id)
        return self.get_item(item_id)

    # ------------------------------------------------------------ jobs (batch queue)
    def job_add(self, item_id: str, kind: str, params: dict, batch: str | None) -> int:
        with self.conn() as c:
            r = c.execute("INSERT INTO jobs (batch,item_id,kind,params,created_at) VALUES (?,?,?,?,?) RETURNING id",
                          (batch, item_id, kind, json.dumps(params), now())).fetchone()
            return int(r[0])

    def job_next(self) -> dict | None:
        with self.conn() as c:
            r = c.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if not r:
                return None
            c.execute("UPDATE jobs SET status='running', started_at=?, error=NULL WHERE id=?", (now(), r["id"]))
            return dict(r) | {"params": json.loads(r["params"])}

    def job_update(self, job_id: int, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def jobs(self, status: str | None = None, limit: int = 300) -> list[dict]:
        sql = ("SELECT j.*, i.title, i.accession, i.type FROM jobs j JOIN items i ON i.id=j.item_id"
               + (" WHERE j.status=?" if status else "") + " ORDER BY j.id DESC LIMIT ?")
        with self.conn() as c:
            rows = c.execute(sql, ((status,) if status else ()) + (limit,)).fetchall()
            return [dict(r) | {"params": json.loads(r["params"])} for r in rows]

    def jobs_recover(self) -> int:
        """After a crash/quit: jobs left 'running' go back to the queue."""
        with self.conn() as c:
            return c.execute("UPDATE jobs SET status='queued', started_at=NULL WHERE status='running'").rowcount

    def verify(self, item_id: str) -> dict:
        """Re-hash every file and report mismatches (fixity check)."""
        bad, ok = [], 0
        for v in self.get_item(item_id)["versions"]:
            for f in v["pages"] + v["derivatives"]:
                p = Path(f["path"])
                if not p.exists() or sha256_file(p) != f["sha256"]:
                    bad.append(f["rel_path"])
                else:
                    ok += 1
        return {"item_id": item_id, "ok": ok, "failed": bad}

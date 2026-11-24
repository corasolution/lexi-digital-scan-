"""OAIS archival storage: AIPs on replica targets, verification, repair and disaster recovery.

Storage targets (archive.json `storage_targets`): folders on a second disk, a NAS share, a USB
drive kept off-site, a mounted cloud bucket… Each has `offsite` and `media` labels so the 3-2-1
rule can be checked: ≥ 3 copies (the working archive + 2 replicas), on ≥ 2 kinds of media,
≥ 1 off-site.

AIP layout (an unzipped BagIt 1.0 bag, so single files can be verified and restored):
  <target>/<archive_id>/<accession>/v<NNN>/
     bagit.txt  bag-info.txt  manifest-sha256.txt  tagmanifest-sha256.txt
     data/files/…            every file under items/<id>/ (all versions, derivatives, discarded drafts)
     data/catalog.json       the item's catalogue rows (item, versions, files, unit chain, QC) — enough
                             to rebuild the catalogue without the original database
     data/premis.xml         PREMIS 3 (events up to the AIP's creation)
A new AIP version is written when the item's catalogue state changes; older versions are kept
(OAIS: AIPs are never overwritten). Nothing is ever deleted from a target by this module.

Before copying, every source file is re-hashed against the catalogue: a damaged working file is
never replicated over a good copy (the job fails and says which file to repair first).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import uuid
from pathlib import Path

from . import premis
from . import storage_backends as sb
from .catalog import now, sha256_file

REPLICATION = "replication"
RECOVERY = "recovery"


# ------------------------------------------------------------------ targets

def _settings_path(cat) -> Path:
    return cat.root / "archive.json"


def _load(cat) -> dict:
    p = _settings_path(cat)
    return json.loads(p.read_text()) if p.exists() else {}


def _save(cat, s: dict) -> None:
    _settings_path(cat).write_text(json.dumps(s, indent=2, ensure_ascii=False))


def backend(t: dict):
    return sb.backend_for(t)


def targets(cat, probe: bool = True) -> list[dict]:
    out = []
    for t in _load(cat).get("storage_targets", []):
        t = {"kind": "folder", **t}
        if not probe:
            out.append(t)
            continue
        try:
            be = backend(t)
            t["reachable"] = be.reachable()
            if t["reachable"]:
                t.update(be.usage())
        except PermissionError as e:          # S3 target without credentials on this computer
            t["reachable"], t["problem"] = False, str(e)
        out.append(t)
    return out


def add_target(cat, name: str, path: str | None = None, offsite: bool = False, media: str = "disk",
               kind: str = "folder", s3: dict | None = None) -> dict:
    """kind=folder: `path`. kind=s3: `s3` = {endpoint, bucket, prefix?, region?, addressing?, lock_mode?,
    lock_days?, access_key, secret_key} — the keys are stored per computer, never in archive.json."""
    s = _load(cat)
    ts = s.setdefault("storage_targets", [])
    tid = uuid.uuid4().hex[:8]
    if kind == "s3":
        cfg = dict(s3 or {})
        ak, sk = cfg.pop("access_key", None), cfg.pop("secret_key", None)
        if not (cfg.get("endpoint") and cfg.get("bucket") and ak and sk):
            raise ValueError("an S3 target needs endpoint, bucket, access key and secret key")
        t = {"id": tid, "kind": "s3", "name": name.strip() or cfg["bucket"], "offsite": bool(offsite),
             "media": "cloud" if media in (None, "", "disk") else media, "endpoint": cfg["endpoint"], "bucket": cfg["bucket"],
             "prefix": (cfg.get("prefix") or "").strip("/"), "region": cfg.get("region") or "us-east-1",
             "addressing": cfg.get("addressing") or "path", "lock_mode": (cfg.get("lock_mode") or "GOVERNANCE").upper(),
             "lock_days": int(cfg.get("lock_days") or 0)}
        if any(x.get("kind") == "s3" and x["bucket"] == t["bucket"] and x.get("prefix", "") == t["prefix"]
               and x["endpoint"] == t["endpoint"] for x in ts):
            raise ValueError("this bucket/prefix is already a storage target")
        lock = sb.S3Backend(t, ak, sk).check()
        sb.save_secret(tid, ak, sk)
        t["object_lock"] = lock["object_lock"]
        where = sb.S3Backend(t, ak, sk).describe()
    else:
        p = Path(path or "").expanduser().resolve()
        if p == cat.root or cat.root in p.parents or p in cat.root.parents:
            raise ValueError("a replica must be outside the working archive folder")
        p.mkdir(parents=True, exist_ok=True)
        probe = p / f".lexi-write-test-{uuid.uuid4().hex[:6]}"
        probe.write_text("ok")
        probe.unlink()
        if any(x.get("kind", "folder") == "folder" and Path(x["path"]) == p for x in ts):
            raise ValueError("this folder is already a storage target")
        t = {"id": tid, "kind": "folder", "name": name.strip() or p.name, "path": str(p), "offsite": bool(offsite),
             "media": media or "disk"}
        where = str(p)
    ts.append(t)
    _save(cat, s)
    premis.record(cat, "policy assignment", None, f"storage target added: {t['name']} ({t['media']}"
                  f"{', off-site' if offsite else ''}"
                  f"{', object lock ' + str(t.get('lock_days')) + ' days' if t.get('lock_days') else ''}) at {where}")
    return t


def set_credentials(cat, tid: str, access_key: str, secret_key: str) -> dict:
    """Enter an S3 target's keys on another computer (they are not in archive.json)."""
    t = next((x for x in targets(cat, probe=False) if x["id"] == tid), None)
    if not t or t.get("kind") != "s3":
        raise KeyError(f"no S3 storage target {tid}")
    sb.S3Backend(t, access_key, secret_key).check()
    sb.save_secret(tid, access_key, secret_key)
    return {"id": tid, "ok": True}


def update_target(cat, tid: str, **kw) -> dict:
    s = _load(cat)
    for t in s.get("storage_targets", []):
        if t["id"] == tid:
            t.update({k: v for k, v in kw.items() if v is not None and k in ("name", "offsite", "media")})
            _save(cat, s)
            return t
    raise KeyError(f"no storage target {tid}")


def remove_target(cat, tid: str) -> dict:
    """Forget a target (its files are left untouched)."""
    s = _load(cat)
    before = len(s.get("storage_targets", []))
    s["storage_targets"] = [t for t in s.get("storage_targets", []) if t["id"] != tid]
    if len(s["storage_targets"]) == before:
        raise KeyError(f"no storage target {tid}")
    _save(cat, s)
    sb.forget_secret(tid)
    with cat.conn() as c:
        c.execute("DELETE FROM storage_copies WHERE target_id=?", (tid,))
    premis.record(cat, "policy assignment", None, f"storage target {tid} removed (files left on disk)")
    return {"removed": tid}


def _target(cat, tid: str) -> dict:
    t = next((t for t in targets(cat) if t["id"] == tid), None)
    if not t:
        raise KeyError(f"no storage target {tid}")
    if not t["reachable"]:
        raise OSError(t.get("problem") or f"storage target “{t['name']}” is not reachable "
                      f"({t.get('path') or t.get('bucket')}) — is the drive connected / the network up?")
    return t


def archive_id(cat) -> str:
    with cat.conn() as c:
        return c.execute("SELECT value FROM meta WHERE key='archive_id'").fetchone()[0]


# ------------------------------------------------------------------ catalogue snapshot

def _rows(c, sql, args=()) -> list[dict]:
    return [dict(r) for r in c.execute(sql, args)]


def snapshot(cat, item_id: str) -> dict:
    with cat.conn() as c:
        item = _rows(c, "SELECT * FROM items WHERE id=?", (item_id,))
        if not item:
            raise KeyError(f"item {item_id} not found")
        versions = _rows(c, "SELECT * FROM versions WHERE item_id=? ORDER BY number", (item_id,))
        files = _rows(c, "SELECT * FROM files WHERE version_id IN (SELECT id FROM versions WHERE item_id=?) ORDER BY id",
                      (item_id,))
        unit = _rows(c, "SELECT * FROM unit_items WHERE item_id=?", (item_id,))
        chain, uid = [], unit[0]["unit_id"] if unit else None
        while uid:
            u = _rows(c, "SELECT * FROM units WHERE id=?", (uid,))[0]
            chain.insert(0, u)
            uid = u["parent_id"]
        qc = _rows(c, "SELECT * FROM qc WHERE item_id=?", (item_id,))
        events = _rows(c, "SELECT * FROM premis_events WHERE item_id=? ORDER BY datetime, id", (item_id,))
    return {"schema": "lexi-scan/aip-catalog@1", "archive_id": archive_id(cat), "item": item[0], "versions": versions,
            "files": files, "unit_items": unit, "units": chain, "qc": qc, "premis_events": events}


def state_hash(snap: dict) -> str:
    """What makes a new AIP version: item row, versions, files (+ their SHA-256), arrangement, QC decision.
    PREMIS events alone (fixity checks, replications) do not."""
    s = {k: snap[k] for k in ("item", "versions", "files", "unit_items", "units")}
    s["qc"] = [{k: q.get(k) for k in ("decision", "reviewed_by", "reviewed_at")} for q in snap["qc"]]
    return hashlib.sha256(json.dumps(s, sort_keys=True, default=str).encode()).hexdigest()


# ------------------------------------------------------------------ AIP write / verify

def _parse_manifest(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if line.strip():
            h, rel = line.split("  ", 1)
            out[rel] = h
    return out


def _read_manifest(bag: Path, name: str = "manifest-sha256.txt") -> dict[str, str]:
    return _parse_manifest((bag / name).read_text(encoding="utf-8"))


def verify_aip(be, prefix: str) -> dict:
    """Full BagIt check on any backend: every manifest entry exists and matches (re-hashed, i.e.
    downloaded from S3), no unlisted payload, tag manifest."""
    if not be.exists(f"{prefix}/manifest-sha256.txt"):
        return {"ok": False, "missing": ["manifest-sha256.txt"], "bad": [], "extra": [], "files": 0}
    man = _parse_manifest(be.get_bytes(f"{prefix}/manifest-sha256.txt").decode("utf-8"))
    present = {k[len(prefix) + 1:] for k in be.list(prefix)}
    bad, missing = [], []
    for rel, h in man.items():
        if rel not in present:
            missing.append(rel)
        elif be.sha256(f"{prefix}/{rel}") != h:
            bad.append(rel)
    extra = sorted(k for k in present if k.startswith("data/") and k not in man)
    if "tagmanifest-sha256.txt" in present:
        for rel, h in _parse_manifest(be.get_bytes(f"{prefix}/tagmanifest-sha256.txt").decode("utf-8")).items():
            if rel not in present or be.sha256(f"{prefix}/{rel}") != h:
                bad.append(rel)
    else:
        missing.append("tagmanifest-sha256.txt")
    return {"ok": not (bad or missing or extra), "bad": bad, "missing": missing, "extra": extra, "files": len(man)}


def verify_bag(bag: Path) -> dict:
    """Folder form of verify_aip (kept for callers holding a path)."""
    return verify_aip(sb.FolderBackend(bag.parent), bag.name)


def _versions(be, base: str) -> tuple[list[int], list[int]]:
    """(committed, uncommitted) AIP version numbers under <archive>/<accession>."""
    nums = sorted(int(d[1:]) for d in be.subdirs(base) if len(d) == 4 and d[0] == "v" and d[1:].isdigit())
    committed = [n for n in nums if be.exists(f"{base}/v{n:03d}/tagmanifest-sha256.txt")]
    return committed, [n for n in nums if n not in committed]


def replicate(cat, item_id: str, tid: str, force: bool = False, progress=None) -> dict:
    """Write the item's current state as a new AIP version on one target.

    Resumable: an interrupted copy is continued (files already on the target with the right
    SHA-256 are kept). Space-saving: a file unchanged since the previous AIP version on the same
    target is hard-linked (folders) or server-side copied (S3) instead of sent again."""
    t = _target(cat, tid)
    be = backend(t)
    snap = snapshot(cat, item_id)
    sh = state_hash(snap)
    acc = snap["item"]["accession"]
    with cat.conn() as c:
        cur = c.execute("SELECT * FROM storage_copies WHERE item_id=? AND target_id=?", (item_id, tid)).fetchone()
    if cur and cur["state_hash"] == sh and cur["status"] == "ok" and not force and \
            be.exists(f"{cur['aip_path']}/tagmanifest-sha256.txt"):
        return {"item_id": item_id, "target": tid, "status": "current", "aip_version": cur["aip_version"]}

    # 1) the working copy must be intact before it is copied anywhere
    known = {f["path"]: f["sha256"] for f in snap["files"]}
    item_dir = cat.root / "items" / item_id
    payload: list[tuple[Path, str, str]] = []  # src, rel in bag, sha
    for p in sorted(x for x in item_dir.rglob("*") if x.is_file()):
        rel_arch = str(p.relative_to(cat.root)).replace(os.sep, "/")
        h = sha256_file(p)
        if rel_arch in known and known[rel_arch] != h:
            raise RuntimeError(f"REFUSED: {rel_arch} fails fixity in the working archive — repair it from a "
                               f"replica (storage.repair) before replicating")
        payload.append((p, "data/files/" + str(p.relative_to(item_dir)).replace(os.sep, "/"), h))
    missing = [rel for rel in known if not (cat.root / rel).exists()]
    if missing:
        raise RuntimeError(f"REFUSED: {len(missing)} catalogued file(s) missing from the working archive: {missing[:3]}")

    item_full = cat.get_item(item_id)
    pfiles = [{"use": f["role"], "href": "files/" + str(Path(cat.root / f["path"]).relative_to(item_dir)).replace(os.sep, "/"),
               "sha256": f["sha256"], "bytes": f["bytes"], "mime": f["mime"]} for f in snap["files"]]
    tags_data = {"data/catalog.json": json.dumps(snap, indent=1, ensure_ascii=False, default=str).encode("utf-8"),
                 "data/premis.xml": premis.premis_xml(item_full, premis.events(cat, item_id), pfiles,
                                                      "LexiCore").encode("utf-8")}
    want = {rel: h for _, rel, h in payload}
    want.update({k: hashlib.sha256(v).hexdigest() for k, v in tags_data.items()})

    # 2) where to write: resume an interrupted attempt, else the next version number
    base = f"{archive_id(cat)}/{acc}"
    committed, partial = _versions(be, base)
    prev = f"{base}/v{committed[-1]:03d}" if committed else None
    ver, staging, resumed = None, None, False
    if be.atomic_dirs:
        for d in be.subdirs(base):                       # .tmp-vNNN-<state>: ours
            if d.startswith(".tmp-v"):
                if d.endswith(sh[:12]) and not force:
                    staging, ver, resumed = f"{base}/{d}", int(d[6:9]), True
                else:
                    be.delete_tree(f"{base}/{d}")
        if staging is None:
            ver = (max(committed + partial) if (committed or partial) else 0) + 1
            staging = f"{base}/.tmp-v{ver:03d}-{sh[:12]}"
    else:
        # bucket: an uncommitted version can be resumed only if everything already there is still wanted
        for n in reversed(partial):
            pre = f"{base}/v{n:03d}"
            have = {k[len(pre) + 1:] for k in be.list(pre)}
            if have and all(k in want and be.stored_sha(f"{pre}/{k}") in (want[k], None) for k in have):
                ver, staging, resumed = n, pre, True
                break
        if staging is None:
            ver = (max(committed + partial) if (committed or partial) else 0) + 1
            staging = f"{base}/v{ver:03d}"
    prev_man = _parse_manifest(be.get_bytes(f"{prev}/manifest-sha256.txt").decode("utf-8")) if prev else {}

    # 3) payload: keep what is already there and right, link unchanged files, send the rest
    lines, total, counts = [], 0, {"sent": 0, "kept": 0, "linked": 0}
    n_all = len(payload)
    for i, (src, rel, h) in enumerate(payload, 1):
        key = f"{staging}/{rel}"
        size = src.stat().st_size
        if resumed and be.size(key) == size and (be.stored_sha(key) if not be.atomic_dirs else be.sha256(key)) == h:
            counts["kept"] += 1
        elif prev_man.get(rel) == h:
            be.link(f"{prev}/{rel}", key)
            counts["linked"] += 1
        else:
            be.put_file(key, src, h)
            counts["sent"] += 1
        lines.append(f"{h}  {rel}")
        total += size
        if progress and (i % 10 == 0 or i == n_all):
            progress(i, n_all, f"AIP v{ver}: {i}/{n_all} files")
    for name, body in tags_data.items():
        be.put_bytes(f"{staging}/{name}", body)
        lines.append(f"{hashlib.sha256(body).hexdigest()}  {name}")
        total += len(body)
    tag = {"manifest-sha256.txt": ("\n".join(lines) + "\n").encode("utf-8"),
           "bagit.txt": b"BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n",
           "bag-info.txt": (f"Source-Organization: Lexi Core Co., Ltd.\nBagging-Date: {now()[:10]}\nExternal-Identifier: {acc}\n"
                            f"Internal-Sender-Identifier: {item_id}\nBag-Group-Identifier: {archive_id(cat)}\n"
                            f"Payload-Oxum: {total}.{len(lines)}\nBag-Software-Agent: {premis.SOFTWARE}\n"
                            f"Lexi-AIP-Version: {ver}\nLexi-State-Hash: {sh}\n").encode("utf-8")}
    for name, body in tag.items():
        be.put_bytes(f"{staging}/{name}", body)
    # tag manifest last = the commit marker on buckets
    be.put_bytes(f"{staging}/tagmanifest-sha256.txt",
                 "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in tag.items()).encode("utf-8"))
    final = f"{base}/v{ver:03d}"
    if be.atomic_dirs:
        v = verify_aip(be, staging)
        if not v["ok"]:
            be.delete_tree(staging)
            raise RuntimeError(f"AIP failed verification after writing to {t['name']}: {v}")
        be.rename(staging, final)
    # buckets: every PUT carried x-amz-checksum-sha256, so the server verified each upload; the
    # scheduled replica check (verify_copy) downloads and re-hashes the whole AIP
    man_sha = hashlib.sha256(tag["manifest-sha256.txt"]).hexdigest()
    with cat.conn() as c:
        c.execute("INSERT INTO storage_copies VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id, target_id) DO UPDATE SET "
                  "aip_version=excluded.aip_version, aip_path=excluded.aip_path, state_hash=excluded.state_hash, "
                  "manifest_sha256=excluded.manifest_sha256, bytes=excluded.bytes, copied_at=excluded.copied_at, "
                  "verified_at=excluded.verified_at, status='ok'",
                  (item_id, tid, ver, final, sh, man_sha, total, now(), now(), "ok"))
    premis.record(cat, premis.PACKAGE, item_id, f"AIP v{ver} built ({len(lines)} files, {total / 1e6:.1f} MB)")
    how = ", ".join(f"{v} {k}" for k, v in counts.items() if v)
    premis.record(cat, REPLICATION, item_id, f"AIP v{ver} replicated to {t['name']} ({t['media']}"
                  f"{', off-site' if t['offsite'] else ''}{', object lock ' + str(t['lock_days']) + ' d' if t.get('lock_days') else ''}"
                  f") and verified — {how}{' (resumed)' if resumed else ''}")
    return {"item_id": item_id, "target": tid, "status": "written", "aip_version": ver, "files": len(lines),
            "bytes": total, "resumed": resumed, **counts}


def verify_copy(cat, item_id: str, tid: str) -> dict:
    t = _target(cat, tid)
    be = backend(t)
    with cat.conn() as c:
        cur = c.execute("SELECT * FROM storage_copies WHERE item_id=? AND target_id=?", (item_id, tid)).fetchone()
    if not cur:
        return {"item_id": item_id, "target": tid, "status": "none"}
    if not be.exists(f"{cur['aip_path']}/manifest-sha256.txt"):
        res, status = {"ok": False, "missing": ["(whole AIP)"]}, "missing"
    else:
        res = verify_aip(be, cur["aip_path"])
        if res["ok"] and be.sha256(f"{cur['aip_path']}/manifest-sha256.txt") != cur["manifest_sha256"]:
            res = {**res, "ok": False, "bad": ["manifest-sha256.txt (replaced)"]}
        status = "ok" if res["ok"] else "damaged"
    with cat.conn() as c:
        c.execute("UPDATE storage_copies SET verified_at=?, status=? WHERE item_id=? AND target_id=?",
                  (now(), status, item_id, tid))
    premis.record(cat, premis.FIXITY, item_id, f"replica on {t['name']} (AIP v{cur['aip_version']}) verified: {status}",
                  "success" if status == "ok" else "failure",
                  None if status == "ok" else {k: res.get(k) for k in ("bad", "missing", "extra")})
    return {"item_id": item_id, "target": tid, "status": status, **{k: res.get(k) for k in ("bad", "missing", "extra")}}


# ------------------------------------------------------------------ repair / recovery

def repair(cat, item_id: str, tid: str | None = None) -> dict:
    """Restore missing or damaged working files of one item from a replica whose copy matches."""
    srcs = [tid] if tid else [t["id"] for t in targets(cat) if t["reachable"]]
    damaged = [f for f in snapshot(cat, item_id)["files"]
               if not (cat.root / f["path"]).exists() or sha256_file(cat.root / f["path"]) != f["sha256"]]
    if not damaged:
        return {"item_id": item_id, "repaired": [], "status": "intact"}
    item_dir = cat.root / "items" / item_id
    for t_id in srcs:
        t = _target(cat, t_id)
        be = backend(t)
        with cat.conn() as c:
            cur = c.execute("SELECT * FROM storage_copies WHERE item_id=? AND target_id=?", (item_id, t_id)).fetchone()
        if not cur or not be.exists(f"{cur['aip_path']}/manifest-sha256.txt"):
            continue
        man = _parse_manifest(be.get_bytes(f"{cur['aip_path']}/manifest-sha256.txt").decode("utf-8"))
        fixed, still = [], []
        for f in damaged:
            rel_bag = "data/files/" + str((cat.root / f["path"]).relative_to(item_dir)).replace(os.sep, "/")
            if man.get(rel_bag) != f["sha256"]:
                still.append(f)
                continue
            dst = cat.root / f["path"]
            tmp = dst.with_name(dst.name + ".repair")
            try:
                be.get_file(f"{cur['aip_path']}/{rel_bag}", tmp)
            except Exception:
                still.append(f)
                continue
            if sha256_file(tmp) != f["sha256"]:
                tmp.unlink(missing_ok=True)
                still.append(f)
                continue
            if dst.exists():
                dst.chmod(stat.S_IWUSR | stat.S_IRUSR)
                dst.unlink()
            os.replace(tmp, dst)
            if f["path"].split("/")[2] == "v1":  # originals stay read-only
                dst.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            fixed.append(f["path"])
        if fixed:
            premis.record(cat, RECOVERY, item_id, f"{len(fixed)} file(s) restored from {t['name']} (AIP v{cur['aip_version']}), "
                          "checksums match the catalogue", outcome_detail={"files": fixed})
        damaged = still
        if not damaged:
            return {"item_id": item_id, "repaired": fixed, "status": "repaired", "from": t["name"]}
    raise RuntimeError(f"could not repair {len(damaged)} file(s) — no replica holds a good copy: "
                       f"{[f['path'] for f in damaged][:5]}")


def _source_backend(target_path: str | None = None, s3: dict | None = None):
    if s3:
        cfg = dict(s3)
        return sb.S3Backend({**cfg, "id": "recover"}, cfg.pop("access_key", None), cfg.get("secret_key"))
    return sb.FolderBackend(target_path)


def recover_archive(cat_root_src_target: str | None, dest: str, archive: str | None = None,
                    s3: dict | None = None, only: list[str] | None = None) -> dict:
    """Disaster recovery / restore drill: rebuild a working archive from the newest AIP that verifies,
    of every item (or the accessions in `only`) on ONE target — a folder path, or an S3 bucket given
    as `s3` {endpoint, bucket, prefix?, region?, access_key, secret_key} — into an EMPTY folder."""
    from .catalog import Catalog

    be = _source_backend(cat_root_src_target, s3)
    archives = [d for d in be.subdirs("") if not d.startswith(".")]
    if archive:
        archives = [d for d in archives if d == archive]
    if len(archives) != 1:
        raise ValueError(f"target holds {len(archives)} archives — pass archive=<id> ({archives})")
    dest_p = Path(dest)
    if dest_p.exists() and any(dest_p.iterdir()):
        raise ValueError("recover into an EMPTY folder (never over a working archive)")
    new = Catalog(dest_p)
    report = {"items": 0, "files": 0, "bad_aips": [], "fixity_failed": []}
    with new.conn() as c:
        c.execute("UPDATE meta SET value=? WHERE key='archive_id'", (archives[0],))
    for acc in be.subdirs(archives[0]):
        if acc.startswith(".") or (only and acc not in only):
            continue
        base = f"{archives[0]}/{acc}"
        committed, _ = _versions(be, base)
        good = next((f"{base}/v{n:03d}" for n in reversed(committed) if verify_aip(be, f"{base}/v{n:03d}")["ok"]), None)
        if not good:
            report["bad_aips"].append(acc)
            continue
        snap = json.loads(be.get_bytes(f"{good}/data/catalog.json").decode("utf-8"))
        iid = snap["item"]["id"]
        item_dir = new.root / "items" / iid
        pre = f"{good}/data/files/"
        for k in be.list(f"{good}/data/files"):
            be.get_file(k, item_dir / k[len(pre):])
        with new.conn() as c:
            def ins(table, rows):
                for r in rows:
                    cols = ",".join(r)
                    c.execute(f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({','.join('?' * len(r))})", list(r.values()))
            ins("items", [snap["item"]])
            ins("versions", snap["versions"])
            ins("files", snap["files"])
            ins("units", snap["units"])
            ins("unit_items", snap["unit_items"])
            ins("qc", snap["qc"])
            ins("premis_events", snap["premis_events"])
        for f in snap["files"]:
            p = new.root / f["path"]
            if f["path"].split("/")[2] == "v1" and p.exists():
                p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        new.reindex(iid)
        res = new.verify(iid)
        report["items"] += 1
        report["files"] += res["ok"] + len(res["failed"])
        if res["failed"]:
            report["fixity_failed"].append({"accession": snap["item"]["accession"], "files": res["failed"]})
    premis.record(new, RECOVERY, None, f"archive recovered from {be.describe()}: {report['items']} items, "
                  f"{report['files']} files, {len(report['bad_aips'])} unusable AIPs",
                  "success" if not (report["bad_aips"] or report["fixity_failed"]) else "failure")
    report["ok"] = not (report["bad_aips"] or report["fixity_failed"]) and report["items"] > 0
    report["root"] = str(new.root)
    report["source"] = be.describe()
    return report


# ------------------------------------------------------------------ status / policy

def status(cat) -> dict:
    ts = targets(cat)
    with cat.conn() as c:
        items = {r["id"]: dict(r) for r in c.execute("SELECT id, accession, title FROM items")}
        copies = [dict(r) for r in c.execute("SELECT * FROM storage_copies")]
    states = {}
    for iid in items:
        try:
            states[iid] = state_hash(snapshot(cat, iid))
        except KeyError:
            pass
    per_t = {t["id"]: {"current": 0, "stale": 0, "damaged": 0, "missing": len(items), "bytes": 0} for t in ts}
    by_item: dict[str, list] = {i: [] for i in items}
    tmap = {t["id"]: t for t in ts}
    for cp in copies:
        if cp["target_id"] not in per_t or cp["item_id"] not in items:
            continue
        st = per_t[cp["target_id"]]
        st["missing"] -= 1
        st["bytes"] += cp["bytes"]
        if cp["status"] != "ok":
            st["damaged"] += 1
        elif cp["state_hash"] != states.get(cp["item_id"]):
            st["stale"] += 1
        else:
            st["current"] += 1
            by_item[cp["item_id"]].append(tmap[cp["target_id"]])
    below = []
    for iid, good in by_item.items():
        copies_n = 1 + len(good)
        media = {"working"} | {t["media"] for t in good}
        offsite = any(t["offsite"] for t in good)
        if copies_n < 3 or len(media) < 2 or not offsite:
            below.append({"accession": items[iid]["accession"], "copies": copies_n, "offsite": offsite})
    pol = policy(cat)
    last = pol.get("last_drill")
    age = None
    if last:
        age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last["at"].replace("Z", "+00:00"))).days
    drill = {"last": last, "age_days": age, "every_days": pol["drill_days"],
             "due": bool(items) and bool(ts) and (age is None or age >= pol["drill_days"])}
    return {"targets": [{**t, **per_t[t["id"]]} for t in ts], "items": len(items),
            "policy": {"rule": "3-2-1", "met": len(below) == 0 and bool(items), "below": below[:50],
                       "below_count": len(below)},
            "retention": {k: pol[k] for k in ("keep_versions", "min_age_days")}, "drill": drill}


# ------------------------------------------------------------------ retention, drills, DIPs

POLICY_DEFAULTS = {"keep_versions": None, "min_age_days": 90, "drill_days": 365}


def policy(cat, **kw) -> dict:
    """Read, or update (keys given and not None), the storage policy in archive.json:
    keep_versions (None = keep every AIP version, the OAIS default), min_age_days (never prune
    a version younger than this), drill_days (remind to run a restore drill after this many days)."""
    s = _load(cat)
    pol = {**POLICY_DEFAULTS, **s.get("storage_policy", {})}
    changes = {k: v for k, v in kw.items() if k in POLICY_DEFAULTS and v is not None}
    if "keep_versions" in kw and kw["keep_versions"] == 0:
        changes["keep_versions"] = None                    # 0 = keep all
    if changes:
        if changes.get("keep_versions") is not None and int(changes["keep_versions"]) < 1:
            raise ValueError("keep at least 1 AIP version")
        pol.update(changes)
        s["storage_policy"] = {**s.get("storage_policy", {}), **changes}
        _save(cat, s)
        premis.record(cat, "policy assignment", None, "storage policy: " + ", ".join(f"{k}={v}" for k, v in changes.items()))
    return pol


def _bag_date(be, prefix: str) -> dt.date | None:
    try:
        for line in be.get_bytes(f"{prefix}/bag-info.txt").decode("utf-8").splitlines():
            if line.startswith("Bagging-Date:"):
                return dt.date.fromisoformat(line.split(":", 1)[1].strip())
    except Exception:
        return None
    return None


def prune(cat, dry_run: bool = True, target: str | None = None) -> dict:
    """Delete old AIP versions beyond the retention policy. Never touches the newest
    `keep_versions` versions, the version the catalogue points at, versions younger than
    `min_age_days`, or anything still under S3 Object Lock retention. dry_run lists only."""
    pol = policy(cat)
    keep = pol["keep_versions"]
    out = {"dry_run": dry_run, "policy": {k: pol[k] for k in ("keep_versions", "min_age_days")},
           "candidates": [], "deleted": [], "locked": []}
    if not keep:
        out["note"] = "retention keeps every AIP version (keep_versions not set)"
        return out
    today = dt.date.today()
    with cat.conn() as c:
        copies = [dict(r) for r in c.execute("SELECT * FROM storage_copies" + (" WHERE target_id=?" if target else ""),
                                             (target,) if target else ())]
        accs = {r["id"]: r["accession"] for r in c.execute("SELECT id, accession FROM items")}
    tmap = {t["id"]: t for t in targets(cat) if t["reachable"]}
    aid = archive_id(cat)
    by_item: dict[str, list] = {}
    for cp in copies:
        t = tmap.get(cp["target_id"])
        if not t or cp["item_id"] not in accs:
            continue
        be = backend(t)
        base = f"{aid}/{accs[cp['item_id']]}"
        committed, _ = _versions(be, base)
        protect = set(committed[-keep:]) | {cp["aip_version"]}
        for n in committed:
            if n in protect:
                continue
            pre = f"{base}/v{n:03d}"
            d = _bag_date(be, pre)
            if d and (today - d).days < pol["min_age_days"]:
                continue
            row = {"accession": accs[cp["item_id"]], "target": t["name"], "aip_version": n,
                   "bagged": d.isoformat() if d else None}
            out["candidates"].append(row)
            if dry_run:
                continue
            res = be.delete_tree(pre)
            if res.get("deleted"):
                out["deleted"].append(row)
                by_item.setdefault(cp["item_id"], []).append(f"v{n} on {t['name']}")
            else:
                out["locked"].append({**row, "locked_until": res.get("locked_until")})
    for iid, what in by_item.items():
        premis.record(cat, "deletion", iid, f"old AIP version(s) pruned by retention policy "
                      f"(keep {keep}, older than {pol['min_age_days']} d): {', '.join(what)}")
    return out


def record_drill(cat, report: dict) -> dict:
    """Remember a restore drill in the WORKING archive (the drill itself writes into the new folder)."""
    s = _load(cat)
    last = {"at": now(), "source": report.get("source"), "ok": bool(report.get("ok")), "items": report.get("items"),
            "files": report.get("files")}
    s.setdefault("storage_policy", {})["last_drill"] = last
    _save(cat, s)
    premis.record(cat, RECOVERY, None, f"restore drill from {last['source']}: {last['items']} items, {last['files']} "
                  f"files — {'passed' if last['ok'] else 'FAILED'}", "success" if last["ok"] else "failure")
    return last


def dip(cat, ids: list[str], tid: str, dest_dir: str | None = None, **export_kw) -> dict:
    """Dissemination package for the eLibrary built from the AIPs on one target (not from the
    working copy): the items are restored into a temporary archive, fixity-checked, then exported
    with the normal eLibrary package builder. Use it when the working archive is lost or suspect."""
    import tempfile

    from . import export
    from .catalog import Catalog

    t = _target(cat, tid)
    with cat.conn() as c:
        accs = [r["accession"] for r in c.execute(
            f"SELECT accession FROM items WHERE id IN ({','.join('?' * len(ids))})", ids)]
    if not accs:
        raise ValueError("no such items")
    with tempfile.TemporaryDirectory(prefix="lexi-dip-") as td:
        work = Path(td) / "archive"
        if t.get("kind") == "s3":
            be = backend(t)
            rep = recover_archive(None, str(work), archive_id(cat),
                                  s3={k: t[k] for k in ("endpoint", "bucket", "prefix", "region", "addressing")} |
                                  {"access_key": be.ak, "secret_key": be.sk}, only=accs)
        else:
            rep = recover_archive(t["path"], str(work), archive_id(cat), only=accs)
        if rep["bad_aips"] or rep["fixity_failed"] or rep["items"] != len(accs):
            raise RuntimeError(f"cannot build the DIP from {t['name']}: {rep}")
        if _settings_path(cat).exists():                    # same org code, NAAN, QC rules as the archive
            shutil.copy2(_settings_path(cat), work / "archive.json")
        src = Catalog(work)
        res = export.export_batch(src, ids, dest_dir or str(cat.root / "exports"), **export_kw)
        for iid in ids:                                     # an ARK minted while exporting belongs to the archive
            ark = src.get_item(iid)["metadata"].get("ark")
            if ark and not cat.get_item(iid)["metadata"].get("ark"):
                cat.set_metadata(iid, {"ark": ark})
    for iid in ids:
        premis.record(cat, premis.DISSEMINATION, iid, f"DIP built from the AIP on {t['name']} → {Path(res['zip']).name}")
    return {**res, "source": t["name"], "from_aip": True}


def due(cat) -> list[tuple[str, str]]:
    """(item, target) pairs whose replica is missing or older than the catalogue state."""
    st = []
    ts = [t for t in targets(cat) if t["reachable"]]
    if not ts:
        return st
    with cat.conn() as c:
        copies = {(r["item_id"], r["target_id"]): dict(r) for r in c.execute("SELECT * FROM storage_copies")}
        ids = [r["id"] for r in c.execute("SELECT id FROM items")]
    for iid in ids:
        sh = state_hash(snapshot(cat, iid))
        for t in ts:
            cp = copies.get((iid, t["id"]))
            if not cp or cp["state_hash"] != sh:
                st.append((iid, t["id"]))
    return st

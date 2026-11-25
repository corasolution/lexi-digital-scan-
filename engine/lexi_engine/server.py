"""JSON-RPC over stdio — the Tauri app keeps one engine process alive and talks to it.

Request  (one JSON object per line on stdin):  {"id": 7, "method": "item.get", "params": {...}}
Response (one line on stdout):                 {"id": 7, "result": {...}}  |  {"id": 7, "error": {"message": "..."}}
Event    (unsolicited line on stdout):         {"event": "progress", "data": {"job": 7, "done": 3, "total": 9, "msg": "..."}}
                                               {"event": "phone.capture", "data": {...}}

Requests run on a small thread pool so long jobs (OCR of a 200-page book) don't block
quick calls (list, get, detect). stdout is only ever written under a lock.
"""
from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, ai, auth, export, ocrmodels, ops, premis
from .catalog import DC_FIELDS, LOCAL_FIELDS, REQUIRED_FOR_EXPORT, Catalog, now
from .phone import PhoneSession


class Cancelled(Exception):
    pass


def _has_3d() -> bool:
    """The core edition is built without the 3D stack (see scripts/build-engine.sh core)."""
    import importlib.util

    return all(importlib.util.find_spec(m) is not None for m in ("trimesh", "pycolmap", "skimage"))


FEATURES = {"3d": _has_3d()}


JOB_KINDS = ("enhance", "ocr", "pdf", "coverage", "reconstruct", "clean", "ai_restore", "fixity", "validate",
             "replicate", "verify_replica")


# The client session a request runs in. The desktop app (stdio) has one; the Lexi Hub sets one per
# connected station (hub.py), so each station has its own logged-in operator.
SESSION: contextvars.ContextVar[dict | None] = contextvars.ContextVar("lexi_session", default=None)


class Engine:
    @property
    def actor(self) -> dict | None:
        """Logged-in operator of the CURRENT session (managed archives)."""
        return (SESSION.get() or self._default_session)["actor"]

    @actor.setter
    def actor(self, value: dict | None) -> None:
        (SESSION.get() or self._default_session)["actor"] = value

    def __init__(self, out=None):
        self._default_session: dict = {"actor": None}
        self.out = out or sys.stdout
        self.lock = threading.Lock()
        self.cat: Catalog | None = None
        self.phone: PhoneSession | None = None
        self.phone_profile = "book"
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.queue_wake = threading.Event()
        self.queue_thread: threading.Thread | None = None
        self.cancel_running: set[int] = set()
        self.actor = None  # logged-in operator (managed archives), per session

    # ------------------------------------------------------------ io
    def emit(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=str)
        with self.lock:
            self.out.write(line + "\n")
            self.out.flush()

    def event(self, name: str, data: dict) -> None:
        self.emit({"event": name, "data": data})

    def need_cat(self) -> Catalog:
        if not self.cat:
            raise RuntimeError("archive not opened — call archive.open first")
        return self.cat

    # ------------------------------------------------------------ dispatch
    def handle(self, req: dict) -> None:
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        fn = getattr(self, "m_" + method.replace(".", "_"), None)
        try:
            if fn is None:
                raise ValueError(f"unknown method {method}")
            if self.cat:
                auth.check(self.cat, method, self.actor, params)
            else:
                from . import licence
                licence.gate(method, params)
            premis.ACTOR.set(self.actor)
            result = fn(rid, **params)
            self.emit({"id": rid, "result": result})
        except Exception as e:
            try:
                from . import crash
                crash.record(method, params, e, __version__)
            except Exception:
                pass
            self.emit({"id": rid, "error": {"message": str(e), "type": type(e).__name__,
                                            "trace": traceback.format_exc(limit=4)}})

    def progress_for(self, rid):
        return lambda done, total, msg: self.event("progress", {"job": rid, "done": done, "total": total,
                                                                "msg": msg})

    def serve(self, inp=None) -> None:
        inp = inp or sys.stdin
        self.event("ready", {"version": __version__})
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as e:
                self.emit({"id": None, "error": {"message": f"bad json: {e}"}})
                continue
            if req.get("method") == "shutdown":
                if getattr(self, "archive_lock", None):
                    self.archive_lock.release()
                self.emit({"id": req.get("id"), "result": {"bye": True}})
                break
            self.pool.submit(self.handle, req)
        self.pool.shutdown(wait=True)
        if getattr(self, "archive_lock", None):   # stdin closed (the app quit): free the archive
            self.archive_lock.release()
        if self.phone:
            self.phone.stop()
        # Exit without running native-library destructors at interpreter teardown: MeshLab /
        # COLMAP / OpenCV globals have crashed there ("malloc_consolidate") after heavy jobs.
        # All replies are written and flushed above, and the catalog commits per call.
        with self.lock:
            self.out.flush()
        if self.out is sys.stdout:
            os._exit(0)

    # ------------------------------------------------------------ methods
    # ---- licence (Free / Pro)
    def m_licence_status(self, rid):
        from . import licence
        st = licence.status()
        return dict(st, app=licence.APP_ID, all_features=list(licence.FEATURES),
                    labels=licence.LABEL, key_present=bool(licence._pubkey()))

    def m_licence_install(self, rid, text: str | None = None, path: str | None = None):
        from . import licence
        if self.cat:
            auth.check(self.cat, "licence.install", self.actor)
        if path:
            text = Path(path).read_text(encoding="utf-8")
        st = licence.install(text or "")
        if self.cat:
            premis.record(self.cat, "licence", None, f"licence {st.get('id')} installed: {st['plan']} until {st['expires']}")
        self.event("licence.update", st)
        return self.m_licence_status(rid)

    def m_licence_remove(self, rid):
        from . import licence
        if self.cat:
            auth.check(self.cat, "licence.install", self.actor)
        licence.remove()
        self.event("licence.update", licence.status())
        return self.m_licence_status(rid)

    # ---- Pro by subscription: sign in with the Lexi account email (account.py)
    def m_account_status(self, rid):
        from . import account
        return dict(account.status(), licence=self.m_licence_status(rid))

    def m_account_signin(self, rid, email: str, password: str):
        from . import account, licence
        try:
            # a hub signed in takes ALL the subscription's seats (its stations use them through the hub)
            account.signin(email, password, kind="hub" if type(self).__name__ == "HubEngine" else "pc")
        except account.AccountError as e:
            raise ValueError(str(e))
        st = licence.status()
        if self.cat:
            premis.record(self.cat, "licence", None, f"signed in as {email.strip().lower()}: {st['plan']} until {st['expires']}")
        self.event("licence.update", st)
        return self.m_account_status(rid)

    def m_account_refresh(self, rid, force: bool = False):
        from . import account, licence
        before = (licence.status().get("expires"), licence.status().get("state"))
        account.refresh(force)
        st = licence.status()
        if (st.get("expires"), st.get("state")) != before:
            self.event("licence.update", st)
        return self.m_account_status(rid)

    def m_account_signout(self, rid):
        from . import account, licence
        email = account.status().get("email")
        account.signout()
        if self.cat and email:
            premis.record(self.cat, "licence", None, f"signed out of {email}")
        self.event("licence.update", licence.status())
        return self.m_account_status(rid)

    def m_engine_info(self, rid):
        from . import pdfmeta
        return {"version": __version__, "tesseract_langs": ops.tesseract_langs(),
                "pdfa": bool(pdfmeta.gs_binary() and pdfmeta.icc_profile()), "heic": ops.HEIC_OK,
                "khmer_shaping": __import__("PIL.features", fromlist=["check"]).check("raqm"),  # labels / reports draw Khmer correctly
                "features": FEATURES, "edition": "3d" if FEATURES["3d"] else "core",
                "profiles": list(ops.enh.DEFAULTS.keys()), "defaults": ops.enh.DEFAULTS,
                "dc_fields": DC_FIELDS, "local_fields": LOCAL_FIELDS, "required": REQUIRED_FOR_EXPORT,
                "ai_enabled": __import__("lexi_engine.licence", fromlist=["has"]).has("ai"),
                "ai_provider": ai.provider()}

    def m_archive_open(self, rid, root: str, fixity_days: int = 30, force: bool = False):
        from . import archlock, crash

        lock = archlock.ArchiveLock(Path(root).expanduser().resolve(), crash.settings()["install_id"])
        if getattr(self, "archive_lock", None) and self.archive_lock.path != lock.path:
            self.archive_lock.release()
        Path(root).expanduser().mkdir(parents=True, exist_ok=True)
        got = lock.acquire(force)
        self.archive_lock = lock
        self.cat = Catalog(root)
        if got["took_over"]:
            premis.record(self.cat, "policy assignment", None, f"archive lock taken over from "
                          f"{got['took_over'].get('station')} (no heartbeat) by {got['station']}")
        self.fixity_days = fixity_days
        recovered = self.cat.jobs_recover()
        self._schedule_fixity()
        if not self.queue_thread:
            self.queue_thread = threading.Thread(target=self._queue_loop, daemon=True)
            self.queue_thread.start()
        self.queue_wake.set()
        return {"root": str(self.cat.root), "jobs_recovered": recovered, "station": got["station"]}

    # ---- catalogue database (v1.9: SQLite or PostgreSQL / Lexi Hub)
    def m_catalog_info(self, rid):
        return self.need_cat().db.describe()

    def m_catalog_migrate(self, rid, url: str | None = None, save_url: bool = True):
        """Move this archive's catalogue from SQLite to a PostgreSQL server (admin). One-way;
        the SQLite file is kept beside it. The archive is reopened on the server afterwards."""
        from . import db, storage_backends
        from .catalog import SCHEMA

        cat = self.need_cat()
        url = url or db._url()
        if not url:
            raise ValueError("give the PostgreSQL server address (postgresql://user@host:5432/dbname)")
        with cat.conn() as c:
            busy = c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        if busy:
            raise ValueError("wait for the processing queue to finish before moving the catalogue")
        import importlib.util

        if importlib.util.find_spec("psycopg") is None:
            raise RuntimeError("PostgreSQL support is not installed in this edition — run this on the Lexi Hub "
                               "(pip install \"lexi-engine[hub]\")")
        premis.record(cat, "migration", None, f"catalogue move to PostgreSQL started ({db.schema_for(cat.root)})")
        res = db.migrate_sqlite_to_postgres(cat.root, url, SCHEMA, progress=self.progress_for(rid))
        if save_url:
            storage_backends.update_secrets({"database_url": url})
        if not os.environ.get("LEXI_DB_URL"):
            os.environ["LEXI_DB_URL"] = url
        self.cat = Catalog(cat.root)
        premis.record(self.cat, "migration", None,
                      f"catalogue moved from SQLite to PostgreSQL schema {res['schema']}: "
                      + ", ".join(f"{k} {v}" for k, v in res["rows"].items() if v))
        return {**res, **self.cat.db.describe()}

    # ---- crash reports (opt-in)
    def m_crash_settings(self, rid, enabled: bool | None = None, url: str | None = None):
        from . import crash
        if (enabled is not None or url) and self.cat:
            auth.check(self.cat, "crash.settings_set", self.actor)
        return crash.settings(enabled, url)

    def m_crash_list(self, rid):
        from . import crash
        return crash.list_reports()

    def m_crash_send(self, rid):
        from . import crash
        return crash.send()

    def m_crash_clear(self, rid):
        from . import crash
        return crash.clear()

    def m_debug_crash(self, rid):
        if os.environ.get("LEXI_DEV_CRASH") != "1":
            raise ValueError("unknown method debug.crash")
        return [][1]  # IndexError at /home/someone/secret/path — a bug, on purpose

    # ------------------------------------------------------------ batch queue
    def _run_job(self, job: dict) -> None:
        cat, jid, iid, p = self.cat, job["id"], job["item_id"], job["params"]
        premis.ACTOR.set(p.pop("_actor", None))  # the job runs as the operator who queued it

        def progress(done, total, msg):
            if jid in self.cancel_running:
                raise Cancelled()
            cat.job_update(jid, done=int(done), total=int(total), message=str(msg)[:200])
            self.event("job.update", {"id": jid, "status": "running", "done": done, "total": total, "msg": msg})

        k = job["kind"]
        if k == "enhance":
            ops.enhance_item(cat, iid, p.get("profile"), p.get("options"), p.get("from_version", 1), None,
                             p.get("format", "jpg"), progress)
        elif k == "ocr":
            if cat.get_item(iid)["type"] in ("photo", "map", "object"):
                return  # nothing to read; batch steps apply to mixed selections
            ops.ocr_item(cat, iid, None, p.get("langs", "khm+eng"), p.get("psm", 3), progress)
        elif k == "pdf":
            ops.build_pdf(cat, iid)
        elif k == "coverage":
            ops.object_coverage(cat, iid, progress)
        elif k == "reconstruct":
            ops.object_reconstruct(cat, iid, p.get("backend", "auto"), p.get("quality", "medium"), progress)
        elif k == "clean":
            ops.clean_model(cat, iid, p.get("options"), None, progress)
        elif k == "fixity":
            res = cat.verify(iid)
            premis.record(cat, premis.FIXITY, iid, f"scheduled SHA-256 check of {res['ok'] + len(res['failed'])} files",
                          "success" if not res["failed"] else "failure", {"failed": res["failed"]} if res["failed"] else None)
            if res["failed"]:
                raise RuntimeError(f"FIXITY FAILURE: {len(res['failed'])} file(s) changed or missing: {', '.join(res['failed'][:5])}")
        elif k == "replicate":
            from . import storage
            res = storage.replicate(cat, iid, p["target"], bool(p.get("force")), progress)
            progress(1, 1, f"{res['status']} AIP v{res['aip_version']}")
        elif k == "verify_replica":
            from . import storage
            res = storage.verify_copy(cat, iid, p["target"])
            if res["status"] not in ("ok", "none"):
                raise RuntimeError(f"REPLICA {res['status'].upper()} on target {p['target']}: {res}")
        elif k == "validate":
            from . import validate as val

            r = val.validate_item(cat, cat.get_item(iid))
            premis.record(cat, premis.VALIDATION, iid, f"format validation of {len(r['files'])} files",
                          "success" if r["valid"] else "failure", [f for f in r["files"] if not f["valid"]] or None)
        elif k == "ai_restore":
            ops.ai_restore_item(cat, iid, p.get("from_version"), p.get("out_scale", 2), True, progress)

    def _schedule_fixity(self) -> int:
        """Queue a fixity check for every item whose last check is older than fixity_days (or never)."""
        cat, days = self.cat, getattr(self, "fixity_days", 30)
        if not cat or days <= 0:
            return 0
        with cat.conn() as c:
            due = [r["id"] for r in c.execute(
                "SELECT i.id FROM items i WHERE NOT EXISTS (SELECT 1 FROM jobs j WHERE j.item_id=i.id AND j.kind='fixity' "
                "AND j.status IN ('queued','running')) AND COALESCE((SELECT MAX(datetime) FROM premis_events e WHERE "
                "e.item_id=i.id AND e.type='fixity check'), i.created_at) < ?",
                ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).replace(microsecond=0).isoformat(),))]
        for iid in due:
            cat.job_add(iid, "fixity", {"_actor": {"id": None, "name": "scheduled fixity", "role": None}}, "fixity-auto")
        n = len(due)
        try:  # keep replicas current: queue AIP writes for new/changed items on every reachable target
            from . import storage
            with cat.conn() as c:
                busy = {(r["item_id"], json.loads(r["params"]).get("target")) for r in c.execute(
                    "SELECT item_id, params FROM jobs WHERE kind='replicate' AND status IN ('queued','running')")}
            for iid, tid in storage.due(cat):
                if (iid, tid) not in busy:
                    cat.job_add(iid, "replicate", {"target": tid, "_actor": {"id": None, "name": "scheduled replication",
                                                                             "role": None}}, "replicate-auto")
                    n += 1
        except Exception:
            pass
        if n:
            self.queue_wake.set()
        self.last_fixity_schedule = time.time()
        self._schedule_loc_sync()
        self._schedule_monthly_report()
        return n

    def _schedule_monthly_report(self) -> bool:
        """v1.28: on the first check of a new month (archive open, then every 6 h), save last month's
        statistics report (English + Khmer, PDF + CSV) into exports/monthly-statistics/, in the background."""
        from . import statsreport

        cat = self.cat
        if not cat or getattr(self, "_monthly_running", False):
            return False
        try:
            month = statsreport.auto_due(cat)
        except Exception:
            return False
        if not month:
            return False

        def run():
            self._monthly_running = True
            try:
                self.event("stats.monthly_report", statsreport.auto_run(cat, month))
            except Exception:
                pass
            finally:
                self._monthly_running = False

        threading.Thread(target=run, daemon=True).start()
        return True

    def _schedule_loc_sync(self) -> bool:
        """v1.9: compare LC-linked authorities with id.loc.gov every `authority_sync_days` (archive.json,
        default 30, 0 = off), in the background. Offline → silently tried again at the next round."""
        from . import authority

        cat = self.cat
        if not cat or getattr(self, "_loc_sync_running", False):
            return False
        try:
            if not authority.sync_due(cat):
                return False
        except Exception:
            return False

        def run():
            self._loc_sync_running = True
            try:
                rep = authority.sync_check(cat, scheduled=True)
                todo = sum(v for k, v in rep["counts"].items() if k != "ok")
                self.event("authority.sync", {"counts": rep["counts"], "to_review": todo})
            except Exception:
                pass
            finally:
                self._loc_sync_running = False

        threading.Thread(target=run, daemon=True).start()
        return True

    def _queue_loop(self) -> None:
        while True:
            if time.time() - getattr(self, "last_fixity_schedule", 0) > 6 * 3600:  # re-check twice a day
                try:
                    self._schedule_fixity()
                except Exception:
                    pass
            job = self.cat.job_next() if self.cat else None
            if not job:
                self.queue_wake.wait(timeout=5)
                self.queue_wake.clear()
                continue
            self.event("job.update", {"id": job["id"], "status": "running", "item_id": job["item_id"], "kind": job["kind"]})
            try:
                self._run_job(job)
                self.cat.job_update(job["id"], status="done", finished_at=now())
                status, err = "done", None
            except Cancelled:
                self.cat.job_update(job["id"], status="cancelled", finished_at=now())
                status, err = "cancelled", None
            except Exception as e:  # a failed job never stops the queue
                self.cat.job_update(job["id"], status="failed", error=str(e)[:1000], finished_at=now())
                status, err = "failed", str(e)
            self.cancel_running.discard(job["id"])
            self.event("job.update", {"id": job["id"], "status": status, "item_id": job["item_id"], "error": err})

    def m_jobs_enqueue(self, rid, ids: list[str], steps: list[str], params: dict | None = None):
        cat = self.need_cat()
        bad = [s for s in steps if s not in JOB_KINDS]
        if bad:
            raise ValueError(f"unknown steps {bad}; expected {JOB_KINDS}")
        batch = f"B{int(time.time())}"
        created = [cat.job_add(i, s, {**(params or {}).get(s, {}), "_actor": self.actor}, batch) for i in ids for s in steps]
        self.queue_wake.set()
        return {"batch": batch, "jobs": created}

    def m_jobs_list(self, rid, status: str | None = None):
        return self.need_cat().jobs(status)

    def m_jobs_cancel(self, rid, id: int):
        cat = self.need_cat()
        job = next((j for j in cat.jobs() if j["id"] == id), None)
        if not job:
            raise KeyError(f"job {id}")
        if job["status"] == "queued":
            cat.job_update(id, status="cancelled", finished_at=now())
        elif job["status"] == "running":
            self.cancel_running.add(id)  # stops at the next progress step
        return {"id": id, "requested": True}

    def m_jobs_retry(self, rid, id: int):
        self.need_cat().job_update(id, status="queued", error=None, done=0, total=0, finished_at=None)
        self.queue_wake.set()
        return {"id": id}

    def m_jobs_clear(self, rid):
        with self.need_cat().conn() as c:
            n = c.execute("DELETE FROM jobs WHERE status IN ('done','cancelled')").rowcount
        return {"cleared": n}

    # ------------------------------------------------------------ operators / session
    def m_operators_list(self, rid):
        cat = self.need_cat()
        return {"managed": auth.managed(cat), "operators": auth.list_operators(cat), "me": self.actor}

    def m_operators_create(self, rid, name: str, role: str, pin: str):
        cat = self.need_cat()
        first = not auth.managed(cat)
        op = auth.create(cat, name, role, pin)
        if first:
            self.actor = {"id": op["id"], "name": op["name"], "role": op["role"]}
        premis.record(cat, "policy assignment", None, f"operator {op['name']} created with role {op['role']}",
                      actor=self.actor)
        return op

    def m_operators_update(self, rid, id: str, role: str | None = None, active: bool | None = None, pin: str | None = None):
        op = auth.update(self.need_cat(), id, role, active, pin)
        premis.record(self.cat, "policy assignment", None, f"operator {op['name']} updated: role={op['role']} active={op['active']}"
                      + (" (PIN reset)" if pin else ""))
        return op

    def m_session_login(self, rid, id: str, pin: str):
        self.actor = auth.login(self.need_cat(), id, pin)
        return self.actor

    def m_session_logout(self, rid):
        self.actor = None
        return {"ok": True}

    def m_session_whoami(self, rid):
        return {"me": self.actor, "managed": auth.managed(self.cat) if self.cat else False}

    # ---- library cataloguing helpers
    def m_metadata_romanize(self, rid, id: str | None = None, text: str | None = None):
        """ALA-LC draft romanisation of the title + creators (or any text). Never saves."""
        from .romanize import has_khmer, romanize
        if text is not None:
            return {"text": romanize(text), "draft": True}
        md = self.need_cat().get_item(id)["metadata"]
        cre = md.get("creator") or []
        return {"title_romanized": romanize(md.get("title")) if has_khmer(md.get("title")) else None,
                "creator_romanized": [romanize(c) if has_khmer(c) else c for c in cre] if any(has_khmer(c) for c in cre) else None,
                "draft": True, "note": "Draft ALA-LC transliteration — check it; put spaces between words first."}

    def m_ark_settings(self, rid, naan: str | None = None, shoulder: str | None = None):
        from . import interop
        if naan is None and shoulder is None:
            return interop.ark_settings(self.need_cat())
        auth.check(self.cat, "ark.settings_set", self.actor)
        return interop.set_ark_settings(self.cat, naan, shoulder)

    def m_edtf_parse(self, rid, text: str):
        from .edtf import parse
        return parse(text)

    def m_vocab_list(self, rid):
        from . import vocab
        return {"rights": [{"uri": u, "label": l} for u, l in vocab.RIGHTS.items()], "genre": vocab.LCGFT,
                "default_genre": vocab.DEFAULT_GENRE}

    # ---- access control + redaction
    def m_access_redact(self, rid, id: str, regions: dict, reason: str, from_version: int | None = None):
        from . import access
        return access.redact(self.need_cat(), id, regions, from_version, reason)

    def m_fingers_detect(self, rid, id: str, from_version: int | None = None):
        from . import fingers
        return fingers.detect(self.need_cat(), id, from_version)

    def m_fingers_remove(self, rid, id: str, regions: dict, from_version: int | None = None):
        from . import fingers
        return fingers.remove(self.need_cat(), id, regions, from_version)

    def m_access_status(self, rid, id: str):
        from . import access
        it = self.need_cat().get_item(id)
        v, mode = access.export_version(it)
        return {**access.effective(it["metadata"]), "export_mode": mode, "export_version": v["number"] if v else None,
                "redacted_versions": [x["number"] for x in it["versions"] if access.is_redacted(it, x)]}

    # ---- OAIS storage (AIPs on replica targets)
    def m_storage_targets(self, rid):
        from . import storage
        return storage.targets(self.need_cat())

    def m_storage_add_target(self, rid, name: str, path: str | None = None, offsite: bool = False, media: str = "disk",
                             kind: str = "folder", s3: dict | None = None):
        from . import storage
        return storage.add_target(self.need_cat(), name, path, offsite, media, kind, s3)

    def m_storage_credentials(self, rid, id: str, access_key: str, secret_key: str):
        from . import storage
        return storage.set_credentials(self.need_cat(), id, access_key, secret_key)

    def m_storage_policy(self, rid, keep_versions: int | None = None, min_age_days: int | None = None,
                         drill_days: int | None = None):
        from . import storage
        if any(v is not None for v in (keep_versions, min_age_days, drill_days)):
            auth.check(self.cat, "storage.policy_set", self.actor)
        return storage.policy(self.need_cat(), keep_versions=keep_versions, min_age_days=min_age_days,
                              drill_days=drill_days)

    def m_storage_prune(self, rid, dry_run: bool = True, target: str | None = None):
        from . import storage
        return storage.prune(self.need_cat(), dry_run, target)

    def m_storage_dip(self, rid, ids: list[str], target: str, dest_dir: str | None = None, version: str = "latest",
                      include_masters: bool = False, formats: list[str] | None = None, org_code: str = "LexiCore",
                      base_url: str | None = None):
        from . import storage
        return storage.dip(self.need_cat(), ids, target, dest_dir, version=version, include_masters=include_masters,
                           progress=self.progress_for(rid), formats=formats, org_code=org_code, base_url=base_url)

    def m_storage_update_target(self, rid, id: str, name: str | None = None, offsite: bool | None = None,
                                media: str | None = None):
        from . import storage
        return storage.update_target(self.need_cat(), id, name=name, offsite=offsite, media=media)

    def m_storage_remove_target(self, rid, id: str):
        from . import storage
        return storage.remove_target(self.need_cat(), id)

    def m_storage_status(self, rid):
        from . import storage
        return storage.status(self.need_cat())

    def m_storage_run(self, rid, ids: list[str] | None = None, target: str | None = None, force: bool = False):
        """Queue AIP replication (default: everything due on every reachable target)."""
        from . import storage
        cat = self.need_cat()
        if ids or target or force:
            tids = [target] if target else [t["id"] for t in storage.targets(cat) if t["reachable"]]
            with cat.conn() as c:
                ids = ids or [r["id"] for r in c.execute("SELECT id FROM items")]
            pairs = [(i, t) for i in ids for t in tids]
        else:
            pairs = storage.due(cat)
        jobs = [cat.job_add(i, "replicate", {"target": t, "force": force, "_actor": self.actor}, "replicate-manual")
                for i, t in pairs]
        self.queue_wake.set()
        return {"jobs": jobs}

    def m_storage_verify(self, rid, target: str | None = None):
        from . import storage
        cat = self.need_cat()
        with cat.conn() as c:
            pairs = [(r["item_id"], r["target_id"]) for r in c.execute(
                "SELECT item_id, target_id FROM storage_copies" + (" WHERE target_id=?" if target else ""),
                (target,) if target else ())]
        jobs = [cat.job_add(i, "verify_replica", {"target": t, "_actor": self.actor}, "verify-replicas") for i, t in pairs]
        self.queue_wake.set()
        return {"jobs": jobs}

    def m_storage_repair(self, rid, id: str, target: str | None = None):
        from . import storage
        return storage.repair(self.need_cat(), id, target)

    def m_storage_recover(self, rid, dest: str, target_path: str | None = None, archive: str | None = None,
                          target: str | None = None, s3: dict | None = None):
        """Restore drill / disaster recovery into an EMPTY folder. Source: a folder (`target_path`), an S3
        bucket (`s3` with keys), or a target of the open archive (`target`). With an archive open, the
        drill is recorded in it (Settings → Storage reminds when the next one is due)."""
        from . import storage
        if target:
            t = storage._target(self.need_cat(), target)
            if t.get("kind") == "s3":
                be = storage.backend(t)
                s3 = {k: t[k] for k in ("endpoint", "bucket", "prefix", "region", "addressing")} | \
                     {"access_key": be.ak, "secret_key": be.sk}
            else:
                target_path = t["path"]
            archive = archive or storage.archive_id(self.cat)
        if not (target_path or s3):
            raise ValueError("give a folder (target_path), an S3 bucket (s3) or a storage target")
        rep = storage.recover_archive(target_path, dest, archive, s3)
        if self.cat:
            rep["drill"] = storage.record_drill(self.cat, rep)
        return rep

    # ---- authority control
    def m_authority_list(self, rid, q: str | None = None, kind: str | None = None, limit: int = 200):
        from . import authority
        return authority.list_(self.need_cat(), q, kind, limit)

    def m_authority_get(self, rid, id: str):
        from . import authority
        return authority.get(self.need_cat(), id)

    def m_authority_create(self, rid, kind: str, label: str, label_vernacular: str | None = None,
                           label_romanized: str | None = None, variants: list[str] | None = None, uri: str | None = None,
                           source: str = "local", dates: str | None = None, note: str | None = None):
        from . import authority
        return authority.create(self.need_cat(), kind, label, label_vernacular, label_romanized, variants, uri, source,
                                dates, note)

    def m_authority_update(self, rid, id: str, **fields):
        from . import authority
        return authority.update(self.need_cat(), id, **fields)

    def m_authority_delete(self, rid, id: str):
        from . import authority
        return authority.delete(self.need_cat(), id)

    def m_authority_resolve(self, rid, id: str):
        """Which of an item's values are controlled (Metadata tab shows a link badge)."""
        from . import authority
        res = authority.resolve(self.need_cat(), self.cat.get_item(id))
        return {f: {v: {"id": a["id"], "label": a["label"], "uri": a["uri"], "kind": a["kind"]} for v, a in m.items()}
                for f, m in res.items()}

    def m_authority_harvest(self, rid, limit: int = 300):
        from . import authority
        return authority.harvest(self.need_cat(), limit)

    def m_authority_lookup(self, rid, q: str, vocab: str = "names", count: int = 10):
        from . import authority
        return authority.lookup(q, vocab, count)

    def m_authority_sync_check(self, rid, ids: list[str] | None = None):
        """Check LC-linked authorities against id.loc.gov (changed / deprecated / gone). Read-only."""
        from . import authority
        return authority.sync_check(self.need_cat(), ids, progress=self.progress_for(rid))

    def m_authority_elibrary_status(self, rid):
        from . import elibrary_authors
        return elibrary_authors.status(self.need_cat())

    def m_authority_elibrary_sync(self, rid, url: str, token: str, full: bool = False):
        """Pull the authors kept in eLibrary admin into the authority file (optional; free)."""
        from . import elibrary_authors
        return elibrary_authors.sync(self.need_cat(), url, token, full=full, progress=self.progress_for(rid))

    def m_authority_sync_settings(self, rid, days: int | None = None):
        """Automatic LoC check interval in days (0 = off). Changing it needs admin."""
        from . import authority
        if days is not None:
            auth.check(self.need_cat(), "authority.sync_settings_set", self.actor)
        return authority.sync_settings(self.need_cat(), days)

    def m_authority_sync_last(self, rid):
        from . import authority
        return authority.last_sync(self.need_cat())

    def m_authority_sync_apply(self, rid, changes: list[dict]):
        from . import authority
        return authority.sync_apply(self.need_cat(), changes)

    # ---- archival arrangement (ISAD(G) / EAD3 / labels)
    def m_unit_tree(self, rid):
        from . import arrangement as ar
        return ar.tree(self.need_cat())

    def m_unit_get(self, rid, id: str):
        from . import arrangement as ar
        return ar.get(self.need_cat(), id)

    def m_unit_create(self, rid, level: str, code: str, title: str, parent_id: str | None = None, fields: dict | None = None):
        from . import arrangement as ar
        return ar.create(self.need_cat(), level, code, title, parent_id, fields)

    def m_unit_update(self, rid, id: str, title: str | None = None, code: str | None = None, fields: dict | None = None,
                      replace: bool = False):
        from . import arrangement as ar
        return ar.update(self.need_cat(), id, title, code, fields, replace)

    def m_unit_move(self, rid, id: str, parent_id: str | None = None):
        from . import arrangement as ar
        return ar.move(self.need_cat(), id, parent_id)

    def m_unit_delete(self, rid, id: str):
        from . import arrangement as ar
        return ar.delete(self.need_cat(), id)

    def m_unit_assign(self, rid, ids: list[str], unit_id: str | None = None):
        from . import arrangement as ar
        return ar.assign(self.need_cat(), ids, unit_id)

    def m_unit_fields(self, rid):
        from . import arrangement as ar
        return {"levels": ar.LEVELS, "children": {str(k): sorted(v) for k, v in ar.CHILD_OK.items()},
                "fields": ar.ISAD, "mandatory": ar.MANDATORY, "repository": ar.repo_settings(self.need_cat())}

    def m_unit_repository(self, rid, country_code: str | None = None, repository_code: str | None = None,
                          repository_name: str | None = None):
        from . import arrangement as ar
        return ar.set_repo_settings(self.need_cat(), country_code=country_code, repository_code=repository_code,
                                    repository_name=repository_name)

    def m_item_context(self, rid, id: str):
        from . import arrangement as ar
        return ar.item_context(self.need_cat(), self.cat.get_item(id))

    def m_ead_export(self, rid, id: str, dest: str | None = None, base_url: str | None = None):
        from . import arrangement as ar
        xml = ar.ead3(self.need_cat(), id, base_url)
        out = Path(dest) if dest else self.cat.root / "exports" / f"ead-{ar.get(self.cat, id)['code']}.xml"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(xml, encoding="utf-8")
        premis.record(self.cat, premis.DISSEMINATION, None, f"EAD3 finding aid exported: {out.name}")
        return {"path": str(out), "bytes": out.stat().st_size}

    def m_labels_pdf(self, rid, item_ids: list[str] | None = None, unit_ids: list[str] | None = None,
                     dest: str | None = None, base_url: str | None = None):
        from . import arrangement as ar
        return ar.labels_pdf(self.need_cat(), item_ids, unit_ids, dest, base_url)

    # ---- QC workflow
    def m_qc_get(self, rid, id: str):
        from . import qc
        return qc.get(self.need_cat(), id)

    def m_qc_check(self, rid, id: str):
        from . import qc
        return qc.check(self.need_cat(), id)

    def m_qc_set_expected(self, rid, id: str, pages: int | None = None):
        from . import qc
        return qc.set_expected(self.need_cat(), id, pages)

    def m_qc_submit(self, rid, id: str, override_note: str | None = None):
        from . import qc
        return qc.submit(self.need_cat(), id, override_note)

    def m_qc_approve(self, rid, id: str, note: str | None = None):
        from . import qc
        return qc.approve(self.need_cat(), id, note)

    def m_qc_reject(self, rid, id: str, reason: str = ""):
        from . import qc
        return qc.reject(self.need_cat(), id, reason)

    def m_qc_reopen(self, rid, id: str, reason: str = ""):
        from . import qc
        return qc.reopen(self.need_cat(), id, reason)

    def m_stats_report(self, rid, days: int = 30, tz_offset_min: int = 0, until: str | None = None):
        """Throughput + QC statistics from the PREMIS trail (approver; v1.24)."""
        from . import stats
        return stats.report(self.need_cat(), days, tz_offset_min, until)

    def m_stats_monthly(self, rid, enabled: bool | None = None):
        """The automatic monthly report: on/off (admin), the last one made and where (v1.28)."""
        from . import statsreport
        if enabled is not None:
            auth.check(self.need_cat(), "stats.monthly_set", self.actor)
        return statsreport.auto_settings(self.need_cat(), enabled)

    def m_stats_monthly_run(self, rid, month: str | None = None):
        """Make the automatic report now (last month, or the month given) — approver (v1.28)."""
        from . import statsreport
        return statsreport.auto_run(self.need_cat(), month)

    def m_stats_export(self, rid, month: str, format: str = "pdf", lang: str = "en", tz_offset_min: int = 0,
                       dest: str | None = None):
        """One calendar month of statistics as a PDF or CSV, English or Khmer (approver; v1.26)."""
        from . import statsreport
        return statsreport.export(self.need_cat(), month, tz_offset_min, lang, format, dest,
                                  (self.actor or {}).get("name"))

    def m_qc_queue(self, rid, status: str = "qc"):
        from . import qc
        return qc.queue(self.need_cat(), status)

    def m_qc_settings(self, rid, qc_required: bool | None = None, require_masters: bool | None = None):
        from . import qc
        if qc_required is None and require_masters is None:
            return qc.settings(self.need_cat())
        from . import auth
        auth.check(self.cat, "qc.settings_set", self.actor)
        return qc.set_settings(self.cat, qc_required=qc_required, require_masters=require_masters)

    # ---- capture sessions (master capture standard)
    def m_session_start(self, rid, device: str = "", lighting: str = "", notes: str = ""):
        from . import capture_std as cs
        return cs.start(self.need_cat(), device, lighting, notes)

    def m_session_current(self, rid):
        from . import capture_std as cs
        return cs.current(self.need_cat())

    def m_session_list(self, rid, limit: int = 50):
        from . import capture_std as cs
        return cs.list_sessions(self.need_cat(), limit)

    def m_session_end(self, rid, id: str):
        from . import capture_std as cs
        return cs.end(self.need_cat(), id)

    def m_session_target(self, rid, id: str, image_b64: str | None = None, path: str | None = None,
                         reference_lab: list | None = None, chart: str = "classic", reference_cgats: str | None = None):
        from . import capture_std as cs
        return cs.target(self.need_cat(), id, image_b64, path, reference_lab, chart, reference_cgats)

    # ---- tethered camera (gphoto2)
    def m_tether_status(self, rid):
        from . import tether
        return tether.status()

    def m_tether_capture(self, rid, id: str):
        from . import tether
        return tether.capture(self.need_cat(), id)

    def m_tether_frame(self, rid, max_side: int = 2000):
        """A test shot that is NOT stored (ruler measurement, framing check): data URL + full size."""
        import tempfile

        from . import ops, tether
        with tempfile.TemporaryDirectory(prefix="lexi-frame-") as td:
            files = tether.shoot(Path(td))
            pick = ([f for f in files if f.suffix.lower() in ops.RAW_EXT] or files or [None])[0]
            if pick is None:
                raise RuntimeError("the camera sent no file")
            w, h = ops.image_size(pick)
            return {"image": ops.thumbnail_b64(pick, max_side), "width": w, "height": h}

    def m_tether_target(self, rid, session: str, chart: str = "classic", reference_lab: list | None = None,
                        reference_cgats: str | None = None):
        """Shoot the colour target with the tethered camera (RAW) and grade it for the session."""
        import tempfile

        from . import capture_std as cs
        from . import ops, tether
        with tempfile.TemporaryDirectory(prefix="lexi-target-") as td:
            files = tether.shoot(Path(td))
            raw = [f for f in files if f.suffix.lower() in ops.RAW_EXT] or files
            if not raw:
                raise RuntimeError("the camera sent no file")
            return cs.target(self.need_cat(), session, path=str(raw[0]), reference_lab=reference_lab, chart=chart,
                             reference_cgats=reference_cgats)

    def m_session_ppi(self, rid, id: str, p1: list, p2: list, mm: float, width: int | None = None, height: int | None = None):
        from . import capture_std as cs
        return cs.set_ppi(self.need_cat(), id, p1, p2, mm, width, height)

    def m_fixity_status(self, rid):
        cat = self.need_cat()
        with cat.conn() as c:
            rows = c.execute(
                "SELECT e.item_id, e.datetime, e.outcome, e.outcome_detail, i.accession, i.title FROM premis_events e "
                "JOIN items i ON i.id=e.item_id WHERE e.type='fixity check' AND e.datetime = (SELECT MAX(datetime) FROM "
                "premis_events x WHERE x.item_id=e.item_id AND x.type='fixity check')").fetchall()
            total = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        failed = [dict(r) for r in rows if r["outcome"] == "failure"]
        return {"items": total, "checked": len(rows), "failed": failed, "every_days": getattr(self, "fixity_days", 30),
                "last": max((r["datetime"] for r in rows), default=None)}

    def m_fixity_run(self, rid, ids: list[str] | None = None):
        cat = self.need_cat()
        with cat.conn() as c:
            ids = ids or [r["id"] for r in c.execute("SELECT id FROM items")]
        jobs = [cat.job_add(i, "fixity", {"_actor": self.actor}, "fixity-manual") for i in ids]
        self.queue_wake.set()
        return {"jobs": jobs}

    def m_validate_item(self, rid, id: str):
        from . import validate as val
        r = val.validate_item(self.need_cat(), self.cat.get_item(id))
        premis.record(self.cat, premis.VALIDATION, id, f"format validation of {len(r['files'])} files",
                      "success" if r["valid"] else "failure", [f for f in r["files"] if not f["valid"]] or None)
        return r

    def m_validate_tools(self, rid):
        from . import validate as val
        return val.tools()

    def m_premis_events(self, rid, id: str | None = None, limit: int = 1000):
        return premis.events(self.need_cat(), id, limit)

    def m_item_discard_page(self, rid, id: str, file_id: str, reason: str = ""):
        res = self.need_cat().discard_page(id, file_id, reason)
        premis.record(self.cat, premis.DELETION, id, f"draft capture discarded ({reason or 'no reason given'}); file retained in discarded/",
                      file_id=file_id)
        return res

    def m_item_create(self, rid, type: str, title: str | None = None, metadata: dict | None = None,
                      collection: str | None = None, provisional: dict | None = None):
        """provisional (v1.19): {id, created} of an item a hub station started while the hub was
        unreachable; the accession number is given now, the original start time is kept in PREMIS."""
        if type == "object" and not FEATURES["3d"]:
            raise RuntimeError("3D objects need the Lexi Digital Scan 3D edition")
        cat = self.need_cat()
        if provisional:
            pid = str(provisional.get("id") or "")
            if not re.fullmatch(r"prov-[0-9a-f-]{20,60}", pid):
                raise ValueError("provisional.id: not a provisional item id")
            # the station may ask twice (it lost the answer): the same provisional item → the same item
            with cat.conn() as c:
                r = c.execute("SELECT item_id FROM premis_events WHERE type=? AND detail LIKE ?",
                              (premis.ACCESSION, f"%provisional item {pid} %")).fetchone()
            if r and r["item_id"]:
                return cat.get_item(r["item_id"])
        it = cat.create_item(type, title, metadata, collection)
        note = ""
        if provisional:
            note = (f"; started offline as provisional item {pid}"
                    f" on {str(provisional.get('created'))[:40]}, accession given when it reached the hub")
        premis.record(self.cat, premis.ACCESSION, it["id"], f"item {it['accession']} registered ({type}){note}",
                      outcome_detail={"provisional": provisional} if provisional else None)
        return it

    def m_item_duplicates(self, rid, id: str):
        """Other items whose first original pages look the same (v1.19, the same item captured twice)."""
        from . import qc
        return qc.item_duplicates(self.need_cat(), id)

    def m_item_list(self, rid, q: str | None = None, type: str | None = None, limit: int = 200, offset: int = 0):
        return self.need_cat().list_items(q, type, limit, offset)

    def m_item_get(self, rid, id: str):
        return self.need_cat().get_item(id)

    def m_item_delete(self, rid, id: str):
        it = self.need_cat().get_item(id)
        res = self.cat.delete_item(id)
        premis.record(self.cat, premis.DELETION, id, f"item {it['accession']} and all versions deleted by an admin")
        return res

    def m_item_add_files(self, rid, id: str, files: list[str]):
        return ops.add_pages(self.need_cat(), id, files, self.progress_for(rid))

    def m_item_reorder(self, rid, id: str, file_ids: list[str]):
        res = self.need_cat().reorder_pages(id, file_ids)
        premis.record(self.cat, premis.METADATA_MODIFICATION, id, "page order of the original changed (structural metadata)")
        return res

    def m_item_verify(self, rid, id: str):
        res = self.need_cat().verify(id)
        premis.record(self.cat, premis.FIXITY, id, f"SHA-256 of {res['ok'] + len(res['failed'])} files re-computed",
                      "success" if not res["failed"] else "failure", {"failed": res["failed"]} if res["failed"] else None)
        return res

    def m_metadata_set(self, rid, id: str, metadata: dict, replace: bool = False):
        before = self.need_cat().get_item(id)["metadata"]
        it = self.cat.set_metadata(id, metadata, replace)
        changed = sorted(k for k in set(before) | set(it["metadata"]) if before.get(k) != it["metadata"].get(k))
        if changed:
            premis.record(self.cat, premis.METADATA_MODIFICATION, id, "fields changed: " + ", ".join(changed),
                          outcome_detail={k: {"from": before.get(k), "to": it["metadata"].get(k)} for k in changed})
        return it

    # ---- AI (Pro, Gemini): suggestions only — the UI applies what the cataloguer accepts
    def _ai_item(self, id: str) -> dict:
        it = self.need_cat().get_item(id)
        ai.refuse_private(it)
        return it

    def _ai_log(self, id: str, task: str, r: dict, n: int = 1) -> None:
        premis.record(self.cat, "ai", id, f"AI {task} ({n} call{'s' if n != 1 else ''}): {r.get('provider')} "
                      f"{r.get('model')}" + (f", {r['credits_charged']} credits" if r.get("credits_charged") is not None else ""),
                      outcome_detail={"task": task, "provider": r.get("provider"), "model": r.get("model"),
                                      "credits": r.get("credits_charged"), "usage": r.get("usage")})

    def m_metadata_suggest(self, rid, id: str):
        it = self._ai_item(id)
        texts = [p["ocr_text"] or "" for v in it["versions"] for p in v["pages"] if p["ocr_text"]]
        res = ai.suggest("\n".join(texts), it["type"], it["metadata"])
        self._ai_log(id, "metadata", res)
        return res

    @staticmethod
    def _ocr_version(it: dict, version: int | None):
        vs = [v for v in it["versions"] if v["kind"] != "ai-restored"]
        if version is not None:
            vs = [v for v in it["versions"] if v["number"] == version]
            if not vs:
                raise ValueError(f"no version {version}")
            return vs[0]
        with_ocr = [v for v in vs if any(p.get("ocr_text") for p in v["pages"])]
        if not with_ocr:
            raise ValueError("Run OCR first — there is no text to check")
        return with_ocr[-1]

    def m_ai_estimate(self, rid, task: str, id: str, version: int | None = None, pages: list[int] | None = None):
        it = self.need_cat().get_item(id)
        if task == "page_check":
            v = self._ocr_version(it, version)
            n = len([p for p in v["pages"] if p.get("ocr_text") and (not pages or p["seq"] in pages)])
        else:
            n = 1
        if task not in ai.ESTIMATE:
            raise ValueError("task must be one of metadata, summary, page_check")
        if not any(p.get("ocr_text") for v in it["versions"] for p in v["pages"]):
            n = 0 if task in ("metadata", "summary") else n
        return {"task": task, "calls": n, "credits": n * ai.ESTIMATE[task], "per_call": ai.ESTIMATE[task],
                "provider": ai.provider()}

    def m_ai_ocr_check(self, rid, id: str, version: int | None = None, pages: list[int] | None = None):
        """Gemini reads each page image and corrects the machine OCR → suggestions per page (apply with ocr.correct)."""
        it = self._ai_item(id)
        v = self._ocr_version(it, version)
        todo = [p for p in v["pages"] if p.get("ocr_text") and (not pages or p["seq"] in pages)]
        prog = self.progress_for(rid)
        out, total, last = [], 0, {}
        for i, p in enumerate(todo, 1):
            prog(i - 1, len(todo), f"AI check page {p['seq']}")
            r = ai.generate("page_check", ai.PROMPTS["page_check"].format(text=p["ocr_text"][:20000]),
                            ai.page_jpeg(p.get("display_path") or p["path"]), max_output_tokens=8192)
            d = r["data"]
            out.append({"file_id": p["id"], "seq": p["seq"], "text": d.get("text", ""), "changes": d.get("changes", []),
                        "confidence": d.get("confidence"), "machine": p["ocr_text"],
                        "unchanged": d.get("text", "").strip() == p["ocr_text"].strip()})
            total += r.get("credits_charged") or 0
            last = r
        prog(len(todo), len(todo), "AI check done")
        if todo:
            self._ai_log(id, "page_check", dict(last, credits_charged=total if last.get("credits_charged") is not None else None), len(todo))
        return {"version": v["number"], "pages": out, "credits_charged": total if last.get("credits_charged") is not None else None,
                "credits_left": last.get("credits_left"), "model": last.get("model"), "provider": last.get("provider")}

    def m_ai_summary(self, rid, id: str):
        it = self._ai_item(id)
        texts = [p["ocr_text"] or "" for v in it["versions"] for p in v["pages"] if p["ocr_text"]]
        if not "".join(texts).strip():
            raise ValueError("Run OCR first — there is no text to read")
        r = ai.generate("summary", ai.PROMPTS["summary"].format(type=it["type"], title=it.get("title") or "",
                                                               text="\n".join(texts)[:30000]), max_output_tokens=2000)
        self._ai_log(id, "summary", r)
        d = r.pop("data")
        return {"summary_km": d.get("summary_km", ""), "summary_en": d.get("summary_en", ""),
                "confidence": d.get("confidence"), **r}

    # ---- overnight AI jobs (half price): <archive>/ai-batches/<batch>.json, results reviewed like ai.ocr_check
    def _batch_dir(self) -> Path:
        d = self.need_cat().root / "ai-batches"
        d.mkdir(exist_ok=True)
        return d

    def _batch_jobs(self) -> list[dict]:
        out = []
        for f in sorted(self._batch_dir().glob("*.json")):
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except ValueError:
                pass
        return out

    def _batch_save(self, job: dict) -> None:
        p = self._batch_dir() / f"{job['id']}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)

    @staticmethod
    def _batch_view(job: dict) -> dict:
        ent = job.get("entries", [])
        return {k: job.get(k) for k in ("id", "task", "status", "created", "done", "credits_charged", "error", "model")} | {
            "pages": len(job.get("pages", [])), "requests": len(ent), "kinds": sorted({e["kind"] for e in ent}),
            "items": sorted({p["item_id"] for p in job.get("pages", []) + ent}),
            "to_review": len({e["item_id"] for e in ent if "data" in e and not e.get("dismissed")}),
            "titles": job.get("titles", {})}

    @staticmethod
    def _text_basis(it: dict) -> tuple[str, str]:
        """The OCR text an overnight metadata / summary request reads, and its fingerprint (a later
        correction or new OCR makes the suggestion 'based on older text')."""
        vs = [v for v in it["versions"] if v["kind"] != "ai-restored" and any(p.get("ocr_text") for p in v["pages"])]
        if not vs:
            return "", ""
        text = "\n".join(p["ocr_text"] for p in vs[-1]["pages"] if p.get("ocr_text"))
        return text, hashlib.sha256(text.encode()).hexdigest()[:16]

    def _batch_submit_catalogue(self, rid, ids: list[str], what: list[str]):
        """Overnight Dublin Core suggestions and / or Khmer + English summaries for many items (v1.21)."""
        what = [w for w in ("metadata", "summary") if w in (what or [])]
        if not what:
            raise ValueError("what must list metadata and/or summary")
        cat = self.need_cat()
        todo, skipped, titles = [], [], {}
        for iid in ids:
            it = cat.get_item(iid)
            try:
                ai.refuse_private(it)
            except PermissionError as e:
                skipped.append({"id": iid, "title": it.get("title"), "reason": str(e)})
                continue
            text, basis = self._text_basis(it)
            if not text.strip():
                skipped.append({"id": iid, "title": it.get("title"), "reason": "Run OCR first — there is no text to read"})
                continue
            titles[iid] = it.get("title") or it.get("accession")
            for w in what:
                todo.append((it, w, basis, ai.text_request(f"{w}:{iid}", w, it, text)))
        if not todo:
            raise ValueError("nothing to send overnight — run OCR first (closed and restricted items are never sent)")
        chunks, cur, size = [], [], 0
        for t in todo:
            n = len(json.dumps(t[3]))
            if cur and (size + n > ai.BATCH_BYTES or len(cur) >= ai.BATCH_MAX):
                chunks.append(cur)
                cur, size = [], 0
            cur.append(t)
            size += n
        chunks.append(cur)
        jobs = []
        for ch in chunks:
            est = round(sum(ai.ESTIMATE[w] for _, w, *_ in ch) / 2, 2)
            res = ai.batch_submit("catalogue", [r for *_, r in ch], estimate=est)
            job = {"id": res["batch"], "task": "catalogue", "status": "pending", "model": res.get("model"),
                   "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "estimate": est,
                   "actor": (self.actor or {}).get("name"), "titles": {it["id"]: titles[it["id"]] for it, *_ in ch},
                   "pages": [], "entries": [{"key": r["key"], "item_id": it["id"], "kind": w, "basis": b} for it, w, b, r in ch]}
            self._batch_save(job)
            jobs.append(self._batch_view(job))
        for iid in titles:
            premis.record(cat, "ai", iid, f"AI {' + '.join(what)} sent overnight",
                          outcome_detail={"task": "catalogue", "what": what, "provider": "lexi", "batch": [j["id"] for j in jobs]})
        self.event("ai.batch", {"pending": sum(1 for j in self._batch_jobs() if j["status"] == "pending")})
        return {"jobs": jobs, "items": len(titles), "requests": len(todo), "pages": 0, "skipped": skipped,
                "estimate": round(sum(ai.ESTIMATE[w] for _, w, *_ in todo) / 2, 2)}

    def m_ai_batch_submit(self, rid, ids: list[str], task: str = "page_check", version: int | None = None,
                          what: list[str] | None = None):
        """Overnight AI at half the credits, results within 24 h: the page check of whole items
        (task page_check), or metadata suggestions and summaries for many items (task catalogue, v1.21)."""
        if task == "catalogue":
            return self._batch_submit_catalogue(rid, ids, what if what is not None else ["metadata", "summary"])
        if task != "page_check":
            raise ValueError("overnight jobs are page_check or catalogue")
        cat = self.need_cat()
        todo, skipped, titles = [], [], {}
        for iid in ids:
            it = cat.get_item(iid)
            try:
                ai.refuse_private(it)
                v = self._ocr_version(it, version)
            except (PermissionError, ValueError) as e:
                skipped.append({"id": iid, "title": it.get("title"), "reason": str(e)})
                continue
            titles[iid] = it.get("title") or it.get("accession")
            for p in v["pages"]:
                if p.get("ocr_text"):
                    todo.append((it, v, p))
        if not todo:
            raise ValueError("nothing to check overnight — run OCR first (closed and restricted items are never sent)")
        prog = self.progress_for(rid)
        chunks, cur, size = [], [], 0
        for i, (it, v, p) in enumerate(todo, 1):
            prog(i - 1, len(todo), f"Preparing page {p['seq']} of {it.get('accession')}")
            r = ai.page_request(f"{it['id']}:{p['id']}", p["ocr_text"], p.get("display_path") or p["path"])
            n = len(json.dumps(r))
            if cur and (size + n > ai.BATCH_BYTES or len(cur) >= ai.BATCH_MAX):
                chunks.append(cur)
                cur, size = [], 0
            cur.append((it, v, p, r))
            size += n
        chunks.append(cur)
        jobs = []
        for ch in chunks:
            est = round(len(ch) * ai.ESTIMATE["page_check"] / 2, 2)
            res = ai.batch_submit("page_check", [r for *_, r in ch], estimate=est)
            job = {"id": res["batch"], "task": "page_check", "status": "pending", "model": res.get("model"),
                   "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "estimate": est,
                   "actor": (self.actor or {}).get("name"), "titles": {it["id"]: titles[it["id"]] for it, *_ in ch},
                   "pages": [{"key": r["key"], "item_id": it["id"], "file_id": p["id"], "seq": p["seq"], "version": v["number"],
                              "machine": p["ocr_text"]} for it, v, p, r in ch]}
            self._batch_save(job)
            jobs.append(self._batch_view(job))
        prog(len(todo), len(todo), "Sent for the overnight check")
        for iid in titles:
            premis.record(cat, "ai", iid, f"AI page_check sent overnight ({sum(1 for it, *_ in todo if it['id'] == iid)} pages)",
                          outcome_detail={"task": "page_check", "provider": "lexi", "batch": [j["id"] for j in jobs]})
        self.event("ai.batch", {"pending": sum(1 for j in self._batch_jobs() if j["status"] == "pending")})
        return {"jobs": jobs, "pages": len(todo), "skipped": skipped,
                "estimate": round(len(todo) * ai.ESTIMATE["page_check"] / 2, 2)}

    def m_ai_batches(self, rid):
        return [self._batch_view(j) for j in reversed(self._batch_jobs())]

    def m_ai_batch_poll(self, rid):
        """Ask the AI service about pending overnight jobs; store results that are ready (the app calls this)."""
        changed = []
        for job in self._batch_jobs():
            if job["status"] != "pending":
                continue
            try:
                r = ai.batch_get(job["id"])
            except (ai.AiError, PermissionError) as e:
                job["last_error"] = str(e)
                self._batch_save(job)
                continue
            if r["status"] == "pending":
                continue
            job.update(status=r["status"], done=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                       credits_charged=r.get("credits_charged"), error=r.get("error"))
            if r["status"] == "done":
                by_key = {x["key"]: x for x in r.get("results", [])}
                for p in job["pages"]:
                    x = by_key.get(p["key"], {"error": "no answer"})
                    if x.get("error"):
                        p["error"] = x["error"]
                        continue
                    try:
                        d = ai._json_out(x.get("text", ""))
                    except (ai.AiError, ValueError):
                        p["error"] = "the AI returned no answer we could read"
                        continue
                    p.update(text=d.get("text", ""), changes=d.get("changes", []), confidence=d.get("confidence"),
                             unchanged=d.get("text", "").strip() == p["machine"].strip())
                for e in job.get("entries", []):
                    x = by_key.get(e["key"], {"error": "no answer"})
                    if x.get("error"):
                        e["error"] = x["error"]
                        continue
                    try:
                        d = ai._json_out(x.get("text", ""))
                    except (ai.AiError, ValueError):
                        e["error"] = "the AI returned no answer we could read"
                        continue
                    if e["kind"] == "metadata":
                        conf = d.pop("confidence", {}) if isinstance(d.get("confidence"), dict) else {}
                        e["data"] = {"suggestions": d, "confidence": conf}
                    else:
                        e["data"] = {"summary_km": d.get("summary_km", ""), "summary_en": d.get("summary_en", ""),
                                     "confidence": d.get("confidence")}
                for iid in {p["item_id"] for p in job["pages"] + job.get("entries", [])}:
                    n = sum(1 for p in job["pages"] if p["item_id"] == iid)
                    what = sorted({e["kind"] for e in job.get("entries", []) if e["item_id"] == iid})
                    premis.record(self.cat, "ai", iid,
                                  f"AI {'page_check' if n else ' + '.join(what)} overnight{f' ({n} pages)' if n else ''}: lexi {job.get('model')}",
                                  outcome_detail={"task": job["task"], "provider": "lexi", "model": job.get("model"),
                                                  "batch": job["id"], "credits": job.get("credits_charged")})
            self._batch_save(job)
            changed.append(self._batch_view(job))
        if changed:
            self.event("ai.batch", {"done": [c["id"] for c in changed],
                                    "pending": sum(1 for j in self._batch_jobs() if j["status"] == "pending")})
        return {"changed": changed, "pending": sum(1 for j in self._batch_jobs() if j["status"] == "pending")}

    def m_ai_batch_results(self, rid, id: str):
        """The newest overnight result for each page of an item, still matching the page's current text."""
        it = self.need_cat().get_item(id)
        current = {p["id"]: p.get("ocr_text") or "" for v in it["versions"] for p in v["pages"]}
        out, pending = {}, False
        _, basis = self._text_basis(it)
        newest: dict[str, dict] = {}
        for job in self._batch_jobs():
            for e in job.get("entries", []):
                if e["item_id"] != id:
                    continue
                if job["status"] == "pending":
                    pending = True
                elif job["status"] == "done" and "data" in e and not e.get("dismissed"):
                    newest[e["kind"]] = e["data"] | {"batch": job["id"], "done": job.get("done"), "stale": e["basis"] != basis}
            for p in job["pages"]:
                if p["item_id"] != id:
                    continue
                if job["status"] == "pending":
                    pending = True
                    continue
                if job["status"] != "done" or "text" not in p:
                    continue
                if current.get(p["file_id"], "").strip() != p["machine"].strip():
                    continue                    # the page was corrected or re-OCRed since: the suggestion is stale
                out[p["file_id"]] = {k: p.get(k) for k in ("seq", "text", "changes", "confidence", "unchanged", "machine")} | {
                    "batch": job["id"], "done": job.get("done")}
        return {"pages": out, "pending": pending, "metadata": newest.get("metadata"), "summary": newest.get("summary")}

    def m_ai_batch_dismiss(self, rid, id: str, kind: str):
        """The cataloguer has dealt with an overnight metadata / summary suggestion for an item (used or not)."""
        if kind not in ("metadata", "summary"):
            raise ValueError("kind must be metadata or summary")
        n = 0
        for job in self._batch_jobs():
            hit = [e for e in job.get("entries", []) if e["item_id"] == id and e["kind"] == kind and not e.get("dismissed")]
            for e in hit:
                e["dismissed"] = True
            if hit:
                self._batch_save(job)
                n += len(hit)
        self.event("ai.batch", {"dismissed": id})
        return {"dismissed": n}

    def m_ai_batch_review(self, rid):
        """Items with overnight metadata / summary suggestions waiting for a cataloguer (Queue screen)."""
        out: dict[str, dict] = {}
        for job in self._batch_jobs():
            if job["status"] != "done":
                continue
            for e in job.get("entries", []):
                if "data" in e and not e.get("dismissed"):
                    r = out.setdefault(e["item_id"], {"item_id": e["item_id"], "title": job.get("titles", {}).get(e["item_id"]),
                                                      "kinds": [], "done": job.get("done")})
                    if e["kind"] not in r["kinds"]:
                        r["kinds"].append(e["kind"])
                    if e["kind"] == "metadata" and e["data"]["suggestions"].get("title"):
                        r["suggested_title"] = e["data"]["suggestions"]["title"]
        return sorted(out.values(), key=lambda r: r.get("done") or "", reverse=True)

    def m_ai_batch_cancel(self, rid, id: str):
        job = next((j for j in self._batch_jobs() if j["id"] == id), None)
        if not job:
            raise ValueError("no such overnight job")
        if job["status"] == "pending":
            ai.batch_cancel(id)
            job.update(status="cancelled", done=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
            self._batch_save(job)
        return self._batch_view(job)

    def m_ai_credits(self, rid):
        from . import licence
        if not licence.has("ai") and ai.provider() == "lexi":
            return {"provider": "lexi", "counted": True, "pro": False}
        return dict(ai.credits(), pro=True)

    def m_scan_capture(self, rid, id: str, image_b64: str | None = None, path: str | None = None,
                       source: str = "camera", captured_at: str | None = None):
        """source: camera (webview USB frame) | phone | tethered — a hub station sends phone and tethered
        shots this way (v1.11), so they are graded exactly as on a desktop (phone = access, RAW = master)."""
        if source not in ("camera", "phone", "tethered"):
            raise ValueError("source: camera, phone or tethered")
        if captured_at is not None and not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:?\d\d)?", str(captured_at)):
            raise ValueError("captured_at must be an ISO time")
        return ops.capture(self.need_cat(), id, image_b64, path, source=source, captured_at=captured_at)

    # ---- item leases (v1.12): only a Lexi Hub has several stations; a desktop always holds its items
    def m_item_lease(self, rid, id: str, force: bool = False):
        return {"hub": False, "mine": True, "holder": None}

    def m_item_release(self, rid, id: str):
        return {"released": True}

    def m_item_leases(self, rid):
        return []

    # ---- capture agent (v1.11): a hub-connected station's own engine, no archive. It runs the phone
    # link and the tethered camera; every shot waits in the spool (file + .json note) until the desktop
    # app has sent it to the hub (src-tauri hub.rs forward_spool), so a dropped network loses nothing.
    def m_agent_start(self, rid, spool: str):
        p = Path(spool).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        self.agent_spool = p
        self.agent_info = getattr(self, "agent_info", {})
        return {"spool": str(p), "pending": self._agent_pending()}

    def _agent_pending(self) -> list[dict]:
        out = []
        for j in sorted(self.agent_spool.glob("*.json")):
            try:
                meta = json.loads(j.read_text())
            except ValueError:
                continue
            if (self.agent_spool / meta.get("file", "")).is_file():
                out.append(meta)
        return out

    def _agent_keep(self, src: Path, item_id: str | None, source: str, extra: dict | None = None) -> dict:
        import shutil
        import uuid

        if not getattr(self, "agent_spool", None):
            raise RuntimeError("capture agent not started")
        import time

        # time-ordered id: the spool is resent in the order the shots were taken (page order)
        sid = f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}"
        dest = self.agent_spool / f"{sid}{src.suffix.lower()}"
        shutil.move(str(src), dest)
        meta = {"id": sid, "file": dest.name, "path": str(dest), "item_id": item_id, "source": source,
                "created": now(), **(extra or {})}
        tmp = self.agent_spool / f"{sid}.json.tmp"
        tmp.write_text(json.dumps(meta))
        tmp.replace(self.agent_spool / f"{sid}.json")   # the note last: a file without one is never sent half-done
        return meta

    def _need_agent(self) -> Path:
        if self.cat is not None or not getattr(self, "agent_spool", None):
            raise RuntimeError("capture agent not started")
        return self.agent_spool

    def m_agent_keep_frame(self, rid, item_id: str, image_b64: str):
        """A USB-camera frame on a hub station (v1.19): into the spool like a phone shot, so it is
        sent to the hub now, or later when the hub is unreachable."""
        import base64
        import tempfile

        self._need_agent()
        m = re.match(r"data:image/(\w+);base64,(.*)", image_b64, re.S)
        ext, data = (("." + m.group(1).replace("jpeg", "jpg")), m.group(2)) if m else (".jpg", image_b64)
        if ext not in (".png", ".jpg", ".webp"):
            raise ValueError("camera frames are PNG or JPEG")
        with tempfile.TemporaryDirectory(prefix="lexi-frame-") as td:
            src = Path(td) / f"frame{ext}"
            src.write_bytes(base64.b64decode(data))
            return self._agent_keep(src, item_id, "camera", {"captured_at": now()})

    # provisional items (v1.19): started on a hub station while the hub was unreachable (capture-only
    # mode). They live in <spool>/provisional/<id>.json until the hub has created the real item
    # (hub_id written into the file by the desktop app); their shots wait in the spool with item_id = id.
    def _prov_dir(self) -> Path:
        d = self._need_agent() / "provisional"
        d.mkdir(exist_ok=True)
        return d

    def _prov_read(self, pid: str) -> dict:
        if not re.fullmatch(r"prov-[0-9a-f-]{20,60}", pid or ""):
            raise ValueError("not a provisional item id")
        p = self._prov_dir() / f"{pid}.json"
        if not p.is_file():
            raise KeyError(f"provisional item {pid} not found (already sent to the hub?)")
        return json.loads(p.read_text())

    def _prov_pages(self, pid: str) -> list[dict]:
        pages = []
        for meta in self._agent_pending():
            if meta.get("item_id") == pid and meta.get("purpose", "page") == "page":
                ext = Path(meta["path"]).suffix.lower()
                pages.append({"id": meta["id"], "seq": len(pages) + 1, "path": meta["path"],
                              "display_path": meta["path"] if ext in ops.BROWSER_EXT else None,
                              "width": None, "height": None, "ocr_text": None, "ocr_conf": None, "sha256": None,
                              "extra": {"source": meta.get("source"), "captured_at": meta.get("captured_at") or meta.get("created"),
                                        "waiting": True}})
        return pages

    def _prov_item(self, d: dict) -> dict:
        pages = self._prov_pages(d["id"])
        return {"id": d["id"], "accession": d.get("accession") or "", "type": d["type"], "title": d.get("title"),
                "collection": d.get("collection"), "status": "provisional", "provisional": True,
                "hub_id": d.get("hub_id"), "metadata": d.get("metadata") or {}, "missing": [],
                "created_at": d["created"], "updated_at": d["created"],
                "versions": [{"id": d["id"] + "-v1", "number": 1, "kind": "original", "label": "Original (waiting)",
                              "parent_version_id": None, "params": {}, "created_at": d["created"],
                              "pages": pages, "derivatives": []}]}

    def m_agent_provisional_create(self, rid, type: str, title: str | None = None, metadata: dict | None = None,
                                   collection: str | None = None):
        import time
        import uuid

        from .catalog import ITEM_TYPES
        if type not in ITEM_TYPES:
            raise ValueError(f"type must be one of {ITEM_TYPES}")
        pid = f"prov-{time.time_ns():020d}-{uuid.uuid4().hex[:8]}"
        md = dict(metadata or {})
        if title:
            md.setdefault("title", title)
        d = {"id": pid, "type": type, "title": title, "collection": collection, "metadata": md,
             "created": now(), "hub_id": None}
        tmp = self._prov_dir() / f"{pid}.json.tmp"
        tmp.write_text(json.dumps(d, ensure_ascii=False))
        tmp.replace(self._prov_dir() / f"{pid}.json")
        return self._prov_item(d)

    def m_agent_provisional_get(self, rid, id: str):
        return self._prov_item(self._prov_read(id))

    def m_agent_provisional_list(self, rid):
        out = []
        for p in sorted(self._prov_dir().glob("prov-*.json")):
            try:
                d = json.loads(p.read_text())
            except ValueError:
                continue
            it = self._prov_item(d)
            pages = it["versions"][0]["pages"]
            if d.get("hub_id") and not pages:
                p.unlink()   # on the hub and every shot sent: nothing left to keep here
                continue
            out.append({k: it[k] for k in ("id", "type", "title", "status", "hub_id", "created_at")}
                       | {"page_count": len(pages), "cover_path": pages[0]["display_path"] if pages else None})
        return out

    def m_agent_provisional_update(self, rid, id: str, title: str | None = None, metadata: dict | None = None):
        d = self._prov_read(id)
        if title is not None:
            d["title"] = title
            d.setdefault("metadata", {})["title"] = title
        if metadata:
            d.setdefault("metadata", {}).update({k: v for k, v in metadata.items() if v not in (None, "")})
        p = self._prov_dir() / f"{id}.json"
        p.with_suffix(".json.tmp").write_text(json.dumps(d, ensure_ascii=False))
        p.with_suffix(".json.tmp").replace(p)
        return self._prov_item(d)

    def m_agent_tether_shoot(self, rid, item_id: str | None = None, purpose: str = "page"):
        """One tethered shot into the spool (the RAW when the camera saved one). purpose: page | target."""
        import tempfile

        from . import tether
        with tempfile.TemporaryDirectory(prefix="lexi-tether-") as td:
            files = tether.shoot(Path(td))
            if not files:
                raise RuntimeError("the camera took the picture but sent no file — check the camera's capture target (card vs. memory)")
            raw = [f for f in files if f.suffix.lower() in ops.RAW_EXT]
            pick = raw[0] if raw else files[0]
            names = [f.name for f in files]
            return self._agent_keep(pick, item_id, "tethered", {"purpose": purpose, "files_from_camera": names,
                                                               "kept": pick.name})

    def m_scan_detect(self, rid, image_b64: str | None = None, path: str | None = None):
        return ops.detect(image_b64, path)

    def m_enhance_preview(self, rid, path: str, profile: str, options: dict | None = None):
        return ops.preview_enhance(path, profile, options)

    def m_enhance_run(self, rid, id: str, profile: str | None = None, options: dict | None = None,
                      from_version: int = 1, pages: list[int] | None = None, format: str = "jpg"):
        return ops.enhance_item(self.need_cat(), id, profile, options, from_version, pages, format,
                                self.progress_for(rid))

    def m_ocr_run(self, rid, id: str, version: int | None = None, langs: str = "khm+eng", psm: int = 3):
        return ops.ocr_item(self.need_cat(), id, version, langs, psm, self.progress_for(rid))

    def m_ocr_models(self, rid):
        return ocrmodels.models()

    def m_ocr_install_model(self, rid, lang: str, variant: str = "best", url: str | None = None):
        return ocrmodels.install(lang, variant, url, self.progress_for(rid))

    def m_ocr_remove_model(self, rid, lang: str):
        return ocrmodels.remove(lang)

    def m_object_backends(self, rid):
        if not FEATURES["3d"]:
            return {"apple": False, "colmap": False, "preview": False, "auto": None, "edition": "core"}
        from . import photogrammetry
        return photogrammetry.backends()

    def m_object_coverage(self, rid, id: str):
        return ops.object_coverage(self.need_cat(), id, self.progress_for(rid))

    def m_object_reconstruct(self, rid, id: str, backend: str = "auto", quality: str = "medium"):
        return ops.object_reconstruct(self.need_cat(), id, backend, quality, self.progress_for(rid))

    def m_object_clean(self, rid, id: str, options: dict | None = None, from_version: int | None = None):
        return ops.clean_model(self.need_cat(), id, options, from_version, self.progress_for(rid))

    def m_pdf_build(self, rid, id: str, version: int | None = None):
        return ops.build_pdf(self.need_cat(), id, version)

    def m_image_thumb(self, rid, path: str, max_side: int = 480):
        return {"data_url": ops.thumbnail_b64(path, max_side)}

    def m_export_validate(self, rid, ids: list[str]):
        return export.validate(self.need_cat(), ids)

    def m_export_run(self, rid, ids: list[str], dest_dir: str | None = None, version: str = "latest",
                     include_masters: bool = False, include_images: bool = True, include_pdf: bool = True,
                     include_text: bool = True, skip_invalid: bool = True, pdfa: bool = False, prefer_ai: bool = False,
                     formats: list[str] | None = None, org_code: str = "LexiCore", base_url: str | None = None,
                     records_only: bool = False, iiif_tiles: str = "auto"):
        from . import licence
        limited = None
        if not licence.has("library_formats"):
            # Free: the eLibrary package with Dublin Core + METS always works; MARC/BIBFRAME and deep-zoom tiles are Pro
            asked = formats or ["dc", "mets", "marc", "bibframe"]
            formats = [f for f in asked if f in ("dc", "mets")] or ["dc", "mets"]
            limited = sorted(set(asked) - set(formats)) + (["iiif_tiles"] if iiif_tiles != "none" else [])
            iiif_tiles = "none"
        res = export.export_batch(self.need_cat(), ids, dest_dir, version, include_masters, include_images,
                                  include_pdf, include_text, skip_invalid, self.progress_for(rid), pdfa, prefer_ai,
                                  formats, org_code, base_url, records_only,
                                  iiif_tiles=iiif_tiles if iiif_tiles in ("auto", "all", "none") else "auto")
        if limited:
            res["pro_only_skipped"] = limited
        return res

    def m_records_preview(self, rid, id: str, format: str = "marc", org_code: str = "LexiCore", base_url: str | None = None):
        return export.record_preview(self.need_cat(), id, format, org_code, base_url)

    def m_records_export(self, rid, ids: list[str], dest: str, format: str = "mrc", org_code: str = "LexiCore",
                         base_url: str | None = None):
        return export.records_file(self.need_cat(), ids, dest, format, org_code, base_url)

    def m_ai_status(self, rid):
        from . import restore
        return restore.status()

    def m_ai_install(self, rid, url: str | None = None):
        from . import restore
        return restore.install(url, self.progress_for(rid))

    def m_ai_restore(self, rid, id: str, from_version: int | None = None, out_scale: int = 2, clean_first: bool = True):
        return ops.ai_restore_item(self.need_cat(), id, from_version, out_scale, clean_first, self.progress_for(rid))

    def m_ocr_correct(self, rid, id: str, file_id: str, text: str):
        return ops.correct_ocr(self.need_cat(), id, file_id, text)

    def m_export_push(self, rid, zip: str, url: str, token: str, dry_run: bool = False):
        res = export.push(zip, url, token, dry_run, self.progress_for(rid))
        if not dry_run and self.cat:
            with self.cat.conn() as c:
                ids = {r["accession"]: r["id"] for r in c.execute("SELECT id, accession FROM items")}
            for it in (res.get("report") or {}).get("items", []):
                if it["accession"] in ids:
                    premis.record(self.cat, premis.DISSEMINATION, ids[it["accession"]],
                                  f"pushed to eLibrary {url} (batch {res.get('batch_id')}): {it['status']}",
                                  "failure" if it["status"] == "failed" else "success", it.get("error"))
            from . import qc
            qc.mark_published(self.cat, [ids[i["accession"]] for i in (res.get("report") or {}).get("items", [])
                                         if i["accession"] in ids and i["status"] != "failed"])
        return res

    # phone
    def m_phone_start(self, rid, id: str | None = None, port: int = 8790, profile: str = "book",
                      title: str | None = None, pages: int | None = None):
        agent = self.cat is None and getattr(self, "agent_spool", None) is not None
        cat = None if agent else self.need_cat()
        if self.phone:
            self.phone.stop()
        self.phone_profile = profile
        if agent:
            self.agent_info = {**getattr(self, "agent_info", {}), id: {"title": title, "pages": pages or 0}}

        def on_capture(path: Path, s: PhoneSession) -> dict:
            if agent:   # hub station: into the spool; the desktop app sends it to the hub
                meta = self._agent_keep(Path(path), s.item_id, "phone", {"seq": s.count})
                self.event("agent.capture", {**meta, "thumb": ops.thumbnail_b64(meta["path"], 360)})
                return {"seq": s.count}
            if s.item_id:
                res = ops.capture(cat, s.item_id, path=str(path), source="phone")
                data = {"item_id": s.item_id, **res}
            else:
                data = {"item_id": None, "seq": s.count, "path": str(path)}
            data["thumb"] = ops.thumbnail_b64(data["path"], 360)
            self.event("phone.capture", data)
            return {"seq": data["seq"]}

        seen_ev = [0.0]

        def seen(live: bool) -> None:
            """A phone has the page open: tell the desktop (throttled), so it can say "Phone connected"."""
            if time.time() - seen_ev[0] > 3:
                seen_ev[0] = time.time()
                self.event("phone.seen", {"at": seen_ev[0], "live": live})

        def info(s: PhoneSession) -> dict:
            seen(False)
            title, pages = "Inbox", s.count
            if agent:
                i = self.agent_info.get(s.item_id) or {}
                return {"title": i.get("title") or "Inbox", "pages": (i.get("pages") or 0) + s.count,
                        "profile": self.phone_profile, "desktop": os.environ.get("COMPUTERNAME") or os.uname().nodename}
            if s.item_id:
                it = cat.get_item(s.item_id)
                title, pages = it["title"] or it["accession"], len(it["versions"][0]["pages"])
            return {"title": title, "pages": pages, "profile": self.phone_profile,
                    "desktop": os.environ.get("COMPUTERNAME") or os.uname().nodename}

        last_ev = [0.0]

        def on_preview(jpeg: bytes) -> dict:
            """Live mode: the phone sends a small frame ~2×/s → page outline + sharpness; the desktop
            Scan screen gets the same frame (throttled) so staff can watch the phone's view."""
            import base64 as _b64
            seen(True)
            d = ops.detect(_b64.b64encode(jpeg).decode())
            if time.time() - last_ev[0] > 0.4:
                last_ev[0] = time.time()
                self.event("phone.preview", {"frame": "data:image/jpeg;base64," + _b64.b64encode(jpeg).decode(),
                                             "corners": d["corners"], "blurry": d["blurry"]})
            return {k: d[k] for k in ("corners", "blurry", "sharpness", "brightness")}

        inbox = (self.agent_spool / "inbox") if agent else (cat.root / "inbox")
        try:
            self.phone = PhoneSession(inbox, on_capture, info, port, id, on_preview)
        except OSError:
            self.phone = PhoneSession(inbox, on_capture, info, 0, id, on_preview)  # port busy: any free port
        return self.phone.describe()

    def m_phone_bind(self, rid, id: str | None, profile: str | None = None, title: str | None = None,
                     pages: int | None = None):
        if not self.phone:
            raise RuntimeError("phone session not started")
        if self.cat is None and getattr(self, "agent_spool", None) is not None:
            self.agent_info = {**getattr(self, "agent_info", {}), id: {"title": title, "pages": pages or 0}}
        self.phone.item_id = id
        if profile:
            self.phone_profile = profile
        return self.phone.describe()

    def m_phone_stop(self, rid):
        if self.phone:
            self.phone.stop()
            self.phone = None
        return {"stopped": True}


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if argv and argv[0] == "serve":
        # Force UTF-8 on Windows consoles/pipes
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
        Engine().serve()
    elif argv and argv[0] == "--version":
        print(__version__)
    elif argv and argv[0] == "hub":
        from . import hub

        hub.main(argv[1:])
    elif argv and argv[0] == "migrate-catalog" and len(argv) == 3:
        # hub phase 4, run on the hub: lexi-engine migrate-catalog <archive folder> <postgresql://…>
        from . import db
        from .catalog import SCHEMA

        root = Path(argv[1]).expanduser().resolve()
        res = db.migrate_sqlite_to_postgres(root, argv[2], SCHEMA,
                                            progress=lambda d, t, m: print(f"  {d + 1}/{t} {m}", file=sys.stderr))
        os.environ.setdefault("LEXI_DB_URL", argv[2])
        premis.record(Catalog(root), "migration", None, f"catalogue moved from SQLite to PostgreSQL schema "
                      f"{res['schema']} (command line)")
        print(json.dumps(res, indent=1))
    else:
        print("usage: lexi-engine serve | --version | hub --root <archive> … | migrate-catalog <archive> <postgresql-url>",
              file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()

"""Lexi Hub — one archive served to several scan stations over HTTPS (multi-station phase 1).

    lexi-engine hub --root /srv/lexi/archive --name 10.10.0.5 [--name hub.mot.lan] [--port 8443]
    lexi-engine hub --root /srv/lexi/archive --pair "Scan PC 1"      # print a pairing code, then exit
    lexi-engine hub --root /srv/lexi/archive --signin it@ministry.gov.kh   # Pro by subscription (all its PCs)

The hub runs the same engine (and the same catalogue: SQLite, or PostgreSQL — db.py) as the desktop
app, behind HTTPS. A station is paired once with a **pairing code**:

    lexihub:https://10.10.0.5:8443#<station token>.<first 16 hex of the hub CA's SHA-256>

The station fetches the hub's CA, checks its fingerprint against the code, and from then on trusts
only that CA (certificate pinning) — no warning to click through, no CA to install in Windows.
The hub's certificate comes from its own name-constrained CA (localca: private IPs, *.local, *.lan),
or from the organisation (--cert/--key) for any other name.

HTTP API (every call but /hub/info and /hub/ca.pem needs a credential):

    GET  /hub/info                      version, CA fingerprint (public)
    GET  /hub/ca.pem                    the hub CA (public; the station checks its fingerprint)
    POST /hub/session                   Authorization: Station <token>  → {session, station}
    POST /rpc                           Authorization: Bearer <session> {method, params} → {result}|{error}
    GET  /events?last=N                 Server-Sent Events with ids; reconnect resumes after N / Last-Event-ID
    PUT  /upload?name=page.jpg          body = the file, X-Sha256 = its hash → {"ref": "upload:<id>/<name>"}
    GET  /file?path=…                   a file inside the archive (images, exported packages); ETag + 304
    GET  /file?path=…&w=360             a JPEG preview (160/360/720/1200 px), made once, kept outside the archive
    GET  /updates/<app>/latest.json     Authorization: Station <token> — app updates for stations without
                                        internet (update_mirror.py), and the files it points to

Sessions: each station connection has its own session, so its own logged-in operator; PREMIS
records the station with the software ("Lexi Digital Scan 1.10.0 @ Scan PC 1").

Paths: a station never names a file on the hub's disk. Inputs are upload refs (or files inside the
archive); outputs (export packages, MARC files, labels, EAD) always go to the archive's exports/
folder and are fetched with /file. Station hardware (phone link, tethered camera) is refused here:
it stays on the station (phase 1b).
"""
from __future__ import annotations

import argparse
import collections
import contextvars
import datetime as dt
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import ssl
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.parse
from urllib.parse import parse_qs, urlparse

from . import __version__, localca
from .server import SESSION, Engine
from .storage_backends import secrets_path

# station-supplied file paths: method → params that are INPUT files (upload refs or archive files)
INPUT = {"item.add_files": ["files"], "scan.capture": ["path"], "scan.detect": ["path"], "enhance.preview": ["path"],
         "image.thumb": ["path"], "session.target": ["path"], "export.push": ["zip"],
         "licence.install": ["path"]}
# outputs the hub always writes into <archive>/exports/ (a directory, or a file name kept from the request)
OUTPUT_DIR = {"export.run": "dest_dir", "storage.dip": "dest_dir"}
OUTPUT_FILE = {"records.export": "dest", "labels.pdf": "dest", "ead.export": "dest", "stats.export": "dest"}
REFUSED = {
    **{m: "the phone link runs on the scan station, not on the hub" for m in ("phone.start", "phone.bind", "phone.stop")},
    **{m: "the tethered camera is connected to the scan station, not to the hub"
       for m in ("tether.status", "tether.capture", "tether.frame", "tether.target")},
    **{m: "the capture agent runs on the scan station, not on the hub" for m in ("agent.start", "agent.tether_shoot", "agent.keep_frame",
                                                                             "agent.provisional_create", "agent.provisional_get",
                                                                             "agent.provisional_list", "agent.provisional_update")},
    "catalog.migrate": "run lexi-engine migrate-catalog on the hub machine",
    "storage.recover": "restore drills run on the hub machine (lexi-engine on the hub), not from a station",
    "shutdown": "a station cannot stop the hub",
    "debug.crash": "not on the hub",
}
SESSION_IDLE = 12 * 3600
# item leases (phase 2): a station editing an item holds its lease; it lapses LEASE_TTL s after the
# last heartbeat (the app renews every 30 s while the item is open)
LEASE_TTL = int(os.environ.get("LEXI_LEASE_TTL", "300"))
# methods that change an item → the param naming it (or them). Refused while ANOTHER station holds it.
WRITES = {m: "id" for m in (
    "metadata.set", "item.add_files", "scan.capture", "enhance.run", "ocr.run", "ocr.correct", "pdf.build",
    "item.reorder", "item.discard_page", "item.delete", "access.redact", "fingers.remove", "object.clean", "object.reconstruct",
    "ai.restore", "qc.submit", "qc.approve", "qc.reject", "qc.reopen", "qc.set_expected", "storage.repair")}
WRITES.update({"unit.assign": "ids", "jobs.enqueue": "ids"})
UPLOAD_KEEP_DAYS = 7
# previews for stations (GET /file?…&w=): the sizes the screens use, and what can be previewed
THUMB_SIDES = ("160", "360", "720", "1200")
THUMB_EXT = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".heic", ".heif", ".dng", ".cr2", ".cr3",
             ".nef", ".arw", ".raf", ".orf", ".rw2", ".pef"}


def thumbs_dir() -> Path:
    """Previews made by the hub: outside the archive (never replicated); LEXI_HUB_THUMBS_DIR to move it."""
    if os.environ.get("LEXI_HUB_THUMBS_DIR"):
        return Path(os.environ["LEXI_HUB_THUMBS_DIR"])
    return secrets_path().parent / "hub-thumbs"


THUMBS_MB = int(os.environ.get("LEXI_HUB_THUMBS_MB", "2000"))
_thumb_prune = {"at": 0.0, "lock": threading.Lock()}


def prune_thumbs(limit_mb: int | None = None, force: bool = False) -> dict:
    """Keep the hub's previews under LEXI_HUB_THUMBS_MB: the ones served longest ago go first
    (each serve touches the file). They are only a cache, remade on demand."""
    limit = (THUMBS_MB if limit_mb is None else limit_mb) * 1024 * 1024
    with _thumb_prune["lock"]:
        if not force and time.time() - _thumb_prune["at"] < 600:
            return {"skipped": True}
        _thumb_prune["at"] = time.time()
        files = []
        for f in thumbs_dir().glob("*/*.jpg"):
            try:
                st = f.stat()
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, f))
        total = sum(sz for _, sz, _ in files)
        removed = 0
        for _, sz, f in sorted(files):
            if total <= limit:
                break
            try:
                f.unlink()
                total -= sz
                removed += 1
            except OSError:
                pass
        return {"files": len(files) - removed, "bytes": total, "removed": removed}
_UPLOAD_REF = re.compile(r"^upload:([0-9a-f]{32})/([^/\\]{1,200})$")


class HubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ stations (pairing)

def _stations_path() -> Path:
    return secrets_path().parent / "hub-stations.json"


def _load_stations() -> dict:
    p = _stations_path()
    return json.loads(p.read_text()) if p.exists() else {"stations": {}}


def _save_stations(data: dict) -> None:
    p = _stations_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def ca_fingerprint() -> str:
    return hashlib.sha256(localca.ensure_ca()["der"]).hexdigest()


def pair(name: str, base_url: str, ca_fp: str | None = None) -> dict:
    """Register a station; the token is shown once (only its SHA-256 is kept)."""
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise ValueError("give the station a name (up to 60 characters), e.g. “Scan PC 1”")
    from . import licence
    licence.need("hub")
    data = _load_stations()
    active = sum(1 for s in data["stations"].values() if not s.get("revoked"))
    pcs = licence.status()["pcs"]
    if active >= pcs:
        raise ValueError(f"the licence covers {pcs} PCs and {active} are paired — revoke one, or extend the licence")
    if any(s["name"].lower() == name.lower() and not s.get("revoked") for s in data["stations"].values()):
        raise ValueError(f"a station called “{name}” is already paired — revoke it first, or choose another name")
    token = secrets.token_urlsafe(24)
    sid = uuid.uuid4().hex[:12]
    data["stations"][sid] = {"name": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                             "created": _now(), "last_seen": None, "revoked": None}
    _save_stations(data)
    fp = (ca_fp or ca_fingerprint())[:16]
    return {"id": sid, "name": name, "pairing": f"lexihub:{base_url.rstrip('/')}#{token}.{fp}"}


def stations() -> list[dict]:
    return [{"id": k, **{x: v[x] for x in ("name", "created", "last_seen", "revoked")}}
            for k, v in sorted(_load_stations()["stations"].items(), key=lambda kv: kv[1]["created"])]


def revoke(sid: str) -> dict:
    data = _load_stations()
    if sid not in data["stations"]:
        raise ValueError("no such station")
    data["stations"][sid]["revoked"] = _now()
    _save_stations(data)
    return {"id": sid, "revoked": data["stations"][sid]["revoked"]}


def _station_for(token: str) -> tuple[str, dict] | None:
    h = hashlib.sha256(token.encode()).hexdigest()
    for sid, s in _load_stations()["stations"].items():
        if hmac.compare_digest(s["token_sha256"], h) and not s.get("revoked"):
            return sid, s
    return None


# ------------------------------------------------------------------ the engine, per session

class HubEngine(Engine):
    def __init__(self, root: Path, base_url: str):
        super().__init__(out=None)
        self.root = root
        self.base_url = base_url
        self.sessions: dict[str, dict] = {}
        self.slock = threading.Lock()
        self.waiters: dict = {}
        self.wlock = threading.Lock()
        self.counter = 0
        self.events: collections.deque = collections.deque(maxlen=5000)
        self.ev_seq = 0
        self.ev_cond = threading.Condition()
        self.leases: dict[str, dict] = {}
        self.llock = threading.Lock()

    # ---- output: replies to waiting HTTP threads, events into a numbered ring for SSE
    def emit(self, obj: dict) -> None:
        if "event" in obj:
            with self.ev_cond:
                self.ev_seq += 1
                self.events.append((self.ev_seq, obj))
                self.ev_cond.notify_all()
            return
        with self.wlock:
            w = self.waiters.get(obj.get("id"))
        if w:
            w["msg"] = obj
            w["ev"].set()

    # ---- sessions
    def new_session(self, station_id: str, station: dict) -> str:
        tok = secrets.token_urlsafe(32)
        with self.slock:
            self._expire()
            self.sessions[tok] = {"actor": None, "station": station["name"], "station_id": station_id,
                                  "created": time.time(), "last": time.time(),
                                  "sid": hashlib.sha256(tok.encode()).hexdigest()[:16]}
        data = _load_stations()
        if station_id in data["stations"]:
            data["stations"][station_id]["last_seen"] = _now()
            _save_stations(data)
        return tok

    def session(self, tok: str | None) -> dict:
        with self.slock:
            s = self.sessions.get(tok or "")
            if not s or time.time() - s["last"] > SESSION_IDLE:
                raise HubError(401, "session expired — connect again")
            if not _station_alive(s["station_id"]):
                self.sessions.pop(tok, None)
                raise HubError(401, "this station's pairing was revoked")
            s["last"] = time.time()
            return s

    def _expire(self):
        dead = [t for t, s in self.sessions.items() if time.time() - s["last"] > SESSION_IDLE]
        for t in dead:
            self.sessions.pop(t, None)

    # ---- the RPC, inside the station's session
    # Without a Pro licence with Lexi Hub (never licensed, or lapsed past the grace period) the hub keeps
    # SERVING the archive read-only: stations can look, log in, export and recover — nothing is locked away.
    HUB_FREE_WRITES = {"session.login", "session.logout", "export.run", "export.push", "item.lease",
                       "item.release", "storage.recover", "licence.install", "licence.remove",
                       "account.signin", "account.signout"}

    def licence_check(self, method: str) -> None:
        from . import auth, licence
        if method in auth.REQUIRED and method not in self.HUB_FREE_WRITES and not licence.has("hub"):
            raise HubError(402, "this Lexi Hub has no valid Pro licence — stations can view and export, "
                                "changes wait until the licence is renewed (hub admin: Settings → Licence)")

    def rpc(self, method: str, params: dict, sess: dict) -> dict:
        with self.wlock:
            self.counter += 1
            rid = self.counter
            w = {"ev": threading.Event(), "msg": None}
            self.waiters[rid] = w
        try:
            params = self.police(method, dict(params or {}))
            self.licence_check(method)
            self.lease_check(method, params, sess)
        except HubError as e:
            with self.wlock:
                self.waiters.pop(rid, None)
            return {"id": rid, "error": {"message": str(e), "type": "PermissionError"}}

        def run():
            SESSION.set(sess)
            self.handle({"id": rid, "method": method, "params": params})

        contextvars.copy_context().run(run)
        w["ev"].wait()
        with self.wlock:
            self.waiters.pop(rid, None)
        return w["msg"]

    def police(self, method: str, p: dict) -> dict:
        if method in REFUSED:
            raise HubError(403, REFUSED[method])
        for name in INPUT.get(method, ()):
            if p.get(name) is None:
                continue
            if isinstance(p[name], list):
                p[name] = [self._input(method, x) for x in p[name]]
            else:
                p[name] = self._input(method, p[name])
        if method in OUTPUT_DIR:
            p[OUTPUT_DIR[method]] = str(self.exports())
        if method in OUTPUT_FILE and p.get(OUTPUT_FILE[method]):
            base = re.sub(r"[^\w.\- ]", "_", Path(str(p[OUTPUT_FILE[method]]).replace("\\", "/")).name)[:120] or "export"
            p[OUTPUT_FILE[method]] = str(self.exports() / base)
        return p

    # ---- item leases (phase 2)
    def _live(self, lease: dict) -> bool:
        with self.slock:
            alive = any(s.get("sid") == lease["sid"] for s in self.sessions.values())
        return alive and time.time() - lease["last"] <= LEASE_TTL

    @staticmethod
    def _view(lease: dict) -> dict:
        iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(microsecond=0).isoformat()
        return {"station": lease["station"], "operator": lease["operator"], "since": iso(lease["since"]),
                "last": iso(lease["last"])}

    def _mine(self, lease: dict, sess: dict) -> bool:
        # the same PC counts as the holder (an app restart opens a new session on the same station)
        return lease["sid"] == sess.get("sid") or lease["station_id"] == sess.get("station_id")

    def lease_check(self, method: str, params: dict, sess: dict) -> None:
        key = WRITES.get(method)
        if not key or params.get(key) is None:
            return
        ids = params[key] if isinstance(params[key], list) else [params[key]]
        with self.llock:
            for i in ids:
                lease = self.leases.get(str(i))
                if lease and not self._mine(lease, sess) and self._live(lease):
                    who = lease["station"] + (f" by {lease['operator']}" if lease["operator"] else "")
                    raise HubError(409, f"this item is being edited at {who} — you can look at it, "
                                        f"but changes wait until they close it (or take it over)")

    def m_item_lease(self, rid, id: str, force: bool = False):
        """Take or renew this station's lease on an item (heartbeat). Another live holder → mine=false,
        unless force (the two-step “Take over”)."""
        sess = SESSION.get() or {}
        actor = sess.get("actor") or {}
        now_ = time.time()
        taken = None
        with self.llock:
            lease = self.leases.get(id)
            if lease and not self._mine(lease, sess) and self._live(lease):
                if not force:
                    return {"hub": True, "mine": False, "holder": self._view(lease)}
                taken = self._view(lease)
            since = lease["since"] if lease and self._mine(lease, sess) and self._live(lease) else now_
            new = {"sid": sess.get("sid"), "station_id": sess.get("station_id"), "station": sess.get("station"),
                   "operator": actor.get("name"), "since": since, "last": now_}
            changed = not lease or lease["sid"] != new["sid"] or lease["operator"] != new["operator"] or since == now_
            self.leases[id] = new
        if taken:
            print(f"lease on item {id} taken over by {new['station']} ({new['operator']}) from "
                  f"{taken['station']} ({taken['operator']})", flush=True)
        if changed:
            self.event("lease.update", {"item_id": id, "holder": self._view(new)})
        return {"hub": True, "mine": True, "holder": self._view(new), **({"taken_over_from": taken} if taken else {})}

    def m_item_release(self, rid, id: str):
        sess = SESSION.get() or {}
        with self.llock:
            lease = self.leases.get(id)
            if not lease or not self._mine(lease, sess):
                return {"released": False}
            self.leases.pop(id, None)
        self.event("lease.update", {"item_id": id, "holder": None})
        return {"released": True}

    def m_item_leases(self, rid):
        """Who is working on what: every live lease."""
        sess = SESSION.get() or {}
        with self.llock:
            for k in [k for k, v in self.leases.items() if not self._live(v)]:
                self.leases.pop(k, None)
            return [{"item_id": k, "mine": self._mine(v, sess), **self._view(v)} for k, v in self.leases.items()]

    def exports(self) -> Path:
        d = self.root / "exports"
        d.mkdir(exist_ok=True)
        return d

    def uploads(self) -> Path:
        d = self.root / "inbox" / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _input(self, method: str, v) -> str:
        v = str(v)
        m = _UPLOAD_REF.match(v)
        if m:
            p = self.uploads() / m.group(1) / m.group(2)
            if not p.is_file():
                raise HubError(404, f"upload {m.group(1)[:8]}… is not on the hub (expired?) — send the file again")
            return str(p)
        p = Path(v).resolve()
        allowed = self.exports() if method == "export.push" else self.root
        if allowed != p and allowed not in p.parents:
            raise HubError(403, "a station can only use files it uploaded or files inside the archive")
        return str(p)

    # ---- methods that behave differently on the hub
    def m_archive_open(self, rid, root: str | None = None, fixity_days: int = 30, force: bool = False):
        """Stations do not open folders: the hub serves its one archive."""
        s = SESSION.get() or {}
        return {"root": str(self.cat.root), "hub": True, "station": s.get("station"), "jobs_recovered": 0}

    def m_session_login(self, rid, id: str, pin: str):
        actor = super().m_session_login(rid, id, pin)
        self.actor = {**actor, "station": (SESSION.get() or {}).get("station")}
        return self.actor

    def m_hub_info(self, rid):
        s = SESSION.get() or {}
        return {"hub": True, "version": __version__, "station": s.get("station"), "url": self.base_url,
                "archive": str(self.cat.root) if self.cat else None, **(self.cat.db.describe() if self.cat else {})}

    def m_hub_updates(self, rid):
        from . import update_mirror
        return update_mirror.status()

    def m_hub_updates_sync(self, rid):
        from . import update_mirror
        update_mirror.sync()
        return update_mirror.status()

    def m_hub_stations(self, rid):
        return stations()

    def m_hub_pair(self, rid, name: str):
        return pair(name, self.base_url)

    def m_hub_revoke(self, rid, id: str):
        with self.slock:
            for t in [t for t, s in self.sessions.items() if s["station_id"] == id]:
                self.sessions.pop(t, None)
        return revoke(id)

    # ---- uploads
    def receive(self, rfile, length: int, name: str, sha: str, limit: int) -> dict:
        name = re.sub(r"[^\w.\- ]", "_", Path(name.replace("\\", "/")).name)[:200]
        if not name or name.startswith("."):
            raise HubError(400, "give the file name (?name=page.jpg)")
        if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
            raise HubError(400, "X-Sha256 (the file's SHA-256, hex) is required")
        if length > limit:
            raise HubError(413, f"file too large for this hub ({length >> 20} MB > {limit >> 20} MB)")
        uid = uuid.uuid4().hex
        d = self.uploads() / uid
        d.mkdir()
        tmp, h, left = d / (name + ".part"), hashlib.sha256(), length
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    b = rfile.read(min(1 << 20, left))
                    if not b:
                        raise HubError(400, "the upload was cut off — send it again")
                    h.update(b)
                    f.write(b)
                    left -= len(b)
            if h.hexdigest() != sha:
                raise HubError(422, "checksum mismatch: the file changed on the way — send it again")
            tmp.replace(d / name)
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        return {"ref": f"upload:{uid}/{name}", "sha256": sha, "bytes": length}

    def clean_uploads(self) -> int:
        cutoff, n = time.time() - UPLOAD_KEEP_DAYS * 86400, 0
        for d in self.uploads().iterdir():
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        return n


def _station_alive(sid: str) -> bool:
    s = _load_stations()["stations"].get(sid)
    return bool(s and not s.get("revoked"))


# ------------------------------------------------------------------ HTTP

def make_handler(eng: HubEngine, root: Path, ca_pem: bytes, ca_fp: str, cors: str | None, max_upload: int):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):
            pass

        def _cors(self):
            if cors:
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Access-Control-Allow-Headers", "authorization, content-type, x-sha256, last-event-id")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")

        def _send(self, status: int, body: bytes, ctype: str = "application/json"):
            self.send_response(status)
            self._cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj):
            self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode())

        def _fail(self, e: HubError):
            if self.headers.get("Content-Length") and self.command in ("POST", "PUT"):
                self.close_connection = True   # unread body: don't reuse the connection
            self._json(e.status, {"error": {"message": str(e)}})

        def _auth(self, kind: str) -> str | None:
            a = self.headers.get("Authorization", "")
            if a.startswith(kind + " "):
                return a[len(kind) + 1:].strip()
            if kind == "Bearer":
                return (parse_qs(urlparse(self.path).query).get("s") or [None])[0]
            return None

        def _sess(self) -> dict:
            return eng.session(self._auth("Bearer"))

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            try:
                if u.path == "/hub/info":
                    return self._json(200, {"hub": True, "version": __version__, "ca_sha256": ca_fp})
                if u.path == "/hub/ca.pem":
                    return self._send(200, ca_pem, "application/x-pem-file")
                if u.path == "/file":
                    self._sess()
                    p = Path((parse_qs(u.query).get("path") or [""])[0]).resolve()
                    if root not in p.parents or not p.is_file():
                        raise HubError(403, "not a file inside the archive")
                    w = (parse_qs(u.query).get("w") or [""])[0]
                    if w:
                        return self._thumb(p, w)
                    return self._file(p)
                if u.path.startswith("/updates/"):
                    return self._updates(u.path)
                if u.path == "/events":
                    self._sess()
                    last = self.headers.get("Last-Event-ID") or (parse_qs(u.query).get("last") or ["0"])[0]
                    return self._events(int(last) if str(last).isdigit() else 0)
                raise HubError(404, "not found")
            except HubError as e:
                self._fail(e)

        def _updates(self, path: str):
            # updates for stations without internet (update_mirror.py): paired stations only
            from . import update_mirror
            if not _station_for(self._auth("Station") or ""):
                raise HubError(401, "not paired with this hub")
            parts = [urllib.parse.unquote(x) for x in path.split("/")[2:]]
            if len(parts) == 2 and parts[1] == "latest.json":
                host = self.headers.get("Host") or urlparse(eng.base_url).netloc
                m = update_mirror.manifest(parts[0], f"https://{host}")
                if not m:
                    raise HubError(404, "this hub has no update for that app yet")
                return self._send(200, json.dumps(m).encode(), "application/json")
            f = update_mirror.file(*parts) if len(parts) == 4 else None
            if not f:
                raise HubError(404, "not found")
            return self._file(f)

        def _etag(self, p: Path, extra: str = "") -> str:
            st = p.stat()
            return f'"{st.st_mtime_ns:x}-{st.st_size:x}{extra}"'

        def _not_modified(self, tag: str) -> bool:
            # a station's thumbnail cache asks "still this one?" — answer without the bytes
            if tag not in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
                return False
            self.send_response(304)
            self._cors()
            self.send_header("ETag", tag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        def _thumb(self, p: Path, w: str):
            """GET /file?path=…&w=360 (v1.20): a small JPEG preview, made once and kept on the hub."""
            if w not in THUMB_SIDES:
                raise HubError(400, f"w must be one of {', '.join(THUMB_SIDES)}")
            if p.suffix.lower() not in THUMB_EXT:
                raise HubError(415, "no preview for this kind of file")
            tag = self._etag(p, f"-w{w}")
            if self._not_modified(tag):
                return
            key = hashlib.sha256(f"{p}|{tag}".encode()).hexdigest()
            out = thumbs_dir() / key[:2] / f"{key}.jpg"
            if out.is_file():
                try:
                    os.utime(out)          # recently served: kept longest by prune_thumbs
                except OSError:
                    pass
            else:
                from . import ops
                try:
                    ops.thumbnail_jpeg(p, out, int(w))
                except Exception as e:  # a damaged or unreadable image: the full file is still served
                    raise HubError(415, f"no preview: {e}")
                threading.Thread(target=prune_thumbs, daemon=True).start()
            return self._file(out, tag=tag, ctype="image/jpeg")

        def _file(self, p: Path, tag: str | None = None, ctype: str | None = None):
            tag = tag or self._etag(p)
            if self._not_modified(tag):
                return
            size = p.stat().st_size
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", ctype or mimetypes.guess_type(p.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "private, max-age=60")
            self.send_header("ETag", tag)
            self.end_headers()
            with open(p, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)

        def _events(self, last: int):
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                with eng.ev_cond:
                    oldest = eng.events[0][0] if eng.events else eng.ev_seq + 1
                if last and last + 1 < oldest:   # missed more than the ring holds: say so, the client reloads
                    self.wfile.write(f"event: gap\ndata: {json.dumps({'from': last, 'oldest': oldest})}\n\n".encode())
                while True:
                    with eng.ev_cond:
                        if not any(s > last for s, _ in eng.events):
                            eng.ev_cond.wait(timeout=15)
                        batch = [(s, e) for s, e in eng.events if s > last]
                    if not batch:
                        self.wfile.write(b": ping\n\n")
                    for s, e in batch:
                        self.wfile.write(f"id: {s}\ndata: {json.dumps(e, ensure_ascii=False, default=str)}\n\n".encode())
                        last = s
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
                pass

        def do_POST(self):
            u = urlparse(self.path)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 256 << 20:
                    raise HubError(413, "request too large — send files with /upload")
                if u.path == "/hub/session":
                    tok = self._auth("Station")
                    found = _station_for(tok) if tok else None
                    self.rfile.read(n)
                    if not found:
                        raise HubError(401, "this station is not paired with the hub (or was revoked) — "
                                            "ask the hub admin for a new pairing code")
                    sid, st = found
                    return self._json(200, {"session": eng.new_session(sid, st), "station": st["name"],
                                            "version": __version__})
                if u.path == "/rpc":
                    sess = self._sess()
                    body = json.loads(self.rfile.read(n) or b"{}")
                    msg = eng.rpc(str(body.get("method", "")), body.get("params") or {}, sess)
                    msg.pop("trace", None)
                    if "error" in msg:
                        msg["error"].pop("trace", None)
                    return self._json(200, msg)
                raise HubError(404, "not found")
            except HubError as e:
                self._fail(e)
            except ValueError as e:
                self._fail(HubError(400, f"bad request: {e}"))

        def do_PUT(self):
            u = urlparse(self.path)
            try:
                if u.path != "/upload":
                    raise HubError(404, "not found")
                self._sess()
                n = int(self.headers.get("Content-Length") or -1)
                if n < 0:
                    raise HubError(411, "Content-Length is required")
                q = parse_qs(u.query)
                res = eng.receive(self.rfile, n, (q.get("name") or [""])[0],
                                  (self.headers.get("X-Sha256") or "").lower(), max_upload)
                return self._json(200, res)
            except HubError as e:
                self._fail(e)

    return H


def _guess_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def main(argv=None):
    import ipaddress

    ap = argparse.ArgumentParser(prog="lexi-engine hub", description="Serve one archive to scan stations (Lexi Hub)")
    ap.add_argument("--root", required=True, help="the archive folder on this server")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--name", action="append", default=[],
                    help="an address stations use (IP, or a *.local / *.lan name); repeat for several")
    ap.add_argument("--cert", help="the organisation's own certificate chain (PEM) instead of the hub CA")
    ap.add_argument("--key", help="its private key (PEM)")
    ap.add_argument("--pair", metavar="STATION_NAME", help="register a station, print its pairing code, exit")
    ap.add_argument("--stations", action="store_true", help="list paired stations and exit")
    ap.add_argument("--revoke", metavar="STATION_ID", help="revoke a station and exit")
    ap.add_argument("--signin", metavar="EMAIL", help="Pro by subscription: sign this hub in (takes all the PCs of the subscription), exit")
    ap.add_argument("--signout", action="store_true", help="sign this hub out of the Lexi account, exit")
    ap.add_argument("--no-update-mirror", action="store_true", help="do not copy app updates for the stations")
    ap.add_argument("--updates-import", metavar="FOLDER", help="copy a release from a USB stick (R2 layout) for the stations, exit")
    ap.add_argument("--max-upload-mb", type=int, default=20480)
    ap.add_argument("--cors", help="allow this browser origin (development only)")
    a = ap.parse_args(argv)

    names = a.name or [_guess_ip()]
    ips = [n for n in names if _is_ip(n)]
    dns = [n for n in names if not _is_ip(n)]
    host = names[0]
    host_url = f"[{host}]" if ":" in host else host
    base_url = f"https://{host_url}:{a.port}"
    ca = localca.ensure_ca()
    ca_fp = hashlib.sha256(ca["der"]).hexdigest()
    if a.cert:
        # the organisation's certificate: stations verify it normally; the pairing code then pins its issuer
        from cryptography import x509

        chain = x509.load_pem_x509_certificates(Path(a.cert).read_bytes())
        ca_pem = chain[-1].public_bytes(_pem())
        ca_fp = hashlib.sha256(chain[-1].public_bytes(_der())).hexdigest()
        cert, key = a.cert, a.key
    else:
        for n in ips:
            if not ipaddress.ip_address(n).is_private and n != "127.0.0.1":
                sys.exit(f"{n} is not a private address: the hub CA only signs LAN addresses (use --cert/--key)")
        cert, key = localca.server_cert(ips + ["127.0.0.1"], dns, stem="hub", label="Lexi Hub")
        ca_pem = Path(ca["pem_path"]).read_bytes()

    if a.updates_import:
        from . import update_mirror
        try:
            res = update_mirror.import_folder(Path(a.updates_import))
        except (ValueError, OSError) as e:
            sys.exit(str(e))
        for app, r in res.items():
            print(f"{app} {r['version']}: {', '.join(r['platforms'])} — stations update from this hub")
        return
    if a.signin or a.signout:
        from . import account, licence
        if a.signout:
            account.signout()
            print("signed out — this hub is on its licence file, or Free")
            return
        import getpass
        pw = os.environ.get("LEXI_ACCOUNT_PASSWORD") or getpass.getpass(f"Password for {a.signin}: ")
        try:
            account.signin(a.signin, pw, kind="hub")
        except account.AccountError as e:
            sys.exit(str(e))
        st = licence.status()
        print(f"signed in: {st['plan']} for {st['pcs']} PCs until {st['expires']} (renews by itself while the hub runs)")
        return
    if a.stations:
        print(json.dumps(stations(), indent=1))
        return
    if a.revoke:
        print(json.dumps(revoke(a.revoke)))
        return
    if a.pair:
        res = pair(a.pair, base_url, ca_fp)
        print(f"Pairing code for {res['name']} (shown once — paste it in the station's Settings → Lexi Hub):\n\n"
              f"  {res['pairing']}\n")
        return

    root = Path(a.root).expanduser().resolve()
    eng = HubEngine(root, base_url)
    def _open():
        SESSION.set({"actor": None, "station": "hub", "station_id": "-", "last": time.time()})
        return Engine.m_archive_open(eng, 0, root=str(root))   # the real open; stations get m_archive_open's info

    try:
        contextvars.copy_context().run(_open)
    except Exception as e:
        sys.exit(f"cannot open the archive: {e}")
    eng.clean_uploads()

    def _renew():                       # Pro by subscription: the hub renews its own licence (account.py)
        from . import account
        while True:
            try:
                account.refresh()
            except Exception:
                pass
            time.sleep(12 * 3600)
    threading.Thread(target=_renew, daemon=True, name="lexi-account").start()
    if not a.no_update_mirror:          # copy new app versions for stations without internet (every 6 h)
        from . import update_mirror
        threading.Thread(target=update_mirror.run_forever, daemon=True, name="lexi-updates").start()
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(eng, root, ca_pem, ca_fp, a.cors,
                                                             a.max_upload_mb << 20))
    srv.daemon_threads = True
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    db = eng.cat.db.describe()
    print(f"Lexi Hub {__version__} on {base_url}  archive {root}  catalogue {db['engine']}"
          + (f" ({db.get('schema')})" if db.get("schema") else "")
          + f"\n  hub CA SHA-256 {ca_fp[:16]}…  — pair a station: lexi-engine hub --root {root} --pair \"Scan PC 1\"",
          flush=True)
    try:
        srv.serve_forever()
    finally:
        if getattr(eng, "archive_lock", None):
            eng.archive_lock.release()


def _is_ip(s: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def _pem():
    from cryptography.hazmat.primitives import serialization

    return serialization.Encoding.PEM


def _der():
    from cryptography.hazmat.primitives import serialization

    return serialization.Encoding.DER

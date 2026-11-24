"""Operators and roles.

Roles (cumulative):
  operator    capture, import, enhance, OCR, 3D, AI restore, discard drafts, queue jobs, submit for QC
  cataloguer  + edit metadata, correct OCR, AI metadata suggestions
  approver    + approve / reject QC, export, push to the eLibrary, publish
  admin       + manage operators and settings

"Unmanaged" mode: until the first operator exists, every action is allowed and recorded as
"unassigned" (first run, tests, single-person pilots). Creating the first operator (always an
admin) switches the archive to managed mode: write actions then need a logged-in operator
with the right role. PINs are stored as PBKDF2-SHA256 (200k iterations, per-user salt).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid

ROLES = ("operator", "cataloguer", "approver", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}

# method → minimum role. Methods not listed are read-only and always allowed.
NEEDS = {
    "operator": {"item.create", "item.add_files", "item.reorder", "item.discard_page", "scan.capture", "enhance.run", "fingers.remove",
                 "ocr.run", "pdf.build", "object.clean", "object.coverage", "object.reconstruct", "ai.restore",
                 "jobs.enqueue", "jobs.cancel", "jobs.retry", "jobs.clear", "phone.start", "phone.bind", "phone.stop",
                 "qc.submit", "qc.set_expected", "session.start", "session.end", "session.target", "session.ppi",
                 "item.verify", "fixity.run", "validate.item", "storage.run", "storage.verify", "tether.capture",
                 "tether.target"},
    "cataloguer": {"ai.batch_submit", "ai.batch_cancel", "ai.batch_dismiss", "authority.elibrary_sync", "metadata.set", "metadata.suggest", "ai.ocr_check", "ai.summary", "ocr.correct", "unit.create", "unit.update", "unit.move",
                   "unit.delete", "unit.assign", "labels.pdf", "access.redact", "authority.create", "authority.update",
                   "authority.delete", "authority.sync_apply"},
    "approver": {"stats.report", "stats.export", "stats.monthly_run", "qc.approve", "qc.reject", "qc.publish", "export.run", "export.push", "records.export", "ead.export",
                 "storage.dip"},
    "admin": {"operators.create", "operators.update", "item.delete", "ocr.install_model", "ocr.remove_model", "ai.install", "qc.settings_set", "unit.repository", "storage.add_target", "storage.update_target",
              "storage.remove_target", "storage.repair", "storage.recover", "ark.settings_set", "storage.credentials",
              "storage.policy_set", "storage.prune", "crash.settings_set", "catalog.migrate",
              "authority.sync_settings_set", "stats.monthly_set",
              "hub.pair", "hub.revoke", "hub.stations", "hub.updates_sync", "licence.install", "account.signin", "account.signout"},
}
REQUIRED = {m: role for role, ms in NEEDS.items() for m in ms}
_ITER = 200_000
_failures: dict[str, list[float]] = {}


def _hash(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), _ITER).hex()


def managed(cat) -> bool:
    with cat.conn() as c:
        return c.execute("SELECT COUNT(*) FROM operators").fetchone()[0] > 0


def list_operators(cat) -> list[dict]:
    with cat.conn() as c:
        return [dict(id=r["id"], name=r["name"], role=r["role"], active=bool(r["active"]))
                for r in c.execute("SELECT * FROM operators ORDER BY name")]


def create(cat, name: str, role: str, pin: str) -> dict:
    from .catalog import now

    name = name.strip()
    if not name:
        raise ValueError("name required")
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if len(pin) < 4 or not pin.isdigit():
        raise ValueError("PIN must be at least 4 digits")
    if not managed(cat):
        role = "admin"  # the first operator always administers the archive
    salt = secrets.token_hex(16)
    oid = uuid.uuid4().hex
    with cat.conn() as c:
        c.execute("INSERT INTO operators (id,name,role,pin_hash,salt,active,created_at) VALUES (?,?,?,?,?,1,?)",
                  (oid, name, role, _hash(pin, salt), salt, now()))
    return {"id": oid, "name": name, "role": role, "active": True}


def update(cat, id: str, role: str | None = None, active: bool | None = None, pin: str | None = None) -> dict:
    with cat.conn() as c:
        r = c.execute("SELECT * FROM operators WHERE id=?", (id,)).fetchone()
        if not r:
            raise KeyError("operator not found")
        if role is not None:
            if role not in ROLES:
                raise ValueError("bad role")
            admins = c.execute("SELECT COUNT(*) FROM operators WHERE role='admin' AND active=1 AND id<>?", (id,)).fetchone()[0]
            if r["role"] == "admin" and role != "admin" and admins == 0:
                raise ValueError("the archive needs at least one active admin")
            c.execute("UPDATE operators SET role=? WHERE id=?", (role, id))
        if active is not None:
            admins = c.execute("SELECT COUNT(*) FROM operators WHERE role='admin' AND active=1 AND id<>?", (id,)).fetchone()[0]
            if not active and r["role"] == "admin" and admins == 0:
                raise ValueError("the archive needs at least one active admin")
            c.execute("UPDATE operators SET active=? WHERE id=?", (1 if active else 0, id))
        if pin is not None:
            if len(pin) < 4 or not pin.isdigit():
                raise ValueError("PIN must be at least 4 digits")
            salt = secrets.token_hex(16)
            c.execute("UPDATE operators SET pin_hash=?, salt=? WHERE id=?", (_hash(pin, salt), salt, id))
    return next(o for o in list_operators(cat) if o["id"] == id)


def login(cat, id: str, pin: str) -> dict:
    recent = [t for t in _failures.get(id, []) if time.time() - t < 300]
    if len(recent) >= 5:
        raise PermissionError("too many wrong PINs — wait 5 minutes")
    with cat.conn() as c:
        r = c.execute("SELECT * FROM operators WHERE id=?", (id,)).fetchone()
    if not r or not r["active"] or not hmac.compare_digest(_hash(pin, r["salt"]), r["pin_hash"]):
        _failures[id] = recent + [time.time()]
        raise PermissionError("wrong operator or PIN")
    _failures.pop(id, None)
    return {"id": r["id"], "name": r["name"], "role": r["role"]}


def check(cat, method: str, actor: dict | None, params: dict | None = None) -> None:
    from . import licence
    licence.gate(method, params or {})          # Pro features: checked before roles, managed or not
    need = REQUIRED.get(method)
    if not need or not managed(cat):
        return
    if not actor:
        raise PermissionError("log in first — this archive records who does each action")
    if RANK[actor["role"]] < RANK[need]:
        raise PermissionError(f"needs the {need} role (you are {actor['role']})")

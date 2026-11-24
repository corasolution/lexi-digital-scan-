"""Free / Pro licensing, shared by every Lexi Core app (docs/LEXI_PLATFORM.md).

A licence is one signed JSON file per computer (or per hub), verified OFFLINE with Lexi Core's
Ed25519 public key. One customer licence can cover several apps; this app reads only its own entry:

    {"lexi_licence": 1, "id": "LXL-2026-0001", "issued": "2026-11-22",
     "customer": {"id": "mot", "name": "Ministry of Transport"},
     "apps": {"lexi-digital-scan": {"plan": "pro", "pcs": 5, "expires": "2027-11-30",
                                    "features": ["*"], "ai_credits_month": 5000}},
     "sig": "<base64 Ed25519 over the canonical JSON of everything except sig>"}

Rules (do not break):
- The ENGINE enforces Pro (`gate`, called from server.handle), never only the UI.
- Archive safety is never paid: reads, originals, versions, fixity, PREMIS, recovery from a replica
  and a full export always work. Pro-made data stays readable after a licence lapses.
- Pro keeps working GRACE_DAYS after `expires` (late renewals must not stop a ministry); a
  subscription licence (renewed online by itself) SUB_GRACE_DAYS.
- Subscriptions (v1.15): a licence may carry `signer`, a certificate in which the ROOT key (offline)
  lets an ONLINE key (the Lexi account service) sign short licences: at most `max_days` per app entry,
  only while the certificate is valid, only for its `apps`. Such a licence is bound to one PC
  (`install`) — copied to another PC it is Free. A stolen online key is limited to that window.
- The public key comes from `_licence_key.py`, written by scripts/build-engine.sh at build time
  (LEXI_LICENCE_PUBKEY). A frozen build never reads it from the environment, so a user cannot swap
  in their own key; a source run may (tests, development).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import sys
from pathlib import Path

APP_ID = "lexi-digital-scan"
GRACE_DAYS = 30
SUB_GRACE_DAYS = 7          # a subscription licence renews itself; a week covers a long time offline
FILE_NAME = "licence.lexilic"

# Pro feature → the methods that CREATE something with it. Methods not listed are free.
PRO = {
    "ai": {"metadata.suggest", "ai.restore", "ai.install", "ai.ocr_check", "ai.summary", "ai.batch_submit"},
    "hub": {"hub.pair"},
    "library_formats": {"records.export", "records.preview", "ead.export"},
    "masters": {"session.start", "session.target", "session.ppi"},
    "qc": {"qc.submit", "qc.approve", "qc.reject", "qc.reopen", "qc.set_expected", "qc.settings_set"},
    "arrangement": {"unit.create", "unit.update", "unit.move", "unit.delete", "unit.assign", "unit.repository",
                    "labels.pdf"},
    "storage": {"storage.add_target", "storage.update_target", "storage.run", "storage.verify", "storage.prune",
                "storage.policy_set", "storage.dip", "storage.credentials"},
    "3d": {"object.clean", "object.coverage", "object.reconstruct"},
}
FEATURES = tuple(PRO)
METHOD_FEATURE = {m: f for f, ms in PRO.items() for m in ms}
LABEL = {"ai": "AI", "hub": "Lexi Hub (several PCs)", "library_formats": "MARC21 / BIBFRAME / EAD3",
         "masters": "capture sessions and archival masters", "qc": "the QC workflow",
         "arrangement": "archival arrangement", "storage": "backup copies and S3", "3d": "3D objects"}
FREE = {"plan": "free", "state": "free", "customer": None, "id": None, "expires": None, "days_left": None,
        "pcs": 1, "features": [], "ai_credits_month": 0, "source": None, "account": None}


def _pubkey() -> str:
    if not getattr(sys, "frozen", False) and os.environ.get("LEXI_LICENCE_PUBKEY"):
        return os.environ["LEXI_LICENCE_PUBKEY"]
    try:
        from ._licence_key import PUBKEY
        return PUBKEY
    except ImportError:
        return ""


def canonical(doc: dict) -> bytes:
    body = {k: v for k, v in doc.items() if k != "sig"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _ed_ok(pub_b64: str, sig_b64: str, data: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(base64.b64decode(sig_b64), data)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _check_signer(doc: dict, root: str) -> str:
    """The online key a subscription licence was signed with, if the root key allowed it."""
    s = doc["signer"]
    bad = ValueError("the licence's signing certificate is not valid — sign in again (Settings → Licence)")
    if not isinstance(s, dict) or s.get("lexi_signer") != 1 or not s.get("pub") or not s.get("sig"):
        raise bad
    if not _ed_ok(root, s["sig"], canonical(s)):
        raise bad
    try:
        issued = dt.date.fromisoformat(doc["issued"])
        until = dt.date.fromisoformat(s["expires"])
        max_days = int(s["max_days"])
    except (KeyError, TypeError, ValueError):
        raise bad
    if issued > until:
        raise bad                                    # issued after the certificate ended
    for app, e in doc["apps"].items():
        if s.get("apps") and app not in s["apps"]:
            raise bad
        try:
            if (dt.date.fromisoformat(e["expires"]) - issued).days > max_days:
                raise bad                            # an online key may only sign SHORT licences
        except (KeyError, TypeError, ValueError):
            raise bad
    return s["pub"]


def verify(doc: dict) -> None:
    """Raise ValueError unless doc is a licence signed by Lexi Core (directly, or by its account service)."""
    key = _pubkey()
    if not key:
        raise ValueError("this build has no licence key — licences cannot be checked")
    if not isinstance(doc, dict) or doc.get("lexi_licence") != 1 or not isinstance(doc.get("apps"), dict) or "sig" not in doc:
        raise ValueError("not a Lexi licence file")
    pub = _check_signer(doc, key) if "signer" in doc else key
    if not _ed_ok(pub, doc["sig"], canonical(doc)):
        raise ValueError("the licence signature is not valid — use the file Lexi Core sent, unchanged")
    if doc.get("install") and doc["install"] != install_id():
        raise ValueError("this licence belongs to another PC — sign in on this PC instead (Settings → Licence)")


def install_id() -> str:
    from . import crash
    return crash.settings()["install_id"]


def path() -> Path:
    # LEXI_LICENCE_FILE only says WHERE to look; the file must still be signed by the built-in key
    if os.environ.get("LEXI_LICENCE_FILE"):
        return Path(os.environ["LEXI_LICENCE_FILE"])
    from .storage_backends import secrets_path
    return secrets_path().parent / FILE_NAME


def evaluate(doc: dict | None, today: dt.date | None = None) -> dict:
    """What this licence gives THIS app today."""
    if not doc:
        return dict(FREE)
    entry = (doc.get("apps") or {}).get(APP_ID)
    if not entry:
        return dict(FREE, customer=doc.get("customer"), id=doc.get("id"), other_apps=sorted(doc.get("apps") or {}))
    today = today or dt.date.today()
    expires = dt.date.fromisoformat(entry["expires"])
    days = (expires - today).days
    grace = SUB_GRACE_DAYS if doc.get("signer") else GRACE_DAYS
    state = "active" if days >= 0 else ("grace" if days >= -grace else "expired")
    feats = entry.get("features") or ["*"]
    feats = list(FEATURES) if "*" in feats else [f for f in feats if f in FEATURES]
    out = {"plan": entry.get("plan", "pro"), "state": state, "customer": doc.get("customer"), "id": doc.get("id"),
           "expires": entry["expires"], "days_left": days, "pcs": int(entry.get("pcs", 1)),
           "features": feats if state != "expired" else [], "ai_credits_month": int(entry.get("ai_credits_month", 0)),
           "source": "subscription" if doc.get("signer") else "file", "account": doc.get("account")}
    if state == "grace":
        out["grace_days_left"] = grace + days
    return out


_cache: dict = {}


def load() -> dict | None:
    p = path()
    try:
        st = p.stat()
    except OSError:
        return None
    if _cache.get("key") == (str(p), st.st_mtime_ns):
        return _cache["doc"]
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        verify(doc)
    except (ValueError, OSError):
        doc = None                      # a damaged or forged file = Free, never a crash
    _cache.update(key=(str(p), st.st_mtime_ns), doc=doc)
    return doc


def status() -> dict:
    return evaluate(load())


def install(text: str) -> dict:
    try:
        doc = json.loads(text)
    except ValueError:
        raise ValueError("not a Lexi licence file")
    verify(doc)
    st = evaluate(doc)
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    _cache.clear()
    return st


def remove() -> dict:
    try:
        path().unlink()
    except FileNotFoundError:
        pass
    _cache.clear()
    return status()


def has(feature: str) -> bool:
    return feature in status()["features"]


def need(feature: str) -> None:
    if not has(feature):
        st = status()
        why = "the Pro licence has expired" if st["state"] == "expired" else "it needs Lexi Digital Scan Pro"
        raise PermissionError(f"{LABEL[feature]}: {why} — Settings → Licence")


def gate(method: str, params: dict) -> None:
    f = METHOD_FEATURE.get(method)
    if f:
        need(f)
    if method == "item.create" and params.get("type") == "object":
        need("3d")

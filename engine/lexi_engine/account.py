"""Pro by subscription: sign in with the Lexi account email (docs/LEXI_PLATFORM.md §8).

Free needs no account. Pro by subscription works like this:

  account.signin(email, password)  → the account service (LEXI_ACCOUNT_URL, default <LEXI_AI_URL>/account)
                                      checks the subscription and the free PC seats, registers this PC and
                                      sends a SHORT licence (≤ 40 days) bound to this PC, signed by its online
                                      key that the offline root key certified (licence.py `signer`).
  account.refresh()                → a fresh licence while the subscription is paid; the app calls it at start
                                      and every 12 hours, the engine only asks the service once a day (or
                                      when the licence has < 25 days left). Offline is fine: the stored licence
                                      plus 30 days of grace keep Pro running.
  account.signout()                → frees this PC's seat and goes back to Free (or to a licence file).

The device token (not the password — that is never stored) is kept next to the licence, readable only
by this user. A licence file from Lexi Core (institutions paying by invoice) keeps working as before.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import licence

REFRESH_EVERY = 24 * 3600
RENEW_BEFORE_DAYS = 25


def service() -> str:
    if os.environ.get("LEXI_ACCOUNT_URL"):
        return os.environ["LEXI_ACCOUNT_URL"].rstrip("/")
    return os.environ.get("LEXI_AI_URL", "https://ai.lexicoretech.com/v1").rstrip("/") + "/account"


def _path() -> Path:
    return licence.path().with_name("account.json")


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(st: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(p)


class AccountError(Exception):
    pass


def _post(path: str, body: dict, token: str | None = None) -> tuple[int, dict]:
    headers = {"content-type": "application/json"}
    if token:
        headers["authorization"] = "Device " + token
    req = urllib.request.Request(service() + path, data=json.dumps(body).encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {"error": e.reason}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AccountError(f"cannot reach the Lexi account service — check the internet connection "
                           f"({getattr(e, 'reason', e)})")


def _device_name() -> str:
    return (os.environ.get("LEXI_STATION_NAME") or socket.gethostname() or platform.node() or "PC")[:60]


def status() -> dict:
    st = _load()
    out = {"signed_in": bool(st.get("token")), "email": st.get("email"), "customer": st.get("customer"),
           "last_refresh": st.get("last_refresh"), "error": st.get("error"), "seats": st.get("seats"),
           "subscription": st.get("subscription"), "portal": st.get("portal")}
    return out


def _take(res: dict, st: dict) -> dict:
    lic = licence.install(json.dumps(res["licence"]))
    st.update(last_refresh=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), error=None,
              last_try=time.time(), seats=res.get("seats"), subscription=res.get("subscription"),
              portal=res.get("portal"))
    _save(st)
    return lic


def signin(email: str, password: str, kind: str = "pc") -> dict:
    email = (email or "").strip().lower()
    if not email or not password:
        raise AccountError("enter the email and password of your Lexi account")
    from . import __version__
    code, res = _post("/signin", {"email": email, "password": password, "app": licence.APP_ID,
                                  "install": licence.install_id(), "name": _device_name(), "kind": kind,
                                  "app_version": __version__})
    if code != 200:
        raise AccountError(res.get("error") or f"the account service answered {code}")
    st = {"email": email, "token": res["token"], "customer": res.get("customer")}
    _take(res, st)
    return status()


def refresh(force: bool = False) -> dict:
    """Renew the subscription licence when due. Never raises for being offline: it records the error."""
    st = _load()
    if not st.get("token"):
        return status()
    lic = licence.status()
    due = force or lic.get("source") != "subscription" or (lic.get("days_left") is not None and lic["days_left"] < RENEW_BEFORE_DAYS) \
        or time.time() - float(st.get("last_try") or 0) > REFRESH_EVERY
    if not due:
        return status()
    st["last_try"] = time.time()
    try:
        code, res = _post("/refresh", {"app": licence.APP_ID, "install": licence.install_id()}, st["token"])
    except AccountError as e:
        st["error"] = str(e)
        _save(st)
        return status()
    if code == 200:
        _take(res, st)
    elif code == 401:
        # this PC was signed out (in the portal, to free its seat): its subscription licence goes too
        doc = licence.load()
        if doc and doc.get("signer"):
            licence.remove()
        st.update(token=None, error=res.get("error") or "this PC was signed out of the Lexi account")
        _save(st)
    else:
        st.update(error=res.get("error") or f"the account service answered {code}", seats=res.get("seats", st.get("seats")),
                  subscription=res.get("subscription", st.get("subscription")))
        _save(st)
    return status()


def signout() -> dict:
    st = _load()
    if st.get("token"):
        try:
            _post("/signout", {"install": licence.install_id()}, st["token"])
        except AccountError:
            pass                        # offline: the seat is freed when Lexi Core signs it out; the licence goes now
    doc = licence.load()
    if doc and doc.get("signer"):
        licence.remove()
    try:
        _path().unlink()
    except FileNotFoundError:
        pass
    return status()

"""Opt-in crash reports.

When something breaks that is a BUG (TypeError, IndexError, a native-library error…), not an
ordinary refusal (missing metadata, wrong PIN, unreachable drive), a small report is written to
the per-user ``crash-reports/`` folder. Nothing leaves the computer unless the station's admin
switches "Send crash reports to Lexi Core" on (Settings → About). Staff can open every report
before it is sent (crash.list) — it holds only:

* app/engine version, OS, Python version, a random install id (not linked to anyone);
* the RPC method and the NAMES of its parameters (never their values);
* the exception type, its message with file paths, URLs and e-mail addresses removed, and the
  traceback limited to Lexi's own source lines (module, line, function).

No item data, metadata, file names, OCR text, images or credentials. The Rust shell writes its
panics into the same folder in the same format; the engine sends both.
"""
from __future__ import annotations

import json
import os
import platform
import re
import sys
import threading
import traceback
import urllib.request
import uuid
from pathlib import Path

from .storage_backends import secrets_path

EXPECTED = (ValueError, KeyError, PermissionError, FileNotFoundError, FileExistsError, ConnectionError, TimeoutError,
            NotADirectoryError, IsADirectoryError)
MAX_REPORTS = 200
_lock = threading.Lock()


def folder() -> Path:
    d = secrets_path().parent / "crash-reports"
    d.mkdir(parents=True, exist_ok=True)
    return d


_OLD_DEFAULT = "https://lexicoretech.com/api/crash-reports/lexi-digital-scan"


def default_url() -> str:
    """v1.30: the Lexi platform service receives them (platform/lexi-ai-worker/src/crash.js)."""
    from .licence import APP_ID
    base = os.environ.get("LEXI_AI_URL", "https://ai.lexicoretech.com/v1").rstrip("/")
    return os.environ.get("LEXI_CRASH_URL") or f"{base}/crash-reports/{APP_ID}"


def _settings_path() -> Path:
    return secrets_path().parent / "crash-settings.json"


def settings(enabled: bool | None = None, url: str | None = None) -> dict:
    p = _settings_path()
    s = json.loads(p.read_text()) if p.exists() else {}
    s.setdefault("install_id", uuid.uuid4().hex)
    s.setdefault("enabled", False)
    s.setdefault("url", default_url())
    if s["url"] == _OLD_DEFAULT:                    # before v1.30 the address was a planned page that never existed
        s["url"] = default_url()
    if enabled is not None:
        s["enabled"] = bool(enabled)
    if url:
        if not re.match(r"^https?://", url):
            raise ValueError("the crash report address must start with https://")
        s["url"] = url
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=1))
    return {**s, "pending": len(list(folder().glob("*.json")))}


_PATH = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][^\\/\s'\"<>|:]+){2,}")
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
_MAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")


def scrub(text: str) -> str:
    text = _URL.sub("<url>", text)
    text = _MAIL.sub("<email>", text)
    text = _PATH.sub("<path>", text)
    return text[:600]


def _frames(exc: BaseException) -> list[dict]:
    out = []
    for fr in traceback.extract_tb(exc.__traceback__):
        fn = "/" + fr.filename.replace("\\", "/")      # frozen builds report "lexi_engine/x.py" (relative)
        if "/lexi_engine/" in fn:
            out.append({"module": "lexi_engine/" + fn.rsplit("/lexi_engine/", 1)[1], "line": fr.lineno, "function": fr.name})
        elif not out or out[-1]["module"] != "<library>":
            out.append({"module": "<library>", "line": None, "function": None})
    return out[-12:]


def record(method: str, params: dict, exc: BaseException, version: str) -> Path | None:
    """Write a report for an unexpected exception (returns its path), or None for an ordinary refusal."""
    if isinstance(exc, EXPECTED) or (isinstance(exc, RuntimeError) and type(exc) is RuntimeError):
        return None   # our own refusals are RuntimeError / ValueError…: not bugs
    s = settings()
    rep = {"schema": "lexi-scan/crash@1", "kind": "engine", "at": __import__("datetime").datetime.now(
               __import__("datetime").timezone.utc).isoformat(timespec="seconds"),
           "install_id": s["install_id"], "app_version": version,
           "os": f"{platform.system()} {platform.release()}", "machine": platform.machine(),
           "python": platform.python_version(), "frozen": bool(getattr(sys, "frozen", False)),
           "method": method, "param_names": sorted(params)[:30],
           "exception": type(exc).__module__ + "." + type(exc).__name__ if type(exc).__module__ != "builtins" else type(exc).__name__,
           "message": scrub(str(exc)), "frames": _frames(exc)}
    with _lock:
        files = sorted(folder().glob("*.json"))
        for old in files[:max(0, len(files) - MAX_REPORTS + 1)]:
            old.unlink(missing_ok=True)
        p = folder() / f"engine-{rep['at'].replace(':', '')[:15]}-{uuid.uuid4().hex[:6]}.json"
        p.write_text(json.dumps(rep, indent=1))
    if s["enabled"]:
        threading.Thread(target=send, daemon=True).start()
    return p


def list_reports() -> list[dict]:
    out = []
    for p in sorted(folder().glob("*.json")):
        try:
            out.append({"file": p.name, **json.loads(p.read_text())})
        except (OSError, json.JSONDecodeError):
            p.unlink(missing_ok=True)
    return out


def send(force: bool = False) -> dict:
    """POST every pending report (JSON) to the configured address; sent ones are deleted."""
    s = settings()
    if not (s["enabled"] or force):
        return {"sent": 0, "pending": len(list(folder().glob("*.json"))), "note": "crash reports are switched off"}
    sent, failed = 0, None
    with _lock:
        for p in sorted(folder().glob("*.json")):
            req = urllib.request.Request(s["url"], data=p.read_bytes(), method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "LexiDigitalScan"})
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    if 200 <= r.status < 300:
                        p.unlink(missing_ok=True)
                        sent += 1
            except Exception as e:   # offline: keep them for next time
                failed = scrub(str(e))
                break
    return {"sent": sent, "pending": len(list(folder().glob("*.json"))), "error": failed}


def clear() -> dict:
    n = 0
    for p in folder().glob("*.json"):
        p.unlink(missing_ok=True)
        n += 1
    return {"deleted": n}

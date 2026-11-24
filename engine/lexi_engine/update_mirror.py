"""Updates for scan stations without internet: the Lexi Hub keeps a copy (docs/LEXI_PLATFORM.md §4).

The hub copies each app's newest release from R2 (`<upstream>/<app>/latest.json` + the installer per
platform) every 6 hours, or from a USB stick with the same layout, and serves it to its paired
stations:

    GET /updates/<app>/latest.json                       Authorization: Station <token>
    GET /updates/<app>/<version>/<os-cpu>/<file>         (the URLs in that manifest point here)

The hub never re-signs anything: the manifest keeps the release's own signature, and each station's
updater checks it against the update key built into the app. A changed or broken file on the hub is
refused by the station. Files are written first and the manifest last (atomically), as on R2.
Kept: the newest 2 versions per app.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APPS = ("lexi-digital-scan", "lexi-digital-scan-3d")
UPSTREAM = "https://updates.lexicoretech.com"
KEEP = 2
EVERY = 6 * 3600
_SAFE = re.compile(r"^[A-Za-z0-9._+-]{1,120}$")
_lock = threading.Lock()


def folder() -> Path:
    if os.environ.get("LEXI_HUB_UPDATES_DIR"):
        return Path(os.environ["LEXI_HUB_UPDATES_DIR"])
    from .storage_backends import secrets_path
    return secrets_path().parent / "hub-updates"


def upstream() -> str:
    return os.environ.get("LEXI_UPDATES_URL", UPSTREAM).rstrip("/")


def _safe(*parts: str) -> bool:
    return all(isinstance(p, str) and _SAFE.match(p) and p not in (".", "..") for p in parts)


def _write_json(p: Path, doc: dict) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _status_path() -> Path:
    return folder() / "status.json"


def _status() -> dict:
    try:
        return json.loads(_status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _note(app: str, **kv) -> None:
    st = _status()
    st.setdefault(app, {}).update(kv)
    folder().mkdir(parents=True, exist_ok=True)
    _write_json(_status_path(), st)


def _parts_from_url(url: str, app: str) -> tuple[str, str, str]:
    """…/<app>/<version>/<os-cpu>/<file> → (version, target, file)."""
    path = [urllib.parse.unquote(p) for p in urllib.parse.urlparse(url).path.split("/") if p]
    if len(path) < 4 or path[-4] != app:
        raise ValueError(f"unexpected update URL {url}")
    return path[-3], path[-2], path[-1]


def _store(app: str, manifest: dict, fetch) -> dict:
    """Copy every platform's file (fetch(url_or_rel, dest)), then write the local manifest."""
    version = str(manifest.get("version") or "")
    if not _safe(app, version) or not isinstance(manifest.get("platforms"), dict):
        raise ValueError(f"{app}: not an update manifest")
    out = {"version": version, "notes": manifest.get("notes"), "pub_date": manifest.get("pub_date"), "platforms": {}}
    for target, p in manifest["platforms"].items():
        ver, tgt, name = _parts_from_url(p["url"], app)
        if not _safe(ver, tgt, name) or tgt != target or ver != version or not p.get("signature"):
            raise ValueError(f"{app} {target}: unexpected file entry")
        dest = folder() / app / version / target / name
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            fetch(p["url"], part)
            part.replace(dest)
        out["platforms"][target] = {"signature": p["signature"], "file": f"{version}/{target}/{name}",
                                    "bytes": dest.stat().st_size}
    _write_json(folder() / app / "latest.json", out)        # last: stations never see a half-copied release
    _prune(app, version)
    return out


def _prune(app: str, current: str) -> None:
    d = folder() / app

    def key(v: str):
        return tuple(int(x) if x.isdigit() else x for x in re.split(r"[.-]", v))
    vers = sorted((p.name for p in d.iterdir() if p.is_dir()), key=key, reverse=True)
    keep = set(vers[:KEEP]) | {current}
    for v in vers:
        if v not in keep:
            shutil.rmtree(d / v, ignore_errors=True)


def _download(url: str, dest: Path) -> None:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"cache-control": "no-cache"}), timeout=120) as r, \
            open(dest, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)


def sync(apps=APPS) -> dict:
    """Copy the newest release of each app from R2. Offline or not released yet: noted, never raised."""
    res = {}
    with _lock:
        for app in apps:
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{upstream()}/{app}/latest.json",
                                                                   headers={"cache-control": "no-cache"}), timeout=30) as r:
                    m = json.loads(r.read())
                out = _store(app, m, _download)
                _note(app, version=out["version"], platforms=sorted(out["platforms"]), synced=_now(), error=None, source="internet")
                res[app] = {"version": out["version"], "platforms": sorted(out["platforms"])}
            except urllib.error.HTTPError as e:
                if e.code == 404:                        # not published online (yet): normal; a USB copy stays
                    had = _status().get(app, {}).get("version")
                    _note(app, error=None if had else "not published online yet", tried=_now())
                    res[app] = {"version": had} if had else {"error": "not published online yet"}
                else:
                    _note(app, error=f"the update server answered {e.code}", tried=_now())
                    res[app] = {"error": f"the update server answered {e.code}"}
            except Exception as e:                       # offline, bad manifest
                msg = str(getattr(e, "reason", None) or e)
                _note(app, error=msg, tried=_now())
                res[app] = {"error": msg}
    return res


def import_folder(src: Path, apps=APPS) -> dict:
    """A hub with no internet at all: copy a release from a USB stick (the R2 layout, e.g. dist-release/)."""
    src = Path(src)
    res = {}
    with _lock:
        for app in apps:
            mp = src / app / "latest.json"
            if not mp.exists():
                continue
            m = json.loads(mp.read_text(encoding="utf-8"))

            def copy(url, dest, app=app):
                ver, tgt, name = _parts_from_url(url, app)
                shutil.copyfile(src / app / ver / tgt / name, dest)
            out = _store(app, m, copy)
            _note(app, version=out["version"], platforms=sorted(out["platforms"]), synced=_now(), error=None, source="usb")
            res[app] = {"version": out["version"], "platforms": sorted(out["platforms"])}
    if not res:
        raise ValueError(f"no <app>/latest.json in {src} — copy the release folder (as uploaded to R2) onto the stick")
    return res


def manifest(app: str, base_url: str) -> dict | None:
    """The Tauri manifest a station reads, with every URL pointing at this hub."""
    if not _safe(app):
        return None
    p = folder() / app / "latest.json"
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {"version": m["version"], "notes": m.get("notes"), "pub_date": m.get("pub_date"),
            "platforms": {t: {"signature": e["signature"],
                              "url": f"{base_url}/updates/{app}/" + "/".join(urllib.parse.quote(x) for x in e["file"].split("/"))}
                          for t, e in m["platforms"].items()}}


def file(app: str, version: str, target: str, name: str) -> Path | None:
    if not _safe(app, version, target, name) or name.endswith(".part"):
        return None
    p = folder() / app / version / target / name
    return p if p.is_file() else None


def status() -> dict:
    st = _status()
    return {"folder": str(folder()), "upstream": upstream(), "apps": {a: st.get(a, {}) for a in sorted(set(APPS) | set(st))}}


def run_forever(stop: threading.Event | None = None) -> None:
    while True:
        sync()
        if stop is not None and stop.wait(EVERY):
            return
        if stop is None:
            time.sleep(EVERY)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

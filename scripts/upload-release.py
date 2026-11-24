#!/usr/bin/env python3
"""Upload a release to Cloudflare R2 (bucket lexi-updates → updates.lexicoretech.com), for ANY Lexi app.

  R2_ACCOUNT_ID=… R2_ACCESS_KEY_ID=… R2_SECRET_ACCESS_KEY=… [R2_BUCKET=lexi-updates] [R2_KEEP=3] \
      scripts/upload-release.py dist-release <app> [<app> …]

Order matters: every installer (+ .sig) first, each app's latest.json LAST (Cache-Control: no-cache), so a PC
never sees a version whose file is not there yet. Installers get a long cache (each version has its own folder).
Then old versions beyond R2_KEEP (default 3) are deleted — keep 3 so latest.json can be pointed back for a rollback.
R2_ENDPOINT overrides the endpoint (tests).
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from lexi_engine.storage_backends import S3Backend  # noqa: E402  (the engine's own SigV4 client, no boto)


def vkey(v: str):
    return tuple(int(x) if x.isdigit() else x for x in v.replace("-", ".").split("."))


def main(argv):
    out, apps = Path(argv[0]), argv[1:]
    endpoint = os.environ.get("R2_ENDPOINT") or f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    s3 = S3Backend({"id": "r2", "endpoint": endpoint, "bucket": os.environ.get("R2_BUCKET", "lexi-updates"),
                    "region": "auto", "addressing": "path"},
                   os.environ["R2_ACCESS_KEY_ID"], os.environ["R2_SECRET_ACCESS_KEY"])
    keep = int(os.environ.get("R2_KEEP", "3"))
    import hashlib
    for app in apps:
        files = sorted(p for p in (out / app).rglob("*") if p.is_file() and p.name != "latest.json")
        for f in files:
            key = f.relative_to(out).as_posix()
            sha = hashlib.sha256(f.read_bytes()).hexdigest()
            s3.put_file(key, f, sha)
            print("uploaded", key)
    for app in apps:                                  # manifests last
        m = out / app / "latest.json"
        if m.exists():
            import json
            new = json.loads(m.read_text())
            try:     # another OS already published this version: keep its platforms (Windows + macOS + Linux runs)
                old = json.loads(s3.get_bytes(f"{app}/latest.json"))
                if old.get("version") == new.get("version"):
                    new["platforms"] = {**old.get("platforms", {}), **new.get("platforms", {})}
            except Exception:
                pass
            s3._request("PUT", f"{app}/latest.json", headers={"content-type": "application/json",
                                                               "cache-control": "no-cache"},
                        body=json.dumps(new, indent=1).encode()).read()
            print("published", f"{app}/latest.json")
    for app in apps:                                  # retention
        versions = sorted({k.split("/")[1] for k in s3.list(f"{app}/") if k.count("/") >= 3}, key=vkey)
        for old in versions[:-keep] if keep > 0 else []:
            s3.delete_tree(f"{app}/{old}/")
            print("removed old version", f"{app}/{old}/")


if __name__ == "__main__":
    main(sys.argv[1:])

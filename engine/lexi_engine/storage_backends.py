"""Storage backends for AIP replicas: a folder (disk, NAS mount, USB) or an S3-compatible bucket.

Both expose the same key/value view (keys are "/"-separated, relative to the target root):
exists, size, put_file, put_bytes, get_bytes, get_file, sha256, list, link, delete, plus
``atomic_dirs`` — folders can stage an AIP in a temp directory and rename it into place;
buckets cannot rename, so an AIP version is *committed* when its ``tagmanifest-sha256.txt``
(written last) exists. Uncommitted versions are resumed or skipped, never trusted.

S3 (AWS S3, Wasabi, Backblaze B2, MinIO, Ceph…): a dependency-free AWS Signature V4 client.
Every upload carries ``x-amz-checksum-sha256`` so the server rejects a corrupted transfer, and,
when the target sets ``lock_days``, ``x-amz-object-lock-mode`` + ``retain-until-date`` so nobody
(ransomware, a mistaken admin, this app) can delete or overwrite the AIP before then. The bucket
must have Object Lock enabled when it is created (that cannot be added later on AWS).

Secrets never go in archive.json (it is replicated into every AIP): they live in the per-user
``storage-secrets.json`` (mode 0600) under the app's config dir, or in env vars
``LEXI_S3_KEY_<TARGET_ID>`` / ``LEXI_S3_SECRET_<TARGET_ID>``.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import shutil
import stat
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

CHUNK = 1 << 20


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------ secrets

def secrets_path() -> Path:
    base = os.environ.get("LEXI_SECRETS_DIR")
    if base:
        return Path(base) / "storage-secrets.json"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "Lexi Digital Scan" / "storage-secrets.json"
    if os.uname().sysname == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Lexi Digital Scan" / "storage-secrets.json"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lexi-digital-scan" / "storage-secrets.json"


def save_secret(tid: str, access_key: str, secret_key: str) -> None:
    p = secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(p.read_text()) if p.exists() else {}
    data[tid] = {"access_key": access_key, "secret_key": secret_key}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def update_secrets(values: dict) -> None:
    """Merge top-level per-computer settings (e.g. database_url) into the secrets file (0600)."""
    p = secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(p.read_text()) if p.exists() else {}
    data.update(values)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def load_secret(tid: str) -> tuple[str, str]:
    k, s = os.environ.get(f"LEXI_S3_KEY_{tid.upper()}"), os.environ.get(f"LEXI_S3_SECRET_{tid.upper()}")
    if k and s:
        return k, s
    p = secrets_path()
    data = json.loads(p.read_text()) if p.exists() else {}
    if tid not in data:
        raise PermissionError(f"no credentials for storage target {tid} on this computer — enter them in "
                              "Settings → Storage (they are kept per computer, not in the archive)")
    return data[tid]["access_key"], data[tid]["secret_key"]


def forget_secret(tid: str) -> None:
    p = secrets_path()
    if p.exists():
        data = json.loads(p.read_text())
        if data.pop(tid, None) is not None:
            p.write_text(json.dumps(data, indent=1))


# ------------------------------------------------------------------ folder

class FolderBackend:
    kind = "folder"
    atomic_dirs = True

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _p(self, key: str) -> Path:
        return self.root / key

    def describe(self) -> str:
        return str(self.root)

    def reachable(self) -> bool:
        return self.root.is_dir() and os.access(self.root, os.W_OK)

    def usage(self) -> dict:
        du = shutil.disk_usage(self.root)
        return {"free_bytes": du.free, "total_bytes": du.total}

    def exists(self, key: str) -> bool:
        return self._p(key).is_file()

    def size(self, key: str) -> int | None:
        p = self._p(key)
        return p.stat().st_size if p.is_file() else None

    def put_file(self, key: str, src: Path, sha: str) -> None:
        dst = self._p(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(dst.name + ".part")
        shutil.copy2(src, part)          # an interrupted copy leaves only a .part, never a short file
        os.replace(part, dst)
        dst.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)

    def put_bytes(self, key: str, data: bytes) -> None:
        dst = self._p(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(dst.name + ".part")
        part.write_bytes(data)
        os.replace(part, dst)

    def get_bytes(self, key: str) -> bytes:
        return self._p(key).read_bytes()

    def get_file(self, key: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self._p(key), dest)

    def sha256(self, key: str) -> str | None:
        p = self._p(key)
        return _sha_file(p) if p.is_file() else None

    def list(self, prefix: str) -> list[str]:
        base = self._p(prefix)
        if not base.is_dir():
            return []
        return [str(p.relative_to(self.root)).replace(os.sep, "/") for p in base.rglob("*")
                if p.is_file() and not p.name.endswith(".part")]

    def subdirs(self, prefix: str) -> list[str]:
        base = self._p(prefix)
        return sorted(d.name for d in base.iterdir() if d.is_dir()) if base.is_dir() else []

    def link(self, src_key: str, dst_key: str) -> bool:
        """Hard-link an unchanged file from the previous AIP version (no extra space). Falls back to a copy."""
        src, dst = self._p(src_key), self._p(dst_key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dst)
            return True
        except OSError:
            shutil.copy2(src, dst)
            return False

    def delete_tree(self, prefix: str) -> dict:
        p = self._p(prefix)
        if p.exists():
            for f in p.rglob("*"):
                try:
                    f.chmod(stat.S_IRWXU)
                except OSError:
                    pass
            shutil.rmtree(p)
        return {"deleted": True}

    def rename(self, src_prefix: str, dst_prefix: str) -> None:
        self._p(src_prefix).rename(self._p(dst_prefix))

    def locked_until(self, key: str) -> str | None:
        return None


# ------------------------------------------------------------------ S3 (SigV4)

def _q(s: str, safe: str = "-_.~") -> str:
    return urllib.parse.quote(s, safe=safe)


class S3Error(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"S3 {status} {code}: {message}")
        self.status, self.code = status, code


class S3Backend:
    """``t`` = target dict: endpoint, bucket, prefix?, region?, addressing (path|virtual),
    lock_mode (GOVERNANCE|COMPLIANCE), lock_days (0 = no retention), id (for the secret)."""
    kind = "s3"
    atomic_dirs = False

    def __init__(self, t: dict, access_key: str | None = None, secret_key: str | None = None):
        self.t = t
        self.endpoint = t["endpoint"].rstrip("/")
        if "://" not in self.endpoint:
            self.endpoint = "https://" + self.endpoint
        self.bucket = t["bucket"]
        self.prefix = (t.get("prefix") or "").strip("/")
        self.region = t.get("region") or "us-east-1"
        self.addressing = t.get("addressing") or "path"
        self.lock_mode = (t.get("lock_mode") or "GOVERNANCE").upper()
        self.lock_days = int(t.get("lock_days") or 0)
        if access_key is None:
            access_key, secret_key = load_secret(t["id"])
        self.ak, self.sk = access_key, secret_key
        host = urllib.parse.urlparse(self.endpoint).hostname or ""
        handlers = [urllib.request.ProxyHandler({})] if host in ("localhost", "127.0.0.1", "::1") else []
        self.opener = urllib.request.build_opener(*handlers)

    def describe(self) -> str:
        return f"s3://{self.bucket}/{self.prefix}".rstrip("/") + f" @ {self.endpoint}"

    # -- signing
    def _url(self, key: str | None, query: dict | None = None) -> tuple[str, str, str]:
        u = urllib.parse.urlparse(self.endpoint)
        full = "/".join(x for x in (self.prefix, key) if x) if key is not None else None
        if self.addressing == "virtual":
            host = f"{self.bucket}.{u.netloc}"
            path = "/" + (_q(full, "-_.~/") if full else "")
        else:
            host = u.netloc
            path = f"/{_q(self.bucket)}" + ("/" + _q(full, "-_.~/") if full is not None else "")
        qs = "&".join(f"{_q(k)}={_q(str(v))}" for k, v in sorted((query or {}).items()))
        return f"{u.scheme}://{host}{path}" + (f"?{qs}" if qs else ""), host, path, qs  # type: ignore[return-value]

    def _request(self, method: str, key: str | None, query: dict | None = None, headers: dict | None = None,
                 body=None, payload_sha: str | None = None, length: int | None = None, timeout: float = 120):
        url, host, path, qs = self._url(key, query)
        now = dt.datetime.now(dt.timezone.utc)
        amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        if payload_sha is None:
            payload_sha = hashlib.sha256(body if isinstance(body, bytes) else b"").hexdigest()
        h = {"host": host, "x-amz-date": amz_date, "x-amz-content-sha256": payload_sha}
        h.update({k.lower(): str(v) for k, v in (headers or {}).items()})
        if body is not None and "content-type" not in h:   # urllib would send form-encoding, which servers may parse away
            h["content-type"] = "application/octet-stream"
        if length is not None:
            h["content-length"] = str(length)
        elif isinstance(body, bytes):
            h["content-length"] = str(len(body))
        signed = sorted(k for k in h if k != "content-length")
        canon = "\n".join([method, path, qs, "".join(f"{k}:{h[k].strip()}\n" for k in signed), ";".join(signed), payload_sha])
        scope = f"{day}/{self.region}/s3/aws4_request"
        sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon.encode()).hexdigest()])
        k = ("AWS4" + self.sk).encode()
        for part in (day, self.region, "s3", "aws4_request"):
            k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
        h["authorization"] = f"AWS4-HMAC-SHA256 Credential={self.ak}/{scope}, SignedHeaders={';'.join(signed)}, Signature={sig}"
        h.pop("host")
        req = urllib.request.Request(url, data=body, method=method, headers=h)
        try:
            return self.opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raw = e.read() or b""
            code, msg = str(e.code), e.reason
            try:
                x = ET.fromstring(raw)
                code = x.findtext("Code") or code
                msg = x.findtext("Message") or msg
            except ET.ParseError:
                pass
            raise S3Error(e.code, code, str(msg)) from None

    # -- probe
    def reachable(self) -> bool:
        try:
            self._request("GET", None, {"list-type": "2", "max-keys": "1", "prefix": self.prefix}, timeout=8).read()
            return True
        except Exception:
            return False

    def check(self) -> dict:
        """Credentials + bucket work; when lock_days is set, Object Lock must be enabled on the bucket."""
        self._request("GET", None, {"list-type": "2", "max-keys": "1", "prefix": self.prefix}, timeout=15).read()
        lock = None
        try:
            x = ET.fromstring(self._request("GET", None, {"object-lock": ""}, timeout=15).read())
            lock = "".join(x.itertext()).find("Enabled") >= 0
        except S3Error as e:
            if e.status not in (404, 400) and e.code not in ("ObjectLockConfigurationNotFoundError",):
                raise
            lock = False
        if self.lock_days and not lock:
            raise ValueError("this bucket has no Object Lock — create the bucket with Object Lock enabled, "
                             "or set the retention to 0 days")
        return {"object_lock": bool(lock)}

    def usage(self) -> dict:
        return {}

    # -- objects
    def _lock_headers(self) -> dict:
        if not self.lock_days:
            return {}
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=self.lock_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"x-amz-object-lock-mode": self.lock_mode, "x-amz-object-lock-retain-until-date": until}

    def _head(self, key: str) -> dict | None:
        try:
            r = self._request("HEAD", key, headers={"x-amz-checksum-mode": "ENABLED"}, timeout=30)
            return {k.lower(): v for k, v in r.headers.items()}
        except S3Error as e:
            if e.status == 404:
                return None
            raise

    def exists(self, key: str) -> bool:
        return self._head(key) is not None

    def size(self, key: str) -> int | None:
        h = self._head(key)
        return int(h["content-length"]) if h else None

    def stored_sha(self, key: str) -> str | None:
        """The file's SHA-256 as recorded at upload — no download. Our own x-amz-meta-sha256 first
        (also on multipart objects, whose S3 checksum is a composite "xxx-N"), else S3's checksum."""
        h = self._head(key)
        if not h:
            return None
        if h.get("x-amz-meta-sha256"):
            return h["x-amz-meta-sha256"]
        c = h.get("x-amz-checksum-sha256") or ""
        if c and "-" not in c:
            return base64.b64decode(c).hex()
        return None

    # files above this go up in parts (S3's single-PUT limit is 5 GB; parts also make a broken
    # connection cost one part, not the whole file). LEXI_S3_PART_MB / target "part_mb" tune it.
    def _part_size(self) -> int:
        mb = float(os.environ.get("LEXI_S3_PART_MB") or self.t.get("part_mb") or 64)
        return max(int(mb * 1024 * 1024), 5 * 1024 * 1024)

    def put_file(self, key: str, src: Path, sha: str) -> None:
        size = src.stat().st_size
        if size > self._part_size():
            return self._put_multipart(key, src, sha, size)
        hdr = {"x-amz-checksum-sha256": base64.b64encode(bytes.fromhex(sha)).decode(),
               "x-amz-sdk-checksum-algorithm": "SHA256", "content-type": "application/octet-stream",
               "x-amz-meta-sha256": sha, **self._lock_headers()}
        with open(src, "rb") as f:
            self._request("PUT", key, headers=hdr, body=f, payload_sha=sha, length=size, timeout=600).read()

    _NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"

    def _find_upload(self, key: str, sha: str) -> str | None:
        """An unfinished multipart upload of this same file (same SHA-256) to resume."""
        full = "/".join(x for x in (self.prefix, key) if x)
        try:
            x = ET.fromstring(self._request("GET", None, {"uploads": "", "prefix": full}, timeout=60).read())
        except S3Error:
            return None
        for u in x.iter(f"{self._NS}Upload"):
            if u.findtext(f"{self._NS}Key") == full:
                uid = u.findtext(f"{self._NS}UploadId")
                # the upload's metadata is not listed; parts are checked one by one below, so a stale
                # upload of other bytes simply gets its parts replaced
                return uid
        return None

    def _put_multipart(self, key: str, src: Path, sha: str, size: int) -> None:
        part = self._part_size()
        uid = self._find_upload(key, sha)
        done: dict[int, tuple[str, str]] = {}
        if uid:
            try:
                x = ET.fromstring(self._request("GET", key, {"uploadId": uid}, timeout=60).read())
                for p in x.iter(f"{self._NS}Part"):
                    done[int(p.findtext(f"{self._NS}PartNumber"))] = (p.findtext(f"{self._NS}ETag") or "",
                                                                      p.findtext(f"{self._NS}ChecksumSHA256") or "")
            except S3Error:
                uid, done = None, {}
        if not uid:
            hdr = {"x-amz-checksum-algorithm": "SHA256", "content-type": "application/octet-stream",
                   "x-amz-meta-sha256": sha, **self._lock_headers()}
            x = ET.fromstring(self._request("POST", key, {"uploads": ""}, headers=hdr, timeout=60).read())
            uid = x.findtext(f"{self._NS}UploadId")
        parts = []
        with open(src, "rb") as f:
            n = 0
            while True:
                chunk = f.read(part)
                if not chunk:
                    break
                n += 1
                dg = hashlib.sha256(chunk).digest()
                b64 = base64.b64encode(dg).decode()
                if n in done and (done[n][1] == b64 or (not done[n][1] and done[n][0].strip('"') ==
                                                          hashlib.md5(chunk, usedforsecurity=False).hexdigest())):
                    parts.append((n, done[n][0], b64))   # resumed: this part is already there, intact
                    continue
                r = self._request("PUT", key, {"partNumber": str(n), "uploadId": uid}, body=chunk,
                                  headers={"x-amz-checksum-sha256": b64, "x-amz-sdk-checksum-algorithm": "SHA256"},
                                  payload_sha=dg.hex(), timeout=600)
                r.read()
                parts.append((n, r.headers.get("ETag", ""), b64))
        body = ("<CompleteMultipartUpload>" + "".join(
            f"<Part><PartNumber>{n}</PartNumber><ETag>{e}</ETag><ChecksumSHA256>{c}</ChecksumSHA256></Part>"
            for n, e, c in parts) + "</CompleteMultipartUpload>").encode()
        self._request("POST", key, {"uploadId": uid}, body=body, headers={"content-type": "application/xml"},
                      timeout=300).read()
        if self.stored_sha(key) != sha:
            # resumed an older upload of this key (other bytes, other metadata): the parts were replaced, but
            # its metadata wasn't — rewrite it in place (server-side copy, a new object version)
            src = "/" + self.bucket + "/" + "/".join(x for x in (self.prefix, key) if x)
            self._request("PUT", key, headers={"x-amz-copy-source": _q(src, "-_.~/"), "x-amz-metadata-directive": "REPLACE",
                                               "x-amz-meta-sha256": sha, "content-type": "application/octet-stream",
                                               **self._lock_headers()}, timeout=600).read()
            if self.sha256(key) != sha:
                raise RuntimeError(f"multipart upload of {key} does not match its SHA-256 — retry the replication")

    def put_bytes(self, key: str, data: bytes) -> None:
        sha = hashlib.sha256(data).digest()
        hdr = {"x-amz-checksum-sha256": base64.b64encode(sha).decode(), "x-amz-sdk-checksum-algorithm": "SHA256",
               "content-type": "application/octet-stream", "x-amz-meta-sha256": sha.hex(), **self._lock_headers()}
        self._request("PUT", key, headers=hdr, body=data, payload_sha=sha.hex()).read()

    def get_bytes(self, key: str) -> bytes:
        return self._request("GET", key, timeout=300).read()

    def get_file(self, key: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        with self._request("GET", key, timeout=600) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f, CHUNK)
        os.replace(part, dest)

    def sha256(self, key: str) -> str | None:
        """Full fixity: download and hash (the stored checksum alone would not catch bit rot at rest)."""
        h = hashlib.sha256()
        try:
            with self._request("GET", key, timeout=600) as r:
                for b in iter(lambda: r.read(CHUNK), b""):
                    h.update(b)
        except S3Error as e:
            if e.status == 404:
                return None
            raise
        return h.hexdigest()

    def list(self, prefix: str) -> list[str]:
        full = "/".join(x for x in (self.prefix, prefix) if x).rstrip("/") + "/"
        out, token = [], None
        ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
        while True:
            q = {"list-type": "2", "prefix": full}
            if token:
                q["continuation-token"] = token
            x = ET.fromstring(self._request("GET", None, q, timeout=60).read())
            for c in x.iter(f"{ns}Contents"):
                k = c.findtext(f"{ns}Key") or ""
                out.append(k[len(self.prefix) + 1:] if self.prefix else k)
            if (x.findtext(f"{ns}IsTruncated") or "false") != "true":
                return out
            token = x.findtext(f"{ns}NextContinuationToken")

    def subdirs(self, prefix: str) -> list[str]:
        base = prefix.strip("/") + "/" if prefix.strip("/") else ""
        return sorted({k[len(base):].split("/", 1)[0] for k in self.list(prefix) if "/" in k[len(base):]})

    def link(self, src_key: str, dst_key: str) -> bool:
        """Server-side copy (no upload from this computer)."""
        src = "/" + self.bucket + "/" + "/".join(x for x in (self.prefix, src_key) if x)
        self._request("PUT", dst_key, headers={"x-amz-copy-source": _q(src, "-_.~/"),
                                               "x-amz-checksum-algorithm": "SHA256",
                                               "x-amz-sdk-checksum-algorithm": "SHA256", **self._lock_headers()},
                      timeout=600).read()
        return False

    def locked_until(self, key: str) -> str | None:
        h = self._head(key) or {}
        u = h.get("x-amz-object-lock-retain-until-date")
        if u and dt.datetime.fromisoformat(u.replace("Z", "+00:00")) > dt.datetime.now(dt.timezone.utc):
            return u
        return None

    def delete_tree(self, prefix: str) -> dict:
        """Delete an old AIP version. Objects under Object Lock retention are left (S3 refuses anyway)."""
        keys = self.list(prefix)
        locked = [k for k in keys[:1] if self.locked_until(k)]
        if locked:
            return {"deleted": False, "locked_until": self.locked_until(locked[0])}
        for k in keys:
            self._request("DELETE", k).read()
        return {"deleted": True}


def backend_for(t: dict):
    if t.get("kind") == "s3":
        return S3Backend(t)
    return FolderBackend(t["path"])

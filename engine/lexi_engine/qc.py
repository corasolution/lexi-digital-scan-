"""Quality-control workflow.

  draft ──submit──▶ qc ──approve──▶ approved ──publish──▶ published
    ▲                │
    └────reject──────┘  (reason required)

* submit (operator): runs the automated checks and stores them; blocking failures stop the submit
  unless the operator overrides with a note.
* approve / reject (approver): FOUR-EYES — the approver may not be the person who submitted
  (unless the archive is unmanaged, i.e. one-person mode with no operators).
* publish happens on export/push of an approved item.
* Archive setting `qc_required` (archive.json): when on, export/push only accept approved/published
  items. It is on by default once operators exist.
Every transition is a PREMIS event (validation / metadata modification).

Automated checks
  page_count     actual pages vs the expected count entered at capture (catalogue record / colophon)
  duplicates     perceptual dHash, Hamming distance ≤ 6 between any two pages (double capture)
  blank          near-uniform page (std < 6 after downscale) — intended blanks can be acknowledged
  blurry         variance of Laplacian on the downscaled page < BLUR
  page_numbers   OCR'd page numbers (Arabic or Khmer ០–៩ digits in the top/bottom lines) that skip
                 or repeat — a missed or doubled leaf
  metadata       required fields present
  duplicate_item the first pages look like another item's first pages (v1.19: the same book captured
                 twice, e.g. offline on two stations) — a warning for a cataloguer, never merged
  grade          pages that are access-grade when the item is meant to hold masters
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import cv2
import numpy as np

from . import premis
from .catalog import now

BLUR = 45.0
DUP_HAMMING = 6
ITEM_DUP_HAMMING = 24      # of 256 bits, across items: a re-shot page measured 11–19 (shift, light), different pages 95+
ITEM_DUP_PAGES = 3         # compare the first 3 original pages
ITEM_DUP_BACKFILL = 300    # older pages without a cached hash: at most this many hashed per check
KHMER_DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
STATUSES = ("draft", "qc", "approved", "published")


# ------------------------------------------------------------------ settings

def settings(cat) -> dict:
    from . import auth

    p = cat.root / "archive.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    from . import licence
    s.setdefault("qc_required", auth.managed(cat))
    s.setdefault("require_masters", False)
    if not licence.has("qc"):
        # QC is Pro; without it nothing waits for an approval nobody can give — export always works
        s["qc_required_saved"] = s["qc_required"]
        s["qc_required"] = False
        s["require_masters"] = False
    return s


def set_settings(cat, **kw) -> dict:
    p = cat.root / "archive.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    s.update({k: v for k, v in kw.items() if v is not None})
    p.write_text(json.dumps(s, indent=2))
    return settings(cat)


# ------------------------------------------------------------------ checks

def _small_gray(path: str, w: int = 512) -> np.ndarray | None:
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    s = w / img.shape[1]
    return cv2.resize(img, (w, max(1, int(img.shape[0] * s))), interpolation=cv2.INTER_AREA)


def dhash(g: np.ndarray) -> int:
    d = cv2.resize(g, (17, 16), interpolation=cv2.INTER_AREA)
    bits = (d[:, 1:] > d[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def file_hash(cat, row) -> int | None:
    """dHash of an original page, cached in files.extra.dhash (hex)."""
    extra = json.loads(row["extra"] or "{}") if isinstance(row["extra"], str) else (row["extra"] or {})
    if extra.get("dhash"):
        return int(extra["dhash"], 16)
    g = _small_gray(str(cat.abs(extra.get("display") or row["path"])))
    if g is None:
        return None
    h = dhash(g)
    cat.update_file_extra(row["id"], {"dhash": f"{h:064x}"}, merge=True)
    return h


def item_duplicates(cat, item_id: str) -> list[dict]:
    """Other items whose first original pages match this item's first pages (same type)."""
    with cat.conn() as c:
        it = c.execute("SELECT type FROM items WHERE id=?", (item_id,)).fetchone()
        if not it or it["type"] == "object":
            return []
        rows = c.execute(
            "SELECT f.id, f.seq, f.path, f.extra, v.item_id, i.accession, i.title FROM files f "
            "JOIN versions v ON v.id = f.version_id JOIN items i ON i.id = v.item_id "
            "WHERE v.number = 1 AND f.role = 'page' AND f.seq <= ? AND i.type = ? ORDER BY v.item_id, f.seq",
            (ITEM_DUP_PAGES, it["type"])).fetchall()
    mine = [h for h in (file_hash(cat, r) for r in rows if r["item_id"] == item_id) if h is not None]
    if not mine:
        return []
    others: dict[str, dict] = {}
    budget = ITEM_DUP_BACKFILL
    for r in rows:
        if r["item_id"] == item_id:
            continue
        cached = '"dhash"' in (r["extra"] or "")
        if not cached:
            if budget <= 0:
                continue
            budget -= 1
        h = file_hash(cat, r)
        if h is None:
            continue
        o = others.setdefault(r["item_id"], {"item_id": r["item_id"], "accession": r["accession"],
                                             "title": r["title"], "hashes": []})
        o["hashes"].append(h)
    need = min(2, len(mine))
    out = []
    for o in others.values():
        hs = o.pop("hashes")
        hit = sum(1 for a in mine if any(bin(a ^ b).count("1") <= ITEM_DUP_HAMMING for b in hs))
        if hit >= need:
            out.append({**o, "matched": hit, "of": len(mine)})
    return sorted(out, key=lambda d: -d["matched"])


def page_number(text: str | None) -> int | None:
    """A number standing alone on one of the first/last two lines (running head/foot)."""
    if not text:
        return None
    lines = [ln.strip() for ln in text.translate(KHMER_DIGITS).splitlines() if ln.strip()]
    for ln in lines[:2] + lines[-2:]:
        m = re.fullmatch(r"[-–—\s\[(]*(\d{1,4})[-–—\s\])]*", ln)
        if m:
            return int(m.group(1))
    return None


def _latest_pages(item: dict) -> list[dict]:
    for v in reversed(item["versions"]):
        if v["pages"]:
            return v["pages"]
    return []


def run_checks(cat, item: dict, expected: int | None) -> dict:
    from .export import missing_required

    orig = item["versions"][0]["pages"]
    pages = _latest_pages(item)
    res: dict = {"at": now(), "pages": len(pages), "originals": len(orig)}
    issues: list[dict] = []
    if item["type"] == "object":
        has_model = any(d["role"] == "model" for v in item["versions"] for d in v["derivatives"])
        if not has_model:
            issues.append({"check": "model", "severity": "error", "message": "no 3D model yet"})
    else:
        if expected and len(pages) != expected:
            issues.append({"check": "page_count", "severity": "error",
                           "message": f"{len(pages)} pages, expected {expected}"})
        hashes, ack = [], set((item["metadata"].get("qc_ack") or {}).get("blank", []))
        for p in pages:
            g = _small_gray(p["display_path"])
            if g is None:
                issues.append({"check": "decode", "severity": "error", "page": p["seq"], "message": "cannot decode"})
                continue
            hashes.append((p["seq"], dhash(g)))
            if g.std() < 6 and p["seq"] not in ack:
                issues.append({"check": "blank", "severity": "warning", "page": p["seq"], "message": "page looks blank"})
            else:
                sharp = float(cv2.Laplacian(g, cv2.CV_64F).var())
                if sharp < BLUR:
                    issues.append({"check": "blurry", "severity": "warning", "page": p["seq"],
                                   "message": f"page may be out of focus (sharpness {sharp:.0f})"})
        for i in range(len(hashes)):
            for j in range(i + 1, len(hashes)):
                if bin(hashes[i][1] ^ hashes[j][1]).count("1") <= DUP_HAMMING:
                    issues.append({"check": "duplicates", "severity": "error", "page": hashes[j][0],
                                   "message": f"page {hashes[j][0]} looks identical to page {hashes[i][0]}"})
        nums = [(p["seq"], page_number(p["ocr_text"])) for p in pages]
        nums = [(s, n) for s, n in nums if n is not None]
        for (s1, n1), (s2, n2) in zip(nums, nums[1:]):
            step = n2 - n1
            span = s2 - s1
            if step != span:
                kind = "repeats" if step <= 0 else "skips"
                issues.append({"check": "page_numbers", "severity": "warning", "page": s2,
                               "message": f"printed page number {kind}: {n1} → {n2} across {span} page(s)"})
        for d in item_duplicates(cat, item["id"]):
            issues.append({"check": "duplicate_item", "severity": "warning", "item": d["item_id"],
                           "message": f"first pages look the same as {d['accession']}"
                                      f"{' (' + d['title'] + ')' if d['title'] else ''}: {d['matched']} of {d['of']} — "
                                      "the same item captured twice?"})
        if settings(cat)["require_masters"]:
            acc = [p["seq"] for p in orig if (p["extra"] or {}).get("grade") != "master"]
            if acc:
                issues.append({"check": "grade", "severity": "error",
                               "message": f"{len(acc)} original page(s) are access-grade, not masters: {acc[:10]}"})
    from .edtf import parse as _edtf

    if item["metadata"].get("date") and not _edtf(item["metadata"]["date"])["valid"]:
        issues.append({"check": "metadata", "severity": "warning",
                       "message": f"date “{item['metadata']['date']}” is not EDTF (e.g. 1998, 1998-05, 1966?, 196X, 1979/1998)"})
    for m in missing_required(item["metadata"]):
        issues.append({"check": "metadata", "severity": "error", "message": f"{m} missing"})
    res["issues"] = issues
    res["errors"] = sum(1 for i in issues if i["severity"] == "error")
    res["warnings"] = len(issues) - res["errors"]
    return res


# ------------------------------------------------------------------ workflow

def get(cat, item_id: str) -> dict:
    with cat.conn() as c:
        r = c.execute("SELECT * FROM qc WHERE item_id=?", (item_id,)).fetchone()
        st = c.execute("SELECT status FROM items WHERE id=?", (item_id,)).fetchone()["status"]
        names = {o["id"]: o["name"] for o in c.execute("SELECT id, name FROM operators")}
    d = dict(r) if r else {"item_id": item_id, "expected_pages": None, "checks": "{}"}
    d["submitted_by_name"] = names.get(d.get("submitted_by"), d.get("submitted_by"))
    d["reviewed_by_name"] = names.get(d.get("reviewed_by"), d.get("reviewed_by"))
    d["checks"] = json.loads(d["checks"] or "{}")
    d["status"] = st
    return d


def _set_status(cat, item_id: str, status: str, **fields) -> None:
    with cat.conn() as c:
        c.execute("UPDATE items SET status=?, updated_at=? WHERE id=?", (status, now(), item_id))
        c.execute("INSERT OR IGNORE INTO qc(item_id) VALUES (?)", (item_id,))
        for k, v in fields.items():
            c.execute(f"UPDATE qc SET {k}=? WHERE item_id=?", (v, item_id))


def set_expected(cat, item_id: str, pages: int | None) -> dict:
    with cat.conn() as c:
        c.execute("INSERT OR IGNORE INTO qc(item_id) VALUES (?)", (item_id,))
        c.execute("UPDATE qc SET expected_pages=? WHERE item_id=?", (pages, item_id))
    return get(cat, item_id)


def check(cat, item_id: str) -> dict:
    q = get(cat, item_id)
    res = run_checks(cat, cat.get_item(item_id), q["expected_pages"])
    with cat.conn() as c:
        c.execute("INSERT OR IGNORE INTO qc(item_id) VALUES (?)", (item_id,))
        c.execute("UPDATE qc SET checks=? WHERE item_id=?", (json.dumps(res, ensure_ascii=False), item_id))
    return res


def _actor() -> dict:
    return premis.ACTOR.get() or {}


def submit(cat, item_id: str, override_note: str | None = None) -> dict:
    q = get(cat, item_id)
    if q["status"] not in ("draft",):
        raise ValueError(f"item is {q['status']}, only drafts can be submitted")
    res = check(cat, item_id)
    if res["errors"] and not override_note:
        raise ValueError(f"{res['errors']} QC error(s): " + "; ".join(i["message"] for i in res["issues"] if i["severity"] == "error")
                         + " — fix them or submit with an override note")
    a = _actor()
    _set_status(cat, item_id, "qc", submitted_by=a.get("id") or a.get("name"), submitted_at=now(),
                reviewed_by=None, reviewed_at=None, decision=None, reason=override_note)
    premis.record(cat, premis.VALIDATION, item_id,
                  f"automated QC on submit: {res['errors']} error(s), {res['warnings']} warning(s)"
                  + (f"; override: {override_note}" if override_note else ""),
                  "success" if not res["errors"] else "warning", res["issues"] or None)
    return get(cat, item_id)


def _review(cat, item_id: str, decision: str, reason: str | None) -> dict:
    from . import auth

    q = get(cat, item_id)
    if q["status"] != "qc":
        raise ValueError(f"item is {q['status']}, not waiting for QC")
    a = _actor()
    me = a.get("id") or a.get("name")
    if auth.managed(cat) and me and me == q.get("submitted_by"):
        raise PermissionError("four-eyes rule: someone other than the submitter must review this item")
    if decision == "rejected" and not (reason or "").strip():
        raise ValueError("a reason is required to reject")
    _set_status(cat, item_id, "approved" if decision == "approved" else "draft",
                reviewed_by=me, reviewed_at=now(), decision=decision, reason=reason)
    premis.record(cat, premis.VALIDATION, item_id, f"QC review: {decision}" + (f" — {reason}" if reason else ""),
                  "success" if decision == "approved" else "failure")
    return get(cat, item_id)


def approve(cat, item_id: str, note: str | None = None) -> dict:
    return _review(cat, item_id, "approved", note)


def reject(cat, item_id: str, reason: str) -> dict:
    return _review(cat, item_id, "rejected", reason)


def mark_published(cat, item_ids: list[str]) -> None:
    for iid in item_ids:
        if get(cat, iid)["status"] == "approved":
            _set_status(cat, iid, "published")


def reopen(cat, item_id: str, reason: str) -> dict:
    """Approved/published item needs changes → back to draft (records why)."""
    if not (reason or "").strip():
        raise ValueError("a reason is required")
    _set_status(cat, item_id, "draft", decision="reopened", reason=reason)
    premis.record(cat, premis.METADATA_MODIFICATION, item_id, f"reopened for changes — {reason}")
    return get(cat, item_id)


def gate(cat, item_ids: list[str]) -> list[str]:
    """Problems that stop export when QC is required."""
    if not settings(cat)["qc_required"]:
        return []
    out = []
    with cat.conn() as c:
        for iid in item_ids:
            r = c.execute("SELECT accession, status FROM items WHERE id=?", (iid,)).fetchone()
            if r["status"] not in ("approved", "published"):
                out.append(f"{r['accession']} is {r['status']}, not approved")
    return out


def queue(cat, status: str = "qc") -> list[dict]:
    with cat.conn() as c:
        rows = c.execute("SELECT i.id, i.accession, i.title, i.type, i.status, COALESCE(o.name, q.submitted_by) AS submitted_by, "
                         "q.submitted_at, q.checks, q.reason FROM items i LEFT JOIN qc q ON q.item_id=i.id "
                         "LEFT JOIN operators o ON o.id=q.submitted_by WHERE i.status=? ORDER BY q.submitted_at",
                         (status,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        ch = json.loads(d.pop("checks") or "{}")
        d["errors"], d["warnings"] = ch.get("errors", 0), ch.get("warnings", 0)
        out.append(d)
    return out

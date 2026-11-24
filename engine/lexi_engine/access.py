"""Access control for sensitive material, and redaction as a new version.

Item metadata (local fields):
  access_level   open | restricted | closed
                   open        everything may be exported / published
                   restricted  the catalogue record is public; files leave the archive ONLY from a
                               redacted version (else the item is exported metadata-only)
                   closed      nothing leaves the archive (export refuses the item)
  access_until   embargo end (YYYY or YYYY-MM-DD). After it, the item is treated as open.
  access_reason  why (personal data, security, donor agreement…) → MARC 506 $a, EAD accessrestrict

Redaction: rectangles per page (normalised x, y, w, h) are burned in as solid black on a copy of
the source version's pages → a NEW version (kind "edited", label "Redacted", params.redaction).
The original and every earlier version stay untouched in the archive. Any version derived from a
redacted version (enhance, OCR) is redacted too — export walks the parent chain.
"""
from __future__ import annotations

import datetime as dt
import re

import numpy as np

from . import premis

LEVELS = ("open", "restricted", "closed")
REDACTION = "redaction"  # PREMIS event type


def effective(md: dict, today: dt.date | None = None) -> dict:
    lvl = (md.get("access_level") or "open").lower()
    if lvl not in LEVELS:
        lvl = "open"
    until = (md.get("access_until") or "").strip()
    expired = False
    if lvl != "open" and until:
        import calendar

        m = re.match(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$", until[:10])
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2) or 12), m.group(3)
            end = dt.date(y, mo, int(d) if d else calendar.monthrange(y, mo)[1])
            expired = (today or dt.date.today()) > end
    return {"level": "open" if expired else lvl, "declared": lvl, "until": until or None, "expired": expired,
            "reason": md.get("access_reason")}


def is_redacted(item: dict, version: dict) -> bool:
    by_id = {v["id"]: v for v in item["versions"]}
    v = version
    while v:
        if (v.get("params") or {}).get("redaction"):
            return True
        v = by_id.get(v.get("parent_version_id"))
    return False


def export_version(item: dict, prefer_ai: bool = False) -> tuple[dict | None, str]:
    """(version to export files from, mode) where mode is full | metadata-only | refused."""
    acc = effective(item["metadata"])
    faithful = [x for x in item["versions"] if x["kind"] != "ai-restored"]
    pool = item["versions"] if prefer_ai else faithful
    if acc["level"] == "closed":
        return None, "refused"
    if acc["level"] == "open":
        return pool[-1], "full"
    red = [v for v in pool if is_redacted(item, v)]
    return (red[-1], "full") if red else (pool[-1], "metadata-only")


def redact(cat, item_id: str, regions: dict, from_version: int | None = None, reason: str = "") -> dict:
    from .ops import load_bgr, save_bgr

    if not (reason or "").strip():
        raise ValueError("a reason is required for a redaction")
    item = cat.get_item(item_id)
    src = next((v for v in item["versions"] if v["number"] == from_version), None) if from_version else \
        [v for v in item["versions"] if v["kind"] != "ai-restored"][-1]
    if not src or not src["pages"]:
        raise ValueError("source version has no pages")
    regs = {int(k): v for k, v in (regions or {}).items() if v}
    if not regs:
        raise ValueError("draw at least one redaction box")
    bad = [k for k in regs if k not in {p["seq"] for p in src["pages"]}]
    if bad:
        raise ValueError(f"pages {bad} are not in version {src['number']}")
    for boxes in regs.values():
        for b in boxes:
            if len(b) != 4 or not all(0 <= x <= 1 for x in b) or b[2] <= 0 or b[3] <= 0:
                raise ValueError("boxes are [x, y, width, height] in 0..1")
    nv = cat.new_version(item_id, "edited", "Redacted", src["number"],
                         {"redaction": {"reason": reason.strip(), "from_version": src["number"],
                                        "regions": {str(k): v for k, v in regs.items()},
                                        "pages_redacted": sorted(regs)}})
    out = cat.version_dir(item_id, nv["number"]) / "pages"
    n_boxes = 0
    for p in src["pages"]:
        img = load_bgr(p["path"])
        h, w = img.shape[:2]
        for x, y, bw, bh in regs.get(p["seq"], []):
            x0, y0 = int(np.floor(x * w)), int(np.floor(y * h))
            x1, y1 = int(np.ceil((x + bw) * w)), int(np.ceil((y + bh) * h))
            img[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = 0
            n_boxes += 1
        # every page is re-encoded (no EXIF/XMP or embedded thumbnails survive from the source)
        ext = ".tif" if p["path"].lower().endswith((".tif", ".tiff")) else ".png" if p["path"].lower().endswith(".png") else ".jpg"
        dest = out / f"{p['seq']:04d}{ext}"
        ww, hh = save_bgr(img, dest)
        extra = {"from_file": p["id"], "from_seq": p["seq"], "redacted": p["seq"] in regs}
        if ext == ".tif":  # the UI can't show TIFF: add a JPEG display copy, like originals get
            disp = cat.version_dir(item_id, nv["number"]) / "display" / f"{p['seq']:04d}.jpg"
            save_bgr(img, disp, quality=88)
            extra["display"] = cat.rel(disp)
        cat.add_file(nv["id"], "page", dest, seq=p["seq"], width=ww, height=hh, extra=extra)
    premis.record(cat, REDACTION, item_id, f"version {nv['number']} = v{src['number']} with {n_boxes} area(s) on "
                  f"{len(regs)} page(s) blacked out — {reason.strip()}", version_id=nv["id"])
    return cat.get_item(item_id)

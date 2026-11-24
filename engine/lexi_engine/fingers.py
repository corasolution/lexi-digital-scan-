"""Finger removal: fingers holding a book or a page open, filled in from the surrounding page.

detect   skin-coloured areas that come in from the page edge (fingers enter from outside the page;
         skin-like colours printed on a cover — a cartoon's face — do not touch the edge). The page's
         own paper is the reference, so a warm or yellowed page is never read as skin, and skin must be
         redder than gold / tan print (Lab a* ≥ 141, hue ≤ 13°). Tuned on real covers held to a webcam
         (25 Nov 2026); clean pages and the test fixtures give no regions.
remove   a NEW version (kind "edited", label "Fingers removed"): inside each box the skin is filled
         (OpenCV Telea inpainting at ≤ 1200 px, blended in at full size); a box with no skin in it — one
         the user drew over something else — is filled whole. The source version is never changed.

What was under a finger is not recovered: the fill invents plausible paper / colour. Fine for margins
and plain areas; over text the words stay missing — re-shoot for archival masters.
Use it on a cropped (enhanced) version: on a full camera frame the hand and arm reach well beyond the
page and are filled as one big area.
"""
from __future__ import annotations

import cv2
import numpy as np

from . import premis

MAX_SHARE = 0.25  # a skin area larger than this share of the page is not a finger (a face, a whole hand)
MIN_SHARE = 0.002


def _skin(img: np.ndarray) -> np.ndarray:
    ycc = cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    a = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)[..., 1].astype(np.int16)
    cr, cb = ycc[..., 1].astype(np.int16), ycc[..., 2].astype(np.int16)
    h, s, v = (hsv[..., i].astype(np.int16) for i in range(3))
    bright = ycc[..., 0] >= np.percentile(ycc[..., 0], 50)  # the paper: the page's brighter half
    p_cr, p_s = float(np.median(cr[bright])), float(np.median(s[bright]))
    m = ((cr >= max(140, p_cr + 10)) & (cr <= 180) & (cb >= 77) & (cb <= 127) & (s >= max(60, p_s + 30))
         & (v >= 50) & ((h <= 13) | (h >= 168)) & (a >= 141))
    return m.astype(np.uint8) * 255


def detect_mask(img: np.ndarray) -> tuple[np.ndarray, list[list[float]]]:
    """Full-size 0/255 mask of the fingers and their boxes [x, y, w, h] in 0..1."""
    H, W = img.shape[:2]
    s = min(1.0, 900.0 / max(H, W))
    sm = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
    h, w = sm.shape[:2]
    m = _skin(cv2.GaussianBlur(sm, (5, 5), 0))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m)
    keep = np.zeros_like(m)
    boxes = []
    edge = max(3, int(0.015 * max(h, w)))
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        touches = x <= edge or y <= edge or x + bw >= w - edge or y + bh >= h - edge
        if touches and MIN_SHARE * h * w < area < MAX_SHARE * h * w:
            keep[lab == i] = 255
            pad = 0.01
            boxes.append([round(max(0.0, x / w - pad), 4), round(max(0.0, y / h - pad), 4),
                          round(min(1.0, (x + bw) / w + pad) - max(0.0, x / w - pad), 4),
                          round(min(1.0, (y + bh) / h + pad) - max(0.0, y / h - pad), 4)])
    keep = cv2.dilate(keep, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))  # nail edges, soft shadow
    return cv2.resize(keep, (W, H), interpolation=cv2.INTER_NEAREST), boxes


def _box_mask(img: np.ndarray, auto: np.ndarray, boxes: list) -> np.ndarray:
    """What to fill: the skin inside each box, or the whole box when it holds no skin."""
    H, W = img.shape[:2]
    out = np.zeros((H, W), np.uint8)
    for x, y, bw, bh in boxes:
        x0, y0 = max(0, int(np.floor(x * W))), max(0, int(np.floor(y * H)))
        x1, y1 = min(W, int(np.ceil((x + bw) * W))), min(H, int(np.ceil((y + bh) * H)))
        if x1 <= x0 or y1 <= y0:
            continue
        part = auto[y0:y1, x0:x1]
        out[y0:y1, x0:x1] = np.maximum(out[y0:y1, x0:x1], part if cv2.countNonZero(part) else 255)
    return out


def fill(img: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Inpaint the mask from its surroundings (at ≤ 1200 px for speed), blended in at full size."""
    if not cv2.countNonZero(mask):
        return img
    H, W = img.shape[:2]
    s = min(1.0, 1200.0 / max(H, W))
    sm = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
    ms = cv2.resize(mask, sm.shape[1::-1], interpolation=cv2.INTER_NEAREST) if s < 1 else mask
    r = cv2.inpaint(sm, ms, max(3, int(0.01 * max(sm.shape[:2]))), cv2.INPAINT_TELEA)
    big = cv2.resize(r, (W, H), interpolation=cv2.INTER_CUBIC) if s < 1 else r
    a = cv2.GaussianBlur(mask, (0, 0), max(2.0, 0.004 * max(H, W))).astype(np.float32) / 255.0
    a = np.maximum(a, (mask > 0).astype(np.float32))[..., None]
    return (img.astype(np.float32) * (1 - a) + big.astype(np.float32) * a).round().astype(np.uint8)


def _source(item: dict, from_version: int | None) -> dict:
    src = next((v for v in item["versions"] if v["number"] == from_version), None) if from_version else \
        [v for v in item["versions"] if v["kind"] != "ai-restored"][-1]
    if not src or not src["pages"]:
        raise ValueError("source version has no pages")
    return src


def detect(cat, item_id: str, from_version: int | None = None) -> dict:
    """Boxes of the fingers found on each page of a version: {version, pages: {seq: [[x,y,w,h]…]}}."""
    from .ops import load_bgr

    src = _source(cat.get_item(item_id), from_version)
    pages = {}
    for p in src["pages"]:
        _, boxes = detect_mask(load_bgr(p["path"]))
        if boxes:
            pages[str(p["seq"])] = boxes
    return {"version": src["number"], "pages": pages}


def remove(cat, item_id: str, regions: dict, from_version: int | None = None) -> dict:
    """New "Fingers removed" version of `from_version` (default: the latest non-AI one)."""
    from .ops import load_bgr, save_bgr

    item = cat.get_item(item_id)
    src = _source(item, from_version)
    regs = {int(k): v for k, v in (regions or {}).items() if v}
    if not regs:
        raise ValueError("mark at least one area to fill")
    bad = [k for k in regs if k not in {p["seq"] for p in src["pages"]}]
    if bad:
        raise ValueError(f"pages {bad} are not in version {src['number']}")
    for boxes in regs.values():
        for b in boxes:
            if len(b) != 4 or not all(0 <= x <= 1 for x in b) or b[2] <= 0 or b[3] <= 0:
                raise ValueError("boxes are [x, y, width, height] in 0..1")
    nv = cat.new_version(item_id, "edited", "Fingers removed", src["number"],
                         {"fingers": {"from_version": src["number"], "regions": {str(k): v for k, v in regs.items()},
                                      "pages": sorted(regs), "method": "skin mask in each box (whole box if none), "
                                                                       "OpenCV Telea inpainting"}})
    out = cat.version_dir(item_id, nv["number"]) / "pages"
    filled_pages, share = 0, []
    for p in src["pages"]:
        img = load_bgr(p["path"])
        extra = {"from_file": p["id"], "from_seq": p["seq"], "fingers_removed": p["seq"] in regs}
        if p["seq"] in regs:
            auto, _ = detect_mask(img)
            mask = _box_mask(img, auto, regs[p["seq"]])
            img = fill(img, mask)
            filled_pages += 1
            pct = round(100.0 * cv2.countNonZero(mask) / mask.size, 2)
            share.append(pct)
            extra["filled_pct"] = pct
        ext = ".tif" if p["path"].lower().endswith((".tif", ".tiff")) else ".png" if p["path"].lower().endswith(".png") else ".jpg"
        dest = out / f"{p['seq']:04d}{ext}"
        ww, hh = save_bgr(img, dest)
        if ext == ".tif":  # the UI can't show TIFF: a JPEG display copy, like originals get
            disp = cat.version_dir(item_id, nv["number"]) / "display" / f"{p['seq']:04d}.jpg"
            save_bgr(img, disp, quality=88)
            extra["display"] = cat.rel(disp)
        cat.add_file(nv["id"], "page", dest, seq=p["seq"], width=ww, height=hh, extra=extra)
    premis.record(cat, premis.CREATION, item_id, f"version {nv['number']} created from v{src['number']} "
                  f"(fingers removed on {filled_pages} page(s), {sum(share):.1f} % of the page area filled in)",
                  version_id=nv["id"], outcome_detail={"fingers": {str(k): v for k, v in regs.items()}})
    return cat.get_item(item_id)

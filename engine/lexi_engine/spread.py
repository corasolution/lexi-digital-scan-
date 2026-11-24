"""Bound books: split two-page spreads at the gutter, and flatten page curl.

split_spread(img)  → [left, right] or [img] when it isn't a spread.
   A spread is wider than tall (two portrait pages) and has a gutter: a vertical band near the
   middle that is darker (binding shadow) and/or nearly free of ink. We score columns in the
   central 30–70 % by smoothed brightness + ink density and cut at the best one.

dewarp(img)  → (flattened, report)
   Text-line straightening: lines on a curled page bend into curves. We trace each text line's
   centre (ink rows per column), fit a smooth curve to it, and build a vertical displacement
   field (interpolated between lines) that maps every curve back to a straight line. A cheap,
   robust 2D model of the cylinder: it fixes the curl that hurts OCR the most, without
   camera calibration. Pages with too few text lines (photos, plates) are returned unchanged.
"""
from __future__ import annotations

import cv2
import numpy as np


def _ink(gray: np.ndarray) -> np.ndarray:
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 41, 18)


def find_gutter(img: np.ndarray) -> tuple[int | None, dict]:
    h, w = img.shape[:2]
    info = {"aspect": round(w / h, 3)}
    if w / h < 1.15:
        return None, {**info, "reason": "not wider than tall"}
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    small_w = 800
    s = small_w / w
    g = cv2.resize(gray, (small_w, max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    bright = g.mean(axis=0).astype(np.float64)
    ink = (_ink(g) > 0).mean(axis=0).astype(np.float64)
    k = max(5, small_w // 80) | 1
    bright = np.convolve(bright, np.ones(k) / k, mode="same")
    ink = np.convolve(ink, np.ones(k) / k, mode="same")
    lo, hi = int(small_w * 0.30), int(small_w * 0.70)
    # normalise both cues over the search band and combine: darker + emptier = gutter
    b = bright[lo:hi]
    i = ink[lo:hi]
    bn = (b - b.min()) / (np.ptp(b) + 1e-6)
    inn = (i - i.min()) / (np.ptp(i) + 1e-6)
    # text columns are inky; the gutter is a low-ink valley between two inky regions
    score = 0.5 * bn + 0.5 * inn
    j = int(np.argmin(score))
    x = lo + j
    # confidence: valley must be clearly emptier/darker than the page bodies either side
    left_body = ink[int(small_w * 0.10):int(small_w * 0.40)].mean()
    right_body = ink[int(small_w * 0.60):int(small_w * 0.90)].mean()
    valley_ink = ink[max(0, x - k):x + k].mean()
    shadow = bright[int(small_w * 0.1):int(small_w * 0.9)].mean() - bright[x]
    confident = (valley_ink < 0.5 * min(left_body, right_body) and min(left_body, right_body) > 0.01) or shadow > 18
    info.update({"gutter_x": int(x / s), "valley_ink": round(float(valley_ink), 4),
                 "body_ink": round(float(min(left_body, right_body)), 4), "shadow": round(float(shadow), 1),
                 "confident": bool(confident)})
    return (int(x / s) if confident else None), info


def split_spread(img: np.ndarray, overlap_pct: float = 0.5) -> tuple[list[np.ndarray], dict]:
    x, info = find_gutter(img)
    if x is None:
        return [img], {**info, "split": False}
    h, w = img.shape[:2]
    pad = int(w * overlap_pct / 100)
    left = img[:, : min(w, x + pad)]
    right = img[:, max(0, x - pad):]
    return [left, right], {**info, "split": True}


# ------------------------------------------------------------------ dewarp

def _text_lines(gray: np.ndarray):
    """Connected horizontal text-line blobs as (mask, x0, x1) with enough width."""
    h, w = gray.shape
    bw = _ink(gray)
    # merge characters into line blobs: wide horizontal close, small vertical
    kx = max(15, w // 40)
    blob = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, 3)))
    blob = cv2.morphologyEx(blob, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kx // 2, 2)))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(blob, 8)
    lines = []
    for i in range(1, n):
        x, y, bw_, bh, area = stats[i]
        if bw_ < w * 0.25 or bh > h * 0.08 or bh < 4 or bw_ / max(bh, 1) < 6:
            continue
        lines.append((labels[y:y + bh, x:x + bw_] == i, x, y, bw_, bh))
    return lines


def dewarp(img: np.ndarray, min_lines: int = 5, max_shift_pct: float = 6.0) -> tuple[np.ndarray, dict]:
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    lines = _text_lines(gray)
    report: dict = {"lines": len(lines)}
    if len(lines) < min_lines:
        return img, {**report, "applied": False, "reason": "too few text lines"}
    # per line: centre y for each column, fit a cubic, measure its deviation from its own chord
    xs_grid = np.arange(w, dtype=np.float32)
    samples_y, samples_dev = [], []
    curvature = []
    for mask, x0, y0, lw, lh in lines:
        cols = np.where(mask.any(axis=0))[0]
        if len(cols) < lw * 0.5:
            continue
        ys = np.array([np.mean(np.where(mask[:, c])[0]) for c in cols]) + y0
        xs = cols + x0
        if len(xs) < 20:
            continue
        p = np.polyfit(xs, ys, 3)
        fit = np.polyval(p, xs_grid)
        # deviation relative to a HORIZONTAL line through the flat end of this text line.
        # (Curl bends lines and also tilts them towards the binding; global rotation was
        # already removed by deskew, so the flat end — smaller slope — is the true level.)
        xa, xb = xs.min(), xs.max()
        dp = np.polyder(p)
        ref_x = xa if abs(np.polyval(dp, xa)) <= abs(np.polyval(dp, xb)) else xb
        dev = fit - np.polyval(p, ref_x)
        # outside the line's own extent, hold the edge value (curl continues to the margin)
        dev[: int(xa)] = dev[int(xa)]
        dev[int(xb):] = dev[min(int(xb), w - 1)]
        samples_y.append(float(np.polyval(p, (xa + xb) / 2)))
        samples_dev.append(dev)
        curvature.append(float(np.abs(dev[int(xa):int(xb)]).max()))
    if len(samples_y) < min_lines:
        return img, {**report, "applied": False, "reason": "lines too short"}
    order = np.argsort(samples_y)
    sy = np.array(samples_y)[order]
    sd = np.array(samples_dev)[order]
    # robust: drop lines whose curve disagrees strongly with neighbours (headings, figures)
    med = np.median(sd, axis=0)
    err = np.abs(sd - med).mean(axis=1)
    keep = err < np.median(err) * 3 + 1
    sy, sd = sy[keep], sd[keep]
    report["max_curve_px"] = round(float(np.max(curvature)), 1)
    report["median_curve_px"] = round(float(np.median(curvature)), 1)
    # Real curl bends MOST lines the same way; one odd line (heading, Khmer subscripts,
    # a figure caption) must not trigger a warp of a flat page.
    if report["median_curve_px"] < max(6.0, h * 0.005):
        return img, {**report, "applied": False, "reason": "page is already flat"}
    lim = h * max_shift_pct / 100
    sd = np.clip(sd, -lim, lim)
    # displacement field D(y, x): interpolate line deviations along y for every column
    yy = np.arange(h, dtype=np.float32)
    D = np.empty((h, w), np.float32)
    for c in range(0, w):
        D[:, c] = np.interp(yy, sy, sd[:, c])  # constant extrapolation above/below text
    D = cv2.GaussianBlur(D, (0, 0), sigmaX=max(3, w / 200), sigmaY=max(3, h / 100))
    map_x = np.tile(xs_grid, (h, 1))
    map_y = (yy[:, None] + D).astype(np.float32)
    out = cv2.remap(img, map_x, map_y, interpolation=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    report.update({"applied": True, "lines_used": int(keep.sum())})
    return out, report


def line_straightness(img: np.ndarray, horizontal: bool = True) -> float:
    """Mean |deviation| of text lines from a straight (horizontal=True: level) line, px — lower is flatter."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    devs = []
    for mask, x0, y0, lw, lh in _text_lines(gray):
        cols = np.where(mask.any(axis=0))[0]
        if len(cols) < 20:
            continue
        ys = np.array([np.mean(np.where(mask[:, c])[0]) for c in cols])
        if horizontal:
            devs.append(float(np.abs(ys - np.median(ys)).mean()))
        else:
            p = np.polyfit(cols, ys, 1)
            devs.append(float(np.abs(ys - np.polyval(p, cols)).mean()))
    return float(np.mean(devs)) if devs else 0.0

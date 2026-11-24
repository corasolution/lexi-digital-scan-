"""Colour-target QA for capture sessions (FADGI / ISO 19264-1 style).

Shoot an X-Rite ColorChecker Classic (24 patches) at the start of every session, under the
same light and camera settings as the material. This module finds the chart (OpenCV mcc),
averages each patch, converts to CIE L*a*b* (D50) and compares with the reference:

  colour accuracy   ΔE2000 per patch → mean and max
  tone response     L* error on the six neutral patches
  white balance     |a*|, |b*| drift on the neutral patches
  exposure          L* of the white patch

and assigns a star level with FADGI-STYLE thresholds. The thresholds below are an
approximation for daily QA; certification-grade assessment must use the FADGI tables with the
target's OWN measured reference (load it: reference_lab=[[L,a,b]×24]) or OpenDICE.

Default reference: ColorChecker Classic, post-November-2014 formulation, D50 L*a*b*
(X-Rite published values). Each physical chart differs slightly — measure yours.
"""
from __future__ import annotations

import numpy as np

REF_CLASSIC_D50 = np.array([
    [37.54, 14.37, 14.92], [64.66, 19.27, 17.50], [49.32, -3.82, -22.54], [43.46, -12.74, 22.72],
    [54.94, 9.61, -24.79], [70.48, -32.26, -0.37], [62.73, 35.83, 56.50], [39.43, 10.75, -45.17],
    [50.57, 48.64, 16.67], [30.10, 22.54, -20.87], [71.77, -24.13, 58.19], [71.51, 18.24, 67.37],
    [28.37, 15.42, -49.80], [54.38, -39.72, 32.27], [42.43, 51.05, 28.62], [81.80, 2.67, 80.41],
    [50.63, 51.28, -14.12], [49.57, -29.71, -28.32], [95.19, -1.03, 2.93], [81.29, -0.57, 0.44],
    [66.89, -0.75, -0.06], [50.76, -0.13, 0.14], [35.63, -0.46, -0.48], [20.64, 0.07, -0.46],
])
NEUTRALS = slice(18, 24)
PATCH_NAMES = ["dark skin", "light skin", "blue sky", "foliage", "blue flower", "bluish green", "orange",
               "purplish blue", "moderate red", "purple", "yellow green", "orange yellow", "blue", "green", "red",
               "yellow", "magenta", "cyan", "white", "neutral 8", "neutral 6.5", "neutral 5", "neutral 3.5", "black"]

# FADGI-STYLE star thresholds (approximate; see module docstring)
GRADES = [  # stars, mean ΔE2000, max ΔE2000, neutral L* error, neutral |a*|,|b*|
    (4, 2.0, 5.0, 2.0, 2.0),
    (3, 4.0, 8.0, 5.0, 4.0),
    (2, 5.0, 12.0, 8.0, 6.0),
    (1, 8.0, 20.0, 12.0, 10.0),
]

# ---------------------------------------------------------------- colour maths

_M = np.array([[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]])
_BRADFORD = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])
_D65 = np.array([0.95047, 1.0, 1.08883])
_D50 = np.array([0.96422, 1.0, 0.82521])
_ADAPT = np.linalg.inv(_BRADFORD) @ np.diag((_BRADFORD @ _D50) / (_BRADFORD @ _D65)) @ _BRADFORD


def srgb_to_lab_d50(rgb: np.ndarray) -> np.ndarray:
    """rgb in 0..1 (…,3) → CIE L*a*b* relative to D50."""
    c = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    xyz = c @ _M.T @ _ADAPT.T / _D50
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def lab_d50_to_srgb(lab: np.ndarray) -> np.ndarray:
    fy = (lab[..., 0] + 16) / 116
    fx, fz = fy + lab[..., 1] / 500, fy - lab[..., 2] / 200
    f = np.stack([fx, fy, fz], -1)
    xyz = np.where(f > 6 / 29, f ** 3, 3 * (6 / 29) ** 2 * (f - 4 / 29)) * _D50
    lin = xyz @ np.linalg.inv(_ADAPT).T @ np.linalg.inv(_M).T
    lin = np.clip(lin, 0, 1)
    return np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * lin ** (1 / 2.4) - 0.055)


def delta_e2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 (Sharma, Wu, Dalal 2005)."""
    L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
    L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]
    C1, C2 = np.hypot(a1, b1), np.hypot(a2, b2)
    Cb = (C1 + C2) / 2
    G = 0.5 * (1 - np.sqrt(Cb ** 7 / (Cb ** 7 + 25 ** 7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360
    dLp, dCp = L2 - L1, C2p - C1p
    dh = h2p - h1p
    dh = np.where(C1p * C2p == 0, 0, np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh)))
    dHp = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dh) / 2)
    Lbp, Cbp = (L1 + L2) / 2, (C1p + C2p) / 2
    hs = h1p + h2p
    hbp = np.where(C1p * C2p == 0, hs, np.where(np.abs(h1p - h2p) <= 180, hs / 2, np.where(hs < 360, (hs + 360) / 2, (hs - 360) / 2)))
    T = (1 - 0.17 * np.cos(np.radians(hbp - 30)) + 0.24 * np.cos(np.radians(2 * hbp))
         + 0.32 * np.cos(np.radians(3 * hbp + 6)) - 0.20 * np.cos(np.radians(4 * hbp - 63)))
    dth = 30 * np.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * np.sqrt(Cbp ** 7 / (Cbp ** 7 + 25 ** 7))
    Sl = 1 + 0.015 * (Lbp - 50) ** 2 / np.sqrt(20 + (Lbp - 50) ** 2)
    Sc, Sh = 1 + 0.045 * Cbp, 1 + 0.015 * Cbp * T
    Rt = -np.sin(np.radians(2 * dth)) * Rc
    return np.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2 + Rt * (dCp / Sc) * (dHp / Sh))


# ---------------------------------------------------------------- chart detection

CHARTS = {"classic": (24, "MCC24", "ColorChecker Classic"), "sg140": (140, "SG140", "ColorChecker Digital SG")}


def parse_cgats(text: str) -> list[list[float]]:
    """L*a*b* rows from a CGATS / X-Rite reference file (DATA_FORMAT with LAB_L LAB_A LAB_B), in
    file order — the order of the chart's patches as the file lists them."""
    lines = [l.strip() for l in text.splitlines()]
    try:
        f0 = next(i for i, l in enumerate(lines) if l.upper() == "BEGIN_DATA_FORMAT")
        f1 = next(i for i, l in enumerate(lines) if l.upper() == "END_DATA_FORMAT")
        d0 = next(i for i, l in enumerate(lines) if l.upper() == "BEGIN_DATA")
        d1 = next(i for i, l in enumerate(lines) if l.upper() == "END_DATA")
    except StopIteration:
        raise ValueError("not a CGATS reference file (no BEGIN_DATA_FORMAT / BEGIN_DATA)") from None
    cols = " ".join(lines[f0 + 1:f1]).split()
    up = [c.upper() for c in cols]
    try:
        iL, ia, ib = up.index("LAB_L"), up.index("LAB_A"), up.index("LAB_B")
    except ValueError:
        raise ValueError("the reference file has no LAB_L / LAB_A / LAB_B columns") from None
    rows = []
    for l in lines[d0 + 1:d1]:
        if not l:
            continue
        v = l.split()
        rows.append([float(v[iL].replace(",", ".")), float(v[ia].replace(",", ".")), float(v[ib].replace(",", "."))])
    return rows


def measure_patches(img_bgr: np.ndarray, chart: str = "classic") -> np.ndarray | None:
    """Mean sRGB (0..1, R,G,B) of the chart's patches in the detector's order, or None if no chart found."""
    import cv2

    n, kind, _ = CHARTS[chart]
    ctype = getattr(cv2.mcc, kind)
    det = cv2.mcc.CCheckerDetector.create()
    try:
        det.setColorChartType(ctype)
        found = det.process(img_bgr, 1)
    except (TypeError, cv2.error):  # OpenCV 4.x signature: process(image, chartType, nc)
        found = det.process(img_bgr, ctype, 1)
    if not found:
        return None
    checker = det.getBestColorChecker()
    rgb = checker.getChartsRGB()[:, 1].reshape(n, 3) / 255.0  # mcc converts to RGB, rows = patch×(R,G,B)
    if chart == "classic":
        # orientation: the white patch (19) must be the brightest neutral; a 180° chart reverses the order
        lum = rgb @ [0.2126, 0.7152, 0.0722]
        if lum[23] > lum[18]:
            rgb = rgb[::-1].copy()
    return rgb


def assess(img_bgr: np.ndarray, reference_lab: list | None = None, chart: str = "classic") -> dict:
    """chart=classic: 24 patches, built-in reference (or your chart's). chart=sg140: ColorChecker
    Digital SG — needs YOUR chart's measured reference (140 L*a*b* rows, e.g. from its CGATS file):
    SG batches differ too much for a generic reference to be meaningful."""
    if chart not in CHARTS:
        raise ValueError(f"chart must be one of {', '.join(CHARTS)}")
    n, _, chart_name = CHARTS[chart]
    if chart == "sg140" and (reference_lab is None or len(reference_lab) != 140):
        raise ValueError("the SG 140 chart needs its own measured reference: load the chart's CGATS file (140 L*a*b* values)")
    if reference_lab is not None and len(reference_lab) != n:
        raise ValueError(f"the reference has {len(reference_lab)} patches; the {chart_name} has {n}")
    rgb = measure_patches(img_bgr, chart)
    if rgb is None:
        return {"found": False, "stars": 0, "chart": chart,
                "verdict": f"no {chart_name} found — fill ~1/4 of the frame, flat, evenly lit"}
    ref = np.asarray(reference_lab, float) if reference_lab is not None else REF_CLASSIC_D50
    lab = srgb_to_lab_d50(rgb)
    de = delta_e2000(ref, lab)
    if chart == "classic":
        neutrals, light, white, names = np.arange(18, 24), np.arange(18, 23), 18, PATCH_NAMES
    else:  # SG: the neutral patches are the reference's near-achromatic ones
        chroma = np.hypot(ref[:, 1], ref[:, 2])
        neutrals = np.where(chroma < 2.5)[0]
        light = neutrals[ref[neutrals, 0] > 20]
        white = int(neutrals[np.argmax(ref[neutrals, 0])]) if len(neutrals) else int(np.argmax(ref[:, 0]))
        names = [f"patch {i + 1}" for i in range(n)]
    neu_L = np.abs(lab[neutrals, 0] - ref[neutrals, 0]) if len(neutrals) else np.zeros(1)
    # chroma drift vs reference on the light/mid neutrals (black is too noisy for an a*/b* reading)
    neu_ab = np.hypot(lab[light, 1] - ref[light, 1], lab[light, 2] - ref[light, 2]) if len(light) else np.zeros(1)
    m = {"mean_de2000": round(float(de.mean()), 2), "max_de2000": round(float(de.max()), 2),
         "worst_patch": names[int(de.argmax())], "neutral_L_error": round(float(neu_L.max()), 2),
         "neutral_ab_drift": round(float(neu_ab.max()), 2), "white_L": round(float(lab[white, 0]), 1)}
    stars = 0
    for s, mean_, max_, lerr, ab in GRADES:
        if m["mean_de2000"] <= mean_ and m["max_de2000"] <= max_ and m["neutral_L_error"] <= lerr and m["neutral_ab_drift"] <= ab:
            stars = s
            break
    advice = []
    if m["neutral_ab_drift"] > 3:
        advice.append("white balance is off — set a custom white balance on the grey patch")
    if m["white_L"] < 90:
        advice.append("under-exposed — increase exposure until white reads L* 94–96")
    if m["white_L"] > 98.5:
        advice.append("over-exposed — highlights are clipping")
    if m["mean_de2000"] > 4 and not advice:
        advice.append("colour error high — check lights (same colour temperature, ≥95 CRI) and camera profile")
    return {"found": True, "stars": stars, "metrics": m, "advice": advice, "chart": chart,
            "patches": [{"name": nm, "de2000": round(float(d), 2)} for nm, d in zip(names, de)],
            "reference": "custom" if reference_lab is not None else "ColorChecker Classic (post-2014, D50)",
            "grading": "FADGI-style approximation (not certification)",
            "verdict": f"{stars}★ — " + ("good for archival masters" if stars >= 3 else "access quality only" if stars >= 1 else "fails QA")}


def synthetic_chart(cast=(1.0, 1.0, 1.0), size=(1800, 1300), seed=0) -> np.ndarray:
    """A rendered ColorChecker on a page (tests / demo). cast multiplies R,G,B to simulate bad light."""
    import cv2

    rng = np.random.default_rng(seed)
    rgb = lab_d50_to_srgb(REF_CLASSIC_D50) * np.asarray(cast)
    rgb = np.clip(rgb, 0, 1)
    W, H = size
    img = np.full((H, W, 3), (200, 205, 210), np.uint8)
    cw, ch = 1100, 760
    x0, y0 = (W - cw) // 2, (H - ch) // 2
    cv2.rectangle(img, (x0, y0), (x0 + cw, y0 + ch), (20, 20, 20), -1)
    pad, gap = 40, 26
    pw = (cw - 2 * pad - 5 * gap) // 6
    ph = (ch - 2 * pad - 3 * gap) // 4
    for i in range(24):
        r, c = divmod(i, 6)
        px, py = x0 + pad + c * (pw + gap), y0 + pad + r * (ph + gap)
        bgr = (rgb[i][::-1] * 255).round().astype(int).tolist()
        cv2.rectangle(img, (px, py), (px + pw, py + ph), bgr, -1)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    noise = rng.normal(0, 1.2, img.shape)
    return np.clip(img + noise, 0, 255).astype(np.uint8)

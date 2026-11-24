"""Master capture standard: capture sessions, colour-target QA, measured resolution, lossless masters.

A capture session = one setup (camera, lens, lights, distance). Per session:
  1. session.start      device / lighting / operator
  2. session.target     shoot the ColorChecker → ΔE2000 + star grade (colorqa); stored with the session
  3. session.ppi        two points on a ruler + their distance in mm → measured pixels-per-inch
  4. capture            every page captured while the session is active is tagged with it

Each original page carries a grade:
  master  lossless (TIFF LZW + embedded sRGB ICC), session with a passing target (≥ MIN_STARS) and a
          measured ppi
  access  anything else: phone captures (camera pipeline is lossy JPEG and auto-everything),
          no/failed target, unmeasured ppi, lossy source
and MIX-like technical metadata (ANSI/NISO Z39.87 field names) in the file's extra.
"""
from __future__ import annotations

import base64
import io
import json
import math
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageCms

from . import colorqa, premis
from .catalog import now

MIN_STARS = 3
SRGB_ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _decode(image_b64: str | None, path: str | None) -> np.ndarray:
    if image_b64:
        data = base64.b64decode(image_b64.split(",", 1)[-1])
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    else:
        from .ops import load_bgr  # unicode paths, EXIF orientation, camera RAW (a tethered target shot)

        img = load_bgr(path)
    if img is None:
        raise ValueError("could not decode image")
    return img


def _row(r) -> dict:
    d = dict(r)
    d["target"] = json.loads(d["target"] or "{}")
    return d


def start(cat, device: str = "", lighting: str = "", notes: str = "") -> dict:
    sid = uuid.uuid4().hex[:12]
    actor = premis.ACTOR.get() or {}
    with cat.conn() as c:
        c.execute("UPDATE capture_sessions SET ended_at=? WHERE ended_at IS NULL", (now(),))
        c.execute("INSERT INTO capture_sessions(id, started_at, operator_id, device, lighting, notes) VALUES (?,?,?,?,?,?)",
                  (sid, now(), actor.get("id"), device, lighting, notes))
    return get(cat, sid)


def get(cat, sid: str) -> dict:
    with cat.conn() as c:
        r = c.execute("SELECT * FROM capture_sessions WHERE id=?", (sid,)).fetchone()
    if not r:
        raise KeyError(f"no capture session {sid}")
    return _row(r)


def current(cat) -> dict | None:
    with cat.conn() as c:
        r = c.execute("SELECT * FROM capture_sessions WHERE ended_at IS NULL ORDER BY started_at DESC LIMIT 1").fetchone()
    return _row(r) if r else None


def list_sessions(cat, limit: int = 50) -> list[dict]:
    with cat.conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM capture_sessions ORDER BY started_at DESC LIMIT ?", (limit,))]


def end(cat, sid: str) -> dict:
    with cat.conn() as c:
        c.execute("UPDATE capture_sessions SET ended_at=? WHERE id=? AND ended_at IS NULL", (now(), sid))
    return get(cat, sid)


def target(cat, sid: str, image_b64: str | None = None, path: str | None = None,
           reference_lab: list | None = None, chart: str = "classic", reference_cgats: str | None = None) -> dict:
    if reference_cgats:
        reference_lab = colorqa.parse_cgats(reference_cgats)
    img = _decode(image_b64, path)
    res = colorqa.assess(img, reference_lab, chart)
    d = cat.root / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    tgt = d / f"target-{len(list(d.glob('target-*.tif'))) + 1:02d}.tif"
    Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).save(tgt, "TIFF", compression="tiff_lzw", icc_profile=SRGB_ICC)
    res = {**res, "image": cat.rel(tgt), "at": now()}
    with cat.conn() as c:
        c.execute("UPDATE capture_sessions SET target=? WHERE id=?", (json.dumps(res), sid))
    return res


def set_ppi(cat, sid: str, p1: list[float], p2: list[float], mm: float, width: int | None = None,
            height: int | None = None) -> dict:
    """p1/p2 in pixels of the captured frame (or normalised 0..1 with width/height given)."""
    if width and height and max(p1 + p2) <= 1.0:
        p1, p2 = [p1[0] * width, p1[1] * height], [p2[0] * width, p2[1] * height]
    px = math.dist(p1, p2)
    if mm <= 0 or px < 50:
        raise ValueError("pick two ruler marks at least 50 px apart and give their distance in mm")
    ppi = round(px / (mm / 25.4), 1)
    with cat.conn() as c:
        c.execute("UPDATE capture_sessions SET ppi=?, ppi_method=? WHERE id=?",
                  (ppi, f"ruler: {px:.1f} px over {mm} mm", sid))
    return get(cat, sid)


def grade(sess: dict | None, source: str, lossless: bool) -> tuple[str, list[str]]:
    why = []
    if source == "phone":
        why.append("phone camera pipeline (lossy, automatic exposure/white balance)")
    if not lossless:
        why.append("lossy source")
    if not sess:
        why.append("no capture session")
    else:
        stars = (sess["target"] or {}).get("stars", 0)
        if not sess["target"]:
            why.append("no colour target shot this session")
        elif stars < MIN_STARS:
            why.append(f"colour target {stars}★ (< {MIN_STARS}★)")
        if not sess.get("ppi"):
            why.append("resolution not measured")
    return ("master" if not why else "access"), why


def prepare_master(src: Path, out_dir: Path, ppi: float | None) -> tuple[Path, bool]:
    """Lossless sources (PNG frames from the webview, TIFF) → TIFF LZW with sRGB ICC and the measured ppi.
    Lossy sources (JPEG/HEIC) are kept byte-for-byte — re-encoding would not make them lossless."""
    ext = src.suffix.lower()
    from .ops import RAW_EXT

    if ext in RAW_EXT:  # camera RAW is the best master there is: kept byte-for-byte, never re-encoded
        return src, True
    if ext not in (".png", ".tif", ".tiff", ".bmp"):
        return src, False
    with Image.open(src) as im:
        im.load()
        icc = im.info.get("icc_profile") or SRGB_ICC
        mode = im.mode if im.mode in ("RGB", "L", "I;16", "RGB;16") else "RGB"
        im = im.convert(mode)
        out = out_dir / (src.stem + ".tif")
        kw = {"compression": "tiff_lzw", "icc_profile": icc}
        if ppi:
            kw["dpi"] = (ppi, ppi)
        im.save(out, "TIFF", **kw)
    return out, True


def mix(path: Path, sess: dict | None, source: str, grade_: str) -> dict:
    """MIX-like (Z39.87) technical metadata for one master/access image."""
    from .ops import RAW_EXT

    base = {"xSamplingFrequency": sess.get("ppi") if sess else None,
            "samplingFrequencyUnit": "in" if sess and sess.get("ppi") else None,
            "samplingFrequencyMeasured": bool(sess and sess.get("ppi")),
            "captureDevice": (sess or {}).get("device") or source, "lighting": (sess or {}).get("lighting"),
            "captureSession": (sess or {}).get("id"),
            "targetStars": ((sess or {}).get("target") or {}).get("stars"),
            "targetMeanDeltaE2000": (((sess or {}).get("target") or {}).get("metrics") or {}).get("mean_de2000"),
            "grade": grade_}
    if path.suffix.lower() in RAW_EXT:
        import rawpy

        with rawpy.imread(str(path)) as r:
            bits = max(int(r.white_level).bit_length(), 8)
            ncol = r.num_colors
            return {"formatName": "DNG" if path.suffix.lower() == ".dng" else f"Camera RAW ({path.suffix[1:].upper()})",
                    "compressionScheme": "camera RAW", "imageWidth": r.sizes.width, "imageHeight": r.sizes.height,
                    "bitsPerSample": [bits] * ncol, "samplesPerPixel": ncol,
                    "colorSpace": "camera RGB (" + r.color_desc.decode(errors="ignore") + ")", "iccProfileName": None,
                    "cameraWhiteBalance": [round(float(x), 4) for x in r.camera_whitebalance], **base}
    with Image.open(path) as im:
        bits = {"1": 1, "L": 8, "P": 8, "RGB": 8, "RGBA": 8, "I;16": 16, "CMYK": 8}.get(im.mode, 8)
        spp = len(im.getbands())
        icc = im.info.get("icc_profile")
        comp = im.info.get("compression") or ("JPEG" if im.format == "JPEG" else im.format)
        desc = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(icc))).strip() if icc else None
        return {
            "formatName": im.format, "compressionScheme": str(comp),
            "imageWidth": im.width, "imageHeight": im.height,
            "bitsPerSample": [bits] * spp, "samplesPerPixel": spp,
            "colorSpace": "RGB" if spp >= 3 else "Grayscale", "iccProfileName": desc,
            "xSamplingFrequency": sess.get("ppi") if sess else None, "samplingFrequencyUnit": "in" if sess and sess.get("ppi") else None,
            "samplingFrequencyMeasured": bool(sess and sess.get("ppi")),
            "captureDevice": (sess or {}).get("device") or source, "lighting": (sess or {}).get("lighting"),
            "captureSession": (sess or {}).get("id"),
            "targetStars": ((sess or {}).get("target") or {}).get("stars"),
            "targetMeanDeltaE2000": (((sess or {}).get("target") or {}).get("metrics") or {}).get("mean_de2000"),
            "grade": grade_,
        }

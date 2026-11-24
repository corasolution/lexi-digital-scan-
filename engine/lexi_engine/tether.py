"""Tethered capture from a DSLR / mirrorless camera over USB (gphoto2: Linux, macOS).

Archival masters come from a camera with LOCKED exposure, white balance and focus, saved as
RAW (or RAW+JPEG). gphoto2 triggers the shutter and downloads the file; the RAW becomes the
original page byte-for-byte (graded `master` when the session has a colour target ≥ 3★ and a
measured ppi), with a JPEG display copy for the UI.

Set the camera to manual (M) exposure, fixed ISO, a fixed white balance (or custom from the
grey card) and manual focus BEFORE the colour-target shot, and do not change them during the
session — `status()` reads the current settings back so the session can record them.

Windows: gphoto2 has no Windows build; use the camera maker's tethering app (Canon EOS
Utility, Nikon NX Tether, Sony Imaging Edge) writing into a hot folder, and import from there
(item.add_files) — the RAW files are graded the same way. A vendor SDK bridge is future work.

LEXI_GPHOTO2 points at the binary (default: `gphoto2` on PATH).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

CONFIG_KEYS = ("/main/capturesettings/exposurecompensation", "/main/capturesettings/shutterspeed",
               "/main/capturesettings/f-number", "/main/capturesettings/aperture", "/main/imgsettings/iso",
               "/main/imgsettings/whitebalance", "/main/capturesettings/focusmode", "/main/imgsettings/imageformat",
               "/main/capturesettings/expprogram", "/main/capturesettings/autoexposuremode")
LOCK_HINTS = {"expprogram": ("M", "Manual"), "autoexposuremode": ("Manual", "M"), "focusmode": ("Manual", "MF")}


def binary() -> str | None:
    c = os.environ.get("LEXI_GPHOTO2") or "gphoto2"
    return shutil.which(c) or (c if os.path.isfile(c) and os.access(c, os.X_OK) else None)


def _run(args: list[str], timeout: float = 30, cwd: str | None = None) -> str:
    gp = binary()
    if not gp:
        raise RuntimeError("tethered capture needs gphoto2 (Linux: apt install gphoto2 · macOS: brew install gphoto2)")
    r = subprocess.run([gp, *args], capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"gphoto2 {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def status() -> dict:
    """Camera detected? Its model and the exposure settings that matter for masters."""
    if not binary():
        return {"available": False, "camera": None, "reason": "gphoto2 not installed"}
    try:
        out = _run(["--auto-detect"], timeout=15)
    except Exception as e:
        return {"available": True, "camera": None, "reason": str(e)}
    cams = [l.rsplit("usb:", 1)[0].strip() for l in out.splitlines()[2:] if "usb:" in l]
    if not cams:
        return {"available": True, "camera": None, "reason": "no camera connected (USB, switched on, not mounted by the OS)"}
    settings, warnings = {}, []
    for key in CONFIG_KEYS:
        try:
            txt = _run(["--get-config", key], timeout=10)
        except Exception:
            continue
        cur = next((l.split(":", 1)[1].strip() for l in txt.splitlines() if l.startswith("Current:")), None)
        if cur is not None:
            settings[key.rsplit("/", 1)[1]] = cur
    for k, ok in LOCK_HINTS.items():
        if k in settings and settings[k] not in ok:
            warnings.append(f"{k} is “{settings[k]}” — set {ok[0]} so every page is shot the same way")
    if settings.get("whitebalance", "").lower().startswith("auto"):
        warnings.append("white balance is Auto — set a fixed or custom white balance")
    if "imageformat" in settings and "raw" not in settings["imageformat"].lower() and "nef" not in settings["imageformat"].lower():
        warnings.append(f"image format is “{settings['imageformat']}” — choose RAW (or RAW+JPEG) for masters")
    return {"available": True, "camera": cams[0], "cameras": cams, "settings": settings, "warnings": warnings}


def shoot(dest_dir: Path) -> list[Path]:
    """Trigger the shutter and download what the camera saved (RAW, or RAW + JPEG)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    _run(["--capture-image-and-download", "--force-overwrite", "--filename", str(dest_dir / "shot-%n.%C")],
         timeout=90, cwd=str(dest_dir))
    return sorted(p for p in dest_dir.iterdir() if p.is_file())


def capture(cat, item_id: str) -> dict:
    """One tethered shot → original page (the RAW when the camera saved one)."""
    from . import ops

    with tempfile.TemporaryDirectory(prefix="lexi-tether-") as td:
        files = shoot(Path(td))
        if not files:
            raise RuntimeError("the camera took the picture but sent no file — check the camera's capture target (card vs. memory)")
        raw = [f for f in files if f.suffix.lower() in ops.RAW_EXT]
        pick = raw[0] if raw else files[0]
        res = ops.capture(cat, item_id, path=str(pick), source="tethered")
    return {**res, "files_from_camera": [f.name for f in files], "kept": pick.name}

"""Tesseract binary + language-model management.

Environment (set by the Tauri app, see src-tauri/src/engine.rs):
  LEXI_TESSERACT       path to the tesseract executable (bundled build) — default "tesseract" on PATH
  LEXI_TESSDATA        user-writable model folder (app data dir). All OCR runs use it via --tessdata-dir.
  LEXI_TESSDATA_SEED   read-only bundled models (khm, eng, osd) copied into LEXI_TESSDATA on first run.
Without LEXI_TESSDATA (plain dev runs) the system tessdata is used read-only and installs are disabled.

Models come in three variants: fast (small, quick), standard, best (most accurate, slower).
For Khmer archives `best` is worth it; install from Settings.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

TESSERACT = os.environ.get("LEXI_TESSERACT", "tesseract")
SEED_LANGS = ("khm", "eng", "osd", "fra")

LANG_NAMES = {
    "khm": "Khmer", "eng": "English", "fra": "French", "osd": "Orientation & script detection",
    "tha": "Thai", "lao": "Lao", "vie": "Vietnamese", "chi_sim": "Chinese (Simplified)",
    "chi_tra": "Chinese (Traditional)", "jpn": "Japanese", "kor": "Korean", "pali": "Pali",
}
URLS = {
    "fast": "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{lang}.traineddata",
    "standard": "https://github.com/tesseract-ocr/tessdata/raw/main/{lang}.traineddata",
    "best": "https://github.com/tesseract-ocr/tessdata_best/raw/main/{lang}.traineddata",
}
INDEX = "lexi-models.json"


def user_dir() -> Path | None:
    d = os.environ.get("LEXI_TESSDATA")
    return Path(d) if d else None


def _list(tessdata: Path | None) -> tuple[str | None, list[str]]:
    cmd = [TESSERACT, "--list-langs"] + (["--tessdata-dir", str(tessdata)] if tessdata else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 and not r.stdout:
        raise RuntimeError(f"tesseract not working ({TESSERACT}): {r.stderr.strip()[:300]}")
    lines = r.stdout.splitlines()
    m = re.search(r'"(.+?)"', lines[0]) if lines else None
    return (m.group(1) if m else None), [l.strip() for l in lines[1:] if l.strip()]


def ensure_seeded() -> None:
    """Copy bundled (or system) models into the user dir once, so OCR always has khm+eng."""
    d = user_dir()
    if not d:
        return
    d.mkdir(parents=True, exist_ok=True)
    seed = os.environ.get("LEXI_TESSDATA_SEED")
    if not seed or not Path(seed).is_dir():
        seed, _ = _list(None)  # fall back to the system tessdata folder
    if not seed:
        return
    # Tesseract looks up output configs (pdf/hocr/txt) and the PDF glyph font in the SAME
    # tessdata dir as the models — without them `pdf hocr` silently produce nothing.
    for extra in ("configs", "tessconfigs"):
        if (Path(seed) / extra).is_dir() and not (d / extra).exists():
            shutil.copytree(Path(seed) / extra, d / extra)
    if (Path(seed) / "pdf.ttf").exists() and not (d / "pdf.ttf").exists():
        shutil.copy2(Path(seed) / "pdf.ttf", d / "pdf.ttf")
    idx = _read_index(d)
    for lang in SEED_LANGS:
        src = Path(seed) / f"{lang}.traineddata"
        dst = d / f"{lang}.traineddata"
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
            idx.setdefault(lang, {"variant": "bundled", "source": str(src)})
    _write_index(d, idx)


def tessdata_args() -> list[str]:
    d = user_dir()
    return ["--tessdata-dir", str(d)] if d else []


def langs() -> list[str]:
    ensure_seeded()
    return _list(user_dir())[1]


def _read_index(d: Path) -> dict:
    try:
        return json.loads((d / INDEX).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _write_index(d: Path, idx: dict) -> None:
    (d / INDEX).write_text(json.dumps(idx, indent=2))


def models() -> dict:
    ensure_seeded()
    d = user_dir()
    folder, installed = _list(d)
    idx = _read_index(d) if d else {}
    out = []
    for lang in installed:
        p = Path(folder or "") / f"{lang}.traineddata"
        out.append({"lang": lang, "name": LANG_NAMES.get(lang, lang), "installed": True,
                    "variant": idx.get(lang, {}).get("variant", "system" if not d else "unknown"),
                    "bytes": p.stat().st_size if p.exists() else None})
    available = [{"lang": l, "name": n, "installed": False} for l, n in LANG_NAMES.items() if l not in installed]
    return {"folder": folder, "writable": bool(d), "tesseract": TESSERACT, "installed": out,
            "available": available, "variants": list(URLS)}


def install(lang: str, variant: str = "best", url: str | None = None,
            progress: Callable[[int, int, str], None] | None = None) -> dict:
    d = user_dir()
    if not d:
        raise RuntimeError("Model folder not configured (LEXI_TESSDATA). Run inside the app.")
    if not re.fullmatch(r"[a-z_]{3,12}", lang):
        raise ValueError("bad language code")
    if variant not in URLS and not url:
        raise ValueError(f"variant must be one of {list(URLS)}")
    src = url or URLS[variant].format(lang=lang)
    d.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=d) as td:
        tmp = Path(td) / f"{lang}.traineddata"
        with urllib.request.urlopen(src, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 16):
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done, total, f"Downloading {LANG_NAMES.get(lang, lang)} ({variant})")
        if tmp.stat().st_size < 100_000:
            raise RuntimeError("download too small — not a Tesseract model")
        # Prove tesseract can actually LOAD it (--list-langs only lists file names).
        _validate(Path(td), lang)
        os.replace(tmp, d / f"{lang}.traineddata")
    idx = _read_index(d)
    idx[lang] = {"variant": variant, "source": src}
    _write_index(d, idx)
    return models()


def _validate(tessdata: Path, lang: str) -> None:
    from PIL import Image, ImageDraw

    img = tessdata / "_probe.png"
    im = Image.new("L", (240, 60), 255)
    ImageDraw.Draw(im).text((10, 20), "Lexi 123", fill=0)
    im.save(img)
    r = subprocess.run([TESSERACT, str(img), "-", "--tessdata-dir", str(tessdata), "-l", lang, "--psm", "7"],
                       capture_output=True, text=True, timeout=60)
    img.unlink(missing_ok=True)
    if r.returncode != 0 or "Failed loading language" in r.stderr or "Error" in r.stderr:
        raise RuntimeError(f"downloaded file is not a valid Tesseract model for '{lang}'")


def remove(lang: str) -> dict:
    d = user_dir()
    if not d:
        raise RuntimeError("Model folder not configured")
    if lang in ("khm", "eng", "osd"):
        raise ValueError("Khmer, English and OSD are required and can't be removed (install another variant instead)")
    (d / f"{lang}.traineddata").unlink(missing_ok=True)
    idx = _read_index(d)
    idx.pop(lang, None)
    _write_index(d, idx)
    return models()

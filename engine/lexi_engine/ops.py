"""High-level operations used by the RPC server: import, capture, enhance, OCR, PDF."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import enhance as enh
from . import premis
from .catalog import Catalog, now

Image.MAX_IMAGE_PIXELS = 400_000_000  # large map sheets
try:  # iPhone photos (HEIC/HEIF): readable everywhere we open images
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC_OK = True
except ImportError:  # pragma: no cover
    HEIC_OK = False
RAW_EXT = {".dng", ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".raf", ".orf", ".rw2", ".pef", ".srw",
           ".3fr", ".iiq", ".erf", ".mos"}  # camera RAW: kept byte-for-byte, decoded with LibRaw (rawpy)
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".heic", ".heif"} | RAW_EXT
BROWSER_EXT = {".jpg", ".jpeg", ".png", ".webp"}  # what the webview can show directly
Progress = Callable[[int, int, str], None]
from . import ocrmodels
from .ocrmodels import TESSERACT  # bundled build: LEXI_TESSERACT (see ocrmodels.py)


def _noop(done: int, total: int, msg: str) -> None:
    pass


def workers() -> int:
    return max(1, min(4, (os.cpu_count() or 2)))


# ------------------------------------------------------------------ image io
# PIL instead of cv2.imread: unicode paths on Windows + EXIF orientation of phone shots.

def _raw_rgb(path: Path, half: bool = False) -> np.ndarray:
    """Camera RAW → 8-bit sRGB with the camera's white balance and NO auto-brightening, so the
    rendered tones follow the exposure that was shot (and the colour target measured)."""
    import rawpy

    with rawpy.imread(str(path)) as r:
        return r.postprocess(use_camera_wb=True, no_auto_bright=True, output_bps=8, half_size=half,
                             output_color=rawpy.ColorSpace.sRGB)


def load_bgr(path: str | Path) -> np.ndarray:
    if Path(path).suffix.lower() in RAW_EXT:
        return cv2.cvtColor(_raw_rgb(Path(path)), cv2.COLOR_RGB2BGR)
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("I;16", "I;16B", "I"):
            im = im.point(lambda v: v / 256).convert("L")
        im = im.convert("RGB")
        return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)


def save_bgr(img: np.ndarray, path: Path, quality: int = 92, dpi: int = 300) -> tuple[int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    rgb = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    if path.suffix.lower() in (".jpg", ".jpeg"):
        rgb.save(path, "JPEG", quality=quality, subsampling=0 if quality >= 90 else 2, dpi=(dpi, dpi),
                 optimize=True)
    elif path.suffix.lower() in (".tif", ".tiff"):
        rgb.save(path, "TIFF", compression="tiff_lzw", dpi=(dpi, dpi))
    else:
        rgb.save(path, "PNG", optimize=True, dpi=(dpi, dpi))
    return img.shape[1], img.shape[0]


def image_size(path: Path) -> tuple[int, int]:
    if Path(path).suffix.lower() in RAW_EXT:
        import rawpy

        with rawpy.imread(str(path)) as r:
            w, h = r.sizes.width, r.sizes.height
            return (h, w) if r.sizes.flip in (5, 6) else (w, h)
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        return im.size


def thumbnail_jpeg(path: str | Path, dest: Path, max_side: int, quality: int = 82) -> Path:
    """A downscaled JPEG preview of an image (RAW/HEIC/TIFF too), written atomically to dest."""
    if Path(path).suffix.lower() in RAW_EXT:
        im = Image.fromarray(_raw_rgb(Path(path), half=True))
    else:
        with Image.open(path) as src:
            src.draft("RGB", (max_side, max_side))   # JPEG: decode at a smaller scale, much faster
            im = ImageOps.exif_transpose(src).convert("RGB")
    im.thumbnail((max_side, max_side))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".{os.getpid()}.tmp")
    im.save(tmp, "JPEG", quality=quality, optimize=True)
    tmp.replace(dest)
    return dest


def thumbnail_b64(path: str | Path, max_side: int = 480) -> str:
    if Path(path).suffix.lower() in RAW_EXT:
        im = Image.fromarray(_raw_rgb(Path(path), half=True))
        im.thumbnail((max_side, max_side))
        from io import BytesIO
        buf = BytesIO()
        im.save(buf, "JPEG", quality=80)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((max_side, max_side))
        from io import BytesIO
        buf = BytesIO()
        im.save(buf, "JPEG", quality=80)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


# ------------------------------------------------------------------ import / capture

def _store_original(cat: Catalog, item_id: str, src: Path, seq: int, extra: dict | None = None) -> dict:
    v1 = cat.version(item_id, 1)
    ext = src.suffix.lower() if src.suffix.lower() in IMAGE_EXT else ".jpg"
    dest = cat.version_dir(item_id, 1) / "pages" / f"{seq:04d}{ext}"
    if dest.exists():
        raise FileExistsError(dest)
    shutil.copy2(src, dest)  # byte-for-byte: the original is the original
    w, h = image_size(dest)
    extra = dict(extra or {})
    if ext not in BROWSER_EXT:
        # HEIC / TIFF / camera RAW originals: keep them as-is, add a JPEG display copy the UI can show
        disp = cat.version_dir(item_id, 1) / "display" / f"{seq:04d}.jpg"
        save_bgr(load_bgr(dest), disp, quality=88)
        extra["display"] = cat.rel(disp)
    f = cat.add_file(v1["id"], "page", dest, seq=seq, width=w, height=h, readonly=True, extra=extra)
    src_kind = (extra or {}).get("source")
    taken = extra.get("captured_at")
    premis.record(cat, premis.CAPTURE if src_kind in ("camera", "phone") else premis.INGESTION, item_id,
                  f"original page {seq} {'captured' if src_kind in ('camera', 'phone') else 'imported'} "
                  f"({extra.get('source_name') or dest.name}); stored read-only; SHA-256 recorded"
                  + (f"; taken {taken} while the hub was unreachable, sent later" if taken else ""),
                  version_id=v1["id"], file_id=f["id"])
    if seq <= 3:
        # cached perceptual hash of the first pages: the cross-item duplicate check (qc.item_duplicates)
        try:
            from . import qc
            qc.file_hash(cat, {"id": f["id"], "path": cat.rel(dest), "extra": json.dumps(extra)})
        except Exception:
            pass
    return f


def add_pages(cat: Catalog, item_id: str, files: list[str], progress: Progress = _noop) -> dict:
    """Add image files (or PDFs) to an item's original version, in the given order."""
    from . import mesh3d

    ext = lambda f: Path(f).suffix.lower()  # noqa: E731
    models = [f for f in files if ext(f) in mesh3d.MODEL_EXT or ext(f) in (".zip", ".mtl", ".bin")]
    if models:
        if cat.get_item(item_id)["type"] != "object":
            raise ValueError("3D model files can only be added to a 3D object item")
        # OBJ / glTF reference texture images by name: picked together, they belong to the model
        if any(ext(f) in (".obj", ".gltf") for f in models):
            models += [f for f in files if ext(f) in IMAGE_EXT]
        import_model(cat, item_id, models, progress)
        files = [f for f in files if f not in models]
    v1 = cat.version(item_id, 1)
    seq = cat.next_page_seq(v1["id"])
    total = len(files)
    for i, f in enumerate(files):
        src = Path(f)
        if not src.exists():
            raise FileNotFoundError(f)
        if src.suffix.lower() == ".pdf":
            seq = _import_pdf(cat, item_id, src, seq, progress)
        elif src.suffix.lower() in IMAGE_EXT:
            _store_original(cat, item_id, src, seq, extra={"source_name": src.name})
            seq += 1
        else:
            raise ValueError(f"unsupported file type: {src.name}")
        progress(i + 1, total, f"imported {src.name}")
    cat.reindex(item_id)
    return cat.get_item(item_id)


def _import_pdf(cat: Catalog, item_id: str, src: Path, seq: int, progress: Progress, dpi: int = 300) -> int:
    """Keep the PDF byte-for-byte, render each page at 300 dpi as v1 pages (PDFium, BSD/Apache)."""
    import pypdfium2 as pdfium

    v1 = cat.version(item_id, 1)
    sdir = cat.version_dir(item_id, 1) / "source"
    sdir.mkdir(parents=True, exist_ok=True)
    n_existing = len(list(sdir.glob("*.pdf")))
    dest = sdir / ("original.pdf" if n_existing == 0 else f"original-{n_existing + 1}.pdf")
    shutil.copy2(src, dest)
    sf = cat.add_file(v1["id"], "source", dest, readonly=True, extra={"source_name": src.name})
    premis.record(cat, premis.INGESTION, item_id, f"PDF {src.name} ingested byte-for-byte; pages rendered at {dpi} dpi",
                  version_id=v1["id"], file_id=sf["id"])
    doc = pdfium.PdfDocument(str(dest))
    try:
        total = len(doc)
        for i in range(total):
            page = doc[i]
            img = page.render(scale=dpi / 72, rev_byteorder=True).to_pil().convert("RGB")
            out = cat.version_dir(item_id, 1) / "pages" / f"{seq:04d}.png"
            img.save(out, dpi=(dpi, dpi))
            cat.add_file(v1["id"], "page", out, seq=seq, width=img.width, height=img.height, readonly=True,
                         extra={"rendered_from": dest.name, "pdf_page": i + 1, "dpi": dpi})
            page.close()
            seq += 1
            progress(i + 1, total, f"rendered PDF page {i + 1}/{total}")
    finally:
        doc.close()
    return seq


def capture(cat: Catalog, item_id: str, image_b64: str | None = None, path: str | None = None,
            source: str = "camera", captured_at: str | None = None) -> dict:
    """Store one camera frame (data URL / base64 from the webview, or a file path) as a new original page.
    The full frame is the original; cropping happens in the enhanced version."""
    v1 = cat.version(item_id, 1)
    seq = cat.next_page_seq(v1["id"])
    with tempfile.TemporaryDirectory() as td:
        if image_b64:  # webview camera frame
            m = re.match(r"data:image/(\w+);base64,(.*)", image_b64, re.S)
            ext, data = (("." + m.group(1).replace("jpeg", "jpg")), m.group(2)) if m else (".jpg", image_b64)
            src = Path(td) / f"capture{ext}"
            src.write_bytes(base64.b64decode(data))
        elif path:
            src = Path(path)
        else:
            raise ValueError("image_b64 or path required")
        from . import capture_std as cs

        # a shot that reaches the hub late (taken while it was unreachable) was not taken under the hub's
        # current capture session: grade it without one (access), never with a target it never saw
        sess = None if captured_at else cs.current(cat)
        src, lossless = cs.prepare_master(src, Path(td), sess.get("ppi") if sess else None)
        grade, why = cs.grade(sess, source, lossless)
        f = _store_original(cat, item_id, src, seq, extra={"source": source, "session_id": sess["id"] if sess else None,
                                                             "grade": grade, "grade_reasons": why,
                                                             **({"captured_at": captured_at} if captured_at else {})})
        tech = cs.mix(Path(f["path"]), sess, source, grade)
        cat.update_file_extra(f["id"], {"mix": tech}, merge=True)
        auto_crop(cat, item_id, f, seq)
        premis.record(cat, premis.METADATA_EXTRACTION, item_id,
                      f"technical metadata page {seq}: {tech['formatName']} {tech['imageWidth']}×{tech['imageHeight']}, "
                      f"{tech['xSamplingFrequency'] or 'unmeasured'} ppi, grade {grade}", file_id=f["id"], version_id=v1["id"])
    cat.reindex(item_id)
    return {"file_id": f["id"], "seq": seq, "path": f["path"], "grade": grade, "grade_reasons": why}


def auto_crop(cat: Catalog, item_id: str, f: dict, seq: int) -> dict | None:
    """At capture, when the page/book is found: a cropped, perspective-corrected copy (only the
    book, background gone, straightened to its real proportions) in v1/cropped/. The full frame
    stays the untouched original; the screens show the cropped copy (`display_path`), and
    enhance.run crops with the same corners unless the user set their own. Returns the crop or None."""
    if cat.get_item(item_id)["type"] == "object":
        return None
    try:
        img = load_bgr(f["path"])
        quad = enh.detect_page(img, supported_only=True)
        if quad is None:
            return None
        h, w = img.shape[:2]
        out = cat.version_dir(item_id, 1) / "cropped" / f"{seq:04d}.jpg"
        cw, ch = save_bgr(enh.warp_quad(img, quad), out, quality=90)
    except Exception:  # cropping is a convenience: a failure keeps the full frame, never loses the shot
        return None
    crop = {"corners": [[round(float(x) / w, 5), round(float(y) / h, 5)] for x, y in quad], "width": cw, "height": ch}
    cat.update_file_extra(f["id"], {"crop": crop, "cropped": cat.rel(out)}, merge=True)
    return crop


def detect(image_b64: str | None = None, path: str | None = None) -> dict:
    """Page corners for the live-preview overlay. Corners are normalised 0..1 so the UI can
    draw them on any preview size."""
    if image_b64:
        data = base64.b64decode(image_b64.split(",", 1)[-1])
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    else:
        img = load_bgr(path)
    if img is None:
        raise ValueError("could not decode image")
    h, w = img.shape[:2]
    quad = enh.detect_page(img)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return {
        "found": quad is not None,
        "corners": [[float(x) / w, float(y) / h] for x, y in quad] if quad is not None else None,
        "sharpness": round(sharp, 1),
        "blurry": sharp < 60,
        "brightness": round(float(gray.mean()), 1),
    }


# ------------------------------------------------------------------ enhance

def enhance_item(cat: Catalog, item_id: str, profile: str | None = None, options: dict | None = None,
                 from_version: int = 1, pages: list[int] | None = None, fmt: str = "jpg",
                 progress: Progress = _noop) -> dict:
    """Run an enhancement profile over a version's pages and save the result as a NEW version.
    `options.page_corners` may map page seq -> 4 normalised corners chosen by the user."""
    item = cat.get_item(item_id)
    profile = profile or {"photo": "photo", "book": "book", "map": "map",
                          "document": "document", "pdf": "document"}[item["type"]]
    options = dict(options or {})
    page_corners = {int(k): v for k, v in (options.pop("page_corners", None) or {}).items()}
    src = cat.version(item_id, from_version)
    src_pages = [p for p in src["pages"] if not pages or p["seq"] in pages]
    if not src_pages:
        raise ValueError("version has no pages to enhance")
    resolved = enh.resolve_options(profile, options)
    nv = cat.new_version(item_id, "enhanced", f"Enhanced ({profile})", from_version,
                         {"profile": profile, "options": resolved, "from_version": from_version,
                          "pages": pages, "format": fmt,
                          "page_corners": {str(k): v for k, v in page_corners.items()} or None})
    out_dir = cat.version_dir(item_id, nv["number"]) / "pages"
    ext = ".png" if resolved.get("binarize") or fmt == "png" else (".tif" if fmt == "tif" else ".jpg")

    def work(p):
        img = load_bgr(p["path"])
        opts = dict(options)
        corners = page_corners.get(p["seq"]) or ((p.get("extra") or {}).get("crop") or {}).get("corners")
        if corners:
            h, w = img.shape[:2]
            opts["corners"] = [[x * w, y * h] for x, y in corners]
            opts["crop"] = True  # user-set or capture-time corners always crop, whatever the profile default
        results = []
        for k, (out, report) in enumerate(enh.enhance_multi(img, profile, opts)):
            dest = out_dir / f"_src{p['seq']:04d}_{k}{ext}"  # temp name: can't collide with final NNNN names
            w, h = save_bgr(out, dest)
            results.append((dest, w, h, report))
        return p, results

    # A spread becomes two pages, so the new version is renumbered 1..N in reading order;
    # each page records which source page (and side) it came from.
    done, seq = 0, 0
    with ThreadPoolExecutor(workers()) as ex:
        for p, results in ex.map(work, src_pages):
            for k, (dest, w, h, report) in enumerate(results):
                seq += 1
                final = dest.with_name(f"{seq:04d}{dest.suffix}")
                dest.rename(final)
                cat.add_file(nv["id"], "page", final, seq=seq, width=w, height=h,
                             extra={"from_file": p["id"], "from_seq": p["seq"], "steps": report["steps"],
                                    "side": (("left", "right")[k] if len(results) > 1 else None),
                                    "skew_deg": report.get("skew_deg"), "curl_px": report.get("curl_px"),
                                    "manual_crop": p["seq"] in page_corners})
            done += 1
            progress(done, len(src_pages), f"enhanced page {p['seq']}")
    premis.record(cat, premis.CREATION, item_id, f"version {nv['number']} created from v{from_version} "
                  f"(profile {profile}; {seq} pages)", version_id=nv["id"], outcome_detail={"options": resolved})
    return cat.get_item(item_id)


def preview_enhance(path: str, profile: str, options: dict | None = None, max_side: int = 1400) -> dict:
    """Fast before/after preview for the UI sliders: runs on a downscaled copy, stores nothing."""
    img = load_bgr(path)
    h, w = img.shape[:2]
    s = max_side / max(h, w)
    if s < 1:
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    out, report = enh.enhance(img, profile, options)
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return {"image": "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode(), "report": report}


# ------------------------------------------------------------------ OCR + PDF

def tesseract_langs() -> list[str]:
    # No (working) Tesseract must not break engine.info — the UI shows "Khmer missing" and
    # only OCR itself fails, with its own error.
    try:
        return ocrmodels.langs()
    except (OSError, RuntimeError):
        return []


def _hocr_confidence(hocr: str) -> float | None:
    confs = [int(c) for c in re.findall(r"x_wconf (\d+)", hocr)]
    return round(sum(confs) / len(confs), 1) if confs else None


def ocr_item(cat: Catalog, item_id: str, version: int | None = None, langs: str = "khm+eng",
             psm: int = 3, progress: Progress = _noop) -> dict:
    """OCR every page of a version with Tesseract; attach full text, hOCR and a searchable PDF
    (page images + invisible text layer) as derivatives of that version."""
    import pikepdf

    v = cat.version(item_id, version)
    pages = v["pages"]
    if not pages:
        raise ValueError("version has no pages")
    available = set(tesseract_langs())
    missing = [l for l in langs.split("+") if l not in available]
    if missing:
        raise RuntimeError(f"Tesseract language data missing: {', '.join(missing)}")
    der = cat.version_dir(item_id, v["number"]) / "derivatives"
    work = der / "_ocr"
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, OMP_THREAD_LIMIT="1")

    def run(p):
        src = Path(p["path"])
        base = work / f"{p['seq']:04d}"
        inp = src
        # Tesseract embeds its input image in the PDF; give it a compact JPEG access copy.
        if src.suffix.lower() not in (".jpg", ".jpeg") or src.stat().st_size > 6_000_000:
            img = load_bgr(src)
            inp = work / f"{p['seq']:04d}_in.jpg"
            save_bgr(img, inp, quality=85)
        cmd = [TESSERACT, str(inp), str(base), *ocrmodels.tessdata_args(), "-l", langs, "--psm", str(psm), "--dpi", "300",
               "-c", "textonly_pdf=0", "pdf", "hocr", "txt"]
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"tesseract failed on page {p['seq']}: {r.stderr.strip()[-400:]}")
        text = (base.with_suffix(".txt")).read_text(encoding="utf-8")
        hocr = (base.with_suffix(".hocr")).read_text(encoding="utf-8")
        return p, base, text, _hocr_confidence(hocr)

    results = []
    with ThreadPoolExecutor(workers()) as ex:
        for i, res in enumerate(ex.map(run, pages), 1):
            results.append(res)
            progress(i, len(pages), f"OCR page {res[0]['seq']}")
    results.sort(key=lambda r: r[0]["seq"])

    # Merge page PDFs
    item = cat.get_item(item_id)
    md = item["metadata"]
    pdf_path = der / f"{item['accession']}.pdf"
    merged = pikepdf.new()
    for p, base, _, _ in results:
        with pikepdf.open(base.with_suffix(".pdf")) as one:
            merged.pages.extend(one.pages)
    merged.docinfo["/Title"] = md.get("title", item["accession"])
    if md.get("creator"):
        merged.docinfo["/Author"] = "; ".join(md["creator"])
    merged.docinfo["/Subject"] = md.get("description", "")
    merged.docinfo["/Keywords"] = "; ".join(md.get("subject", []))
    merged.docinfo["/Creator"] = "Lexi Digital Scan"
    merged.docinfo["/Producer"] = "Lexi Digital Scan (Tesseract OCR, pikepdf)"
    lang0 = (md.get("language") or ["km"])[0]
    merged.Root.Lang = pikepdf.String({"khm": "km", "eng": "en", "fra": "fr"}.get(lang0, lang0))
    merged.save(pdf_path, linearize=True)
    from . import pdfmeta

    pdfmeta.stamp(pdf_path, md, item["accession"])

    full_text = []
    confs = []
    for p, base, text, conf in results:
        cat.set_page_ocr(p["id"], text, conf)
        full_text.append(f"=== page {p['seq']} ===\n{text.strip()}\n")
        if conf is not None:
            confs.append(conf)
    txt_path = der / "fulltext.txt"
    txt_path.write_text("\n".join(full_text), encoding="utf-8")
    hocr_dir = der / "hocr"
    hocr_dir.mkdir(exist_ok=True)
    shutil.rmtree(hocr_dir / "machine", ignore_errors=True)   # a new OCR run supersedes old corrections
    for p, base, _, _ in results:
        shutil.copy2(base.with_suffix(".hocr"), hocr_dir / f"{p['seq']:04d}.hocr")
    shutil.rmtree(work, ignore_errors=True)

    avg = round(sum(confs) / len(confs), 1) if confs else None
    extra = {"langs": langs, "psm": psm, "avg_confidence": avg, "pages": len(results)}
    premis.record(cat, premis.CREATION, item_id, f"OCR ({langs}) of v{v['number']}: searchable PDF, full text, hOCR; "
                  f"mean confidence {avg}%", version_id=v["id"])
    cat.replace_derivative(v["id"], "pdf", pdf_path, extra=extra)
    cat.replace_derivative(v["id"], "text", txt_path, extra=extra)
    cat.reindex(item_id)
    return {"item": cat.get_item(item_id), "pdf": str(pdf_path), "avg_confidence": avg}


def build_pdf(cat: Catalog, item_id: str, version: int | None = None) -> dict:
    """Image-only PDF (no OCR) — for photos/maps where a text layer is pointless."""
    import img2pdf

    v = cat.version(item_id, version)
    item = cat.get_item(item_id)
    der = cat.version_dir(item_id, v["number"]) / "derivatives"
    der.mkdir(parents=True, exist_ok=True)
    out = der / f"{item['accession']}.pdf"
    with tempfile.TemporaryDirectory() as td:
        srcs = []
        for p in v["pages"]:
            src = Path(p["path"])
            if src.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                tmp = Path(td) / f"{p['seq']:04d}.jpg"
                save_bgr(load_bgr(src), tmp, quality=90)
                src = tmp
            srcs.append(str(src))
        out.write_bytes(img2pdf.convert(srcs, title=item["metadata"].get("title", item["accession"]),
                                        creator="Lexi Digital Scan"))
    from . import pdfmeta

    pdfmeta.stamp(out, item["metadata"], item["accession"])
    cat.replace_derivative(v["id"], "pdf", out, extra={"ocr": False})
    premis.record(cat, premis.CREATION, item_id, f"image-only PDF of v{v['number']}", version_id=v["id"])
    return {"item": cat.get_item(item_id), "pdf": str(out)}


# ------------------------------------------------------------------ 3D objects

def import_model(cat: Catalog, item_id: str, files: list[str], progress: Progress = _noop) -> dict:
    """Add a 3D model (or a scan-app zip) to an object item's ORIGINAL version.
    Files are copied byte-for-byte and locked; a GLB access copy and preview renders are derived."""
    from . import mesh3d

    v1 = cat.version(item_id, 1)
    mdir = cat.version_dir(item_id, 1) / "model"
    if mdir.exists() and any(mdir.iterdir()):
        raise ValueError("this item already has an original model — create a new item for another scan")
    mdir.mkdir(parents=True, exist_ok=True)
    stored: list[Path] = []
    for f in map(Path, files):
        if not f.exists():
            raise FileNotFoundError(str(f))
        if f.suffix.lower() == ".zip":
            sdir = cat.version_dir(item_id, 1) / "source"
            sdir.mkdir(parents=True, exist_ok=True)
            z = sdir / f.name
            shutil.copy2(f, z)
            cat.add_file(v1["id"], "source", z, readonly=True, extra={"source_name": f.name, "kind": "scan-zip"})
            stored += mesh3d.unpack_zip(z, mdir)
        elif f.suffix.lower() in mesh3d.MODEL_EXT | mesh3d.PART_EXT:
            dest = mdir / f.name
            shutil.copy2(f, dest)
            stored.append(dest)
        else:
            raise ValueError(f"unsupported 3D file: {f.name}")
    primary = mesh3d.pick_primary(stored)
    if not primary:
        raise ValueError("no 3D model file found (expected .glb, .gltf, .obj, .ply, .stl or .usdz)")
    for p in stored:
        if p == primary:
            continue
        cat.add_file(v1["id"], "model-part", p, readonly=True, extra={"name": p.relative_to(mdir).as_posix()})
    progress(1, 3, "Model stored")
    info = _finish_model_version(cat, item_id, 1, primary, original=True)
    premis.record(cat, premis.INGESTION, item_id, f"3D model ingested ({primary.name}, {len(stored)} files); stored read-only",
                  version_id=v1["id"])
    progress(3, 3, "Previews rendered")
    return {"item": cat.get_item(item_id), **info}


def _finish_model_version(cat: Catalog, item_id: str, number: int, model_path: Path, original: bool,
                          extra_params: dict | None = None) -> dict:
    """Register the version's model file, its GLB access copy, previews and stats."""
    from . import mesh3d

    v = cat.version(item_id, number)
    der = cat.version_dir(item_id, number) / "derivatives"
    der.mkdir(parents=True, exist_ok=True)
    convertible = model_path.suffix.lower() in mesh3d.CONVERTIBLE
    is_glb = model_path.suffix.lower() == ".glb"
    cat.add_file(v["id"], "model", model_path, readonly=original,
                 extra={"primary": True, "access": is_glb, "format": model_path.suffix.lower().lstrip("."),
                        "name": model_path.name})
    st: dict = {"convertible": convertible}
    if convertible:
        scene = mesh3d.load_scene(model_path)
        st.update(mesh3d.stats(scene))
        if not is_glb:
            access = mesh3d.export_glb(scene, der / "access.glb")
            cat.add_file(v["id"], "model", access, extra={"access": True, "derived": True, "format": "glb"})
        try:
            mesh = mesh3d.to_single_mesh(scene)
            views = mesh3d.render_views(mesh)
            for i, (name, img) in enumerate(views.items(), 1):
                pth = der / f"preview-{name}.png"
                img.save(pth, optimize=True)
                cat.add_file(v["id"], "preview", pth, seq=i, width=img.width, height=img.height, extra={"view": name})
            sheet = mesh3d.contact_sheet(views)
            sp = der / "preview-sheet.png"
            sheet.save(sp, optimize=True)
            cat.add_file(v["id"], "preview", sp, seq=99, width=sheet.width, height=sheet.height, extra={"view": "sheet"})
        except ValueError as e:  # point cloud only
            st["preview_error"] = str(e)
    cat.update_version_params(v["id"], {"model": st, **(extra_params or {})})
    cat.reindex(item_id)
    return {"stats": st}


def clean_model(cat: Catalog, item_id: str, options: dict | None = None, from_version: int | None = None,
                progress: Progress = _noop) -> dict:
    """Clean-up as a NEW version (floaters, holes, decimation, orientation, real size)."""
    from . import mesh3d

    item = cat.get_item(item_id)
    src = cat.version(item_id, from_version)
    access = next((d for d in src["derivatives"] + src["pages"] if d["role"] == "model" and d["extra"].get("access")), None)
    primary = next((d for d in src["derivatives"] if d["role"] == "model" and d["extra"].get("primary")), None)
    model = access or primary
    if not model:
        raise ValueError(f"v{src['number']} has no model to clean")
    opts = {"remove_floaters": True, "floater_pct": 2.0, "close_holes": False, "target_faces": 0, "center": True,
            **(options or {})}
    progress(0, 3, "Loading model")
    mesh = mesh3d.to_single_mesh(mesh3d.load_scene(Path(model["path"])))
    with tempfile.TemporaryDirectory() as td:
        progress(1, 3, "Cleaning mesh")
        cleaned, report = mesh3d.clean(mesh, opts, Path(td))
    nv = cat.new_version(item_id, "edited", "Cleaned 3D model", src["number"], {"options": opts})
    out = cat.version_dir(item_id, nv["number"]) / "model" / f"{item['accession']}.glb"
    mesh3d.export_glb(cleaned, out)
    progress(2, 3, "Rendering previews")
    info = _finish_model_version(cat, item_id, nv["number"], out, original=False,
                                 extra_params={"options": opts, "report": report, "from_version": src["number"]})
    premis.record(cat, premis.CREATION, item_id, f"3D clean-up version {nv['number']} from v{src['number']}",
                  version_id=nv["id"], outcome_detail=report)
    return {"item": cat.get_item(item_id), "report": report, **info}


def object_coverage(cat: Catalog, item_id: str, progress: Progress = _noop) -> dict:
    from . import photogrammetry as pg

    pages = cat.version(item_id, 1)["pages"]
    res = pg.check_coverage(pages, progress)
    cat.update_version_params(cat.version(item_id, 1)["id"], {"coverage": res})
    return res


def object_reconstruct(cat: Catalog, item_id: str, backend: str = "auto", quality: str = "medium",
                       progress: Progress = _noop) -> dict:
    """Photos (v1 pages) → 3D model as a NEW version (kind 'reconstructed')."""
    from . import photogrammetry as pg

    item = cat.get_item(item_id)
    if item["type"] != "object":
        raise ValueError("reconstruction is for 3D object items")
    pages = cat.version(item_id, 1)["pages"]
    if len(pages) < 12:
        raise ValueError(f"only {len(pages)} photos — take at least 40 in 2–3 orbits around the object")
    caps = pg.backends()
    backend = caps["auto"] if backend == "auto" else backend
    if backend in ("apple", "colmap") and not caps[backend]:
        raise RuntimeError(f"backend '{backend}' is not available on this computer (auto would use {caps['auto']})")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "model.glb"
        if backend == "preview":
            info = pg.preview_mesh(pages, out, progress)
        elif backend == "colmap":
            info = pg.colmap_dense(pages, out, caps["colmap_path"], quality, progress)
        else:
            from . import mesh3d

            obj = pg.apple_object_capture(pages, Path(td) / "oc", caps["objcap"],
                                          {"low": "reduced", "medium": "medium", "high": "full"}[quality], progress)
            mesh3d.export_glb(mesh3d.load_scene(obj), out)
            info = {"backend": "apple", "quality": quality}
        label = {"preview": "3D preview (coarse, from photos)", "colmap": "3D model (COLMAP)",
                 "apple": "3D model (Object Capture)"}[backend]
        nv = cat.new_version(item_id, "reconstructed", label, 1, {"reconstruction": info})
        dest = cat.version_dir(item_id, nv["number"]) / "model" / f"{item['accession']}.glb"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out, dest)
    fin = _finish_model_version(cat, item_id, nv["number"], dest, original=False,
                                extra_params={"reconstruction": info})
    premis.record(cat, premis.CREATION, item_id, f"3D reconstruction ({backend}) from {len(pages)} photos → v{nv['number']}",
                  version_id=nv["id"], outcome_detail=info)
    return {"item": cat.get_item(item_id), "reconstruction": info, **fin}



def correct_ocr(cat: Catalog, item_id: str, file_id: str, text: str) -> dict:
    """Staff correction of one page's OCR text. The machine text is kept in the page's extra
    (first correction only); search, full text, export, hOCR/ALTO AND the searchable PDF's
    invisible text layer use the corrected text (ocrlayer: corrected words aligned to the
    machine word boxes; the machine hOCR is kept in derivatives/hocr/machine/)."""
    item = cat.get_item(item_id)
    for v in item["versions"]:
        page = next((p for p in v["pages"] if p["id"] == file_id), None)
        if page:
            break
    else:
        raise KeyError("page not found")
    if page["ocr_text"] is None:
        raise ValueError("this page has no OCR text yet")
    extra = dict(page["extra"])
    extra.setdefault("ocr_machine", page["ocr_text"])
    extra["ocr_corrected_at"] = now()
    cat.set_page_ocr(file_id, text, page["ocr_conf"])
    cat.update_file_extra(file_id, extra)
    # rebuild this version's full text derivative
    v = cat.version(item_id, v["number"])
    der = cat.version_dir(item_id, v["number"]) / "derivatives"
    txt = der / "fulltext.txt"
    txt.write_text("\n".join(f"=== page {p['seq']} ===\n{(p['ocr_text'] or '').strip()}\n" for p in v["pages"]),
                   encoding="utf-8")
    corrected_pages = sum(1 for p in v["pages"] if p["extra"].get("ocr_machine") is not None)
    old = next((d for d in v["derivatives"] if d["role"] == "text"), None)
    cat.replace_derivative(v["id"], "text", txt, extra={**((old or {}).get("extra") or {}), "corrected_pages": corrected_pages})
    layer = _rewrite_text_layer(cat, item_id, v, page, text, corrected_pages)
    premis.record(cat, premis.METADATA_MODIFICATION, item_id, f"OCR text of page {page['seq']} (v{v['number']}) corrected; "
                  "machine text retained" + (f"; PDF text layer + hOCR rewritten ({layer['changed']} word(s) changed"
                                             + (f", {layer['relaid_lines']} line(s) laid out again" if layer.get("relaid_lines") else "")
                                             + (f", {layer['new_lines']} new line(s)" if layer.get("new_lines") else "") + ")"
                                             if layer else ""), version_id=v["id"], file_id=file_id)
    cat.reindex(item_id)
    return cat.get_item(item_id)



def _rewrite_text_layer(cat: Catalog, item_id: str, v: dict, page: dict, text: str, corrected_pages: int) -> dict | None:
    """Corrected text → hOCR words → the PDF's invisible text layer (see ocrlayer)."""
    from . import ocrlayer, pdfmeta

    der = cat.version_dir(item_id, v["number"]) / "derivatives"
    hocr = der / "hocr" / f"{page['seq']:04d}.hocr"
    pdf = next((d for d in v["derivatives"] if d["role"] == "pdf"), None)
    if not hocr.exists():
        return None
    machine = der / "hocr" / "machine" / hocr.name
    if not machine.exists():
        machine.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(hocr, machine)
    new, stats = ocrlayer.corrected_hocr(machine.read_text(encoding="utf-8"), text)
    tmp = hocr.with_suffix(".tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, hocr)
    if pdf and (pdf.get("extra") or {}).get("langs"):          # an OCR PDF, not an image-only one
        idx = [p["seq"] for p in v["pages"]].index(page["seq"])
        ocrlayer.rewrite_pdf(Path(pdf["path"]), {idx: new})
        item = cat.get_item(item_id)
        pdfmeta.stamp(Path(pdf["path"]), item["metadata"], item["accession"])
        cat.replace_derivative(v["id"], "pdf", Path(pdf["path"]),
                               extra={**(pdf.get("extra") or {}), "text_layer": "corrected" if corrected_pages else "machine",
                                      "corrected_pages": corrected_pages})
    return stats


def ai_restore_item(cat: Catalog, item_id: str, from_version: int | None = None, out_scale: int = 2,
                    clean_first: bool = True, progress: Progress = _noop) -> dict:
    """Real-ESRGAN restoration as a NEW version, kind 'ai-restored' (never the default export)."""
    from . import restore

    src = cat.version(item_id, from_version)
    if src["kind"] == "ai-restored":
        raise ValueError("restore from an original or enhanced version, not from an AI result")
    pages = src["pages"]
    if not pages:
        raise ValueError("version has no pages")
    params = {"model": restore.MODEL_NAME, "out_scale": out_scale, "clean_first": clean_first,
              "from_version": src["number"], "notice": "AI-generated detail — not a faithful copy of the original"}
    nv = cat.new_version(item_id, "ai-restored", f"AI restored (Real-ESRGAN ×{out_scale})", src["number"], params)
    out_dir = cat.version_dir(item_id, nv["number"]) / "pages"
    for i, p in enumerate(pages, 1):
        img = load_bgr(p["path"])
        if clean_first:
            img = enh.remove_dust_scratches(img)  # the network keeps scratches it is given
        res = restore.restore(img, out_scale=out_scale,
                              progress=lambda d, t, m: progress((i - 1) * t + d, len(pages) * t, m))
        dest = out_dir / f"{p['seq']:04d}.jpg"
        w, h = save_bgr(res, dest, quality=93)
        cat.add_file(nv["id"], "page", dest, seq=p["seq"], width=w, height=h,
                     extra={"from_file": p["id"], "steps": ["ai_restore"], "ai": True})
    premis.record(cat, premis.CREATION, item_id, f"AI restoration ({restore.MODEL_NAME}, x{out_scale}) of v{src['number']} "
                  f"→ v{nv['number']} — AI-generated detail", version_id=nv["id"])
    return cat.get_item(item_id)

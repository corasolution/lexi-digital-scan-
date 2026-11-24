"""Interoperability outputs: ALTO 4 OCR (from Tesseract hOCR), IIIF Presentation 3 manifests, ARK IDs."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

XH = "{http://www.w3.org/1999/xhtml}"
_BBOX = re.compile(r"bbox (\d+) (\d+) (\d+) (\d+)")
_CONF = re.compile(r"x_wconf (\d+)")


def _bbox(title: str):
    m = _BBOX.search(title or "")
    return tuple(int(x) for x in m.groups()) if m else None


def hocr_to_alto(hocr: str, image_name: str = "", lang_default: str | None = None) -> str:
    """ALTO 4.4 from Tesseract hOCR: Page → TextBlock (ocr_carea) → TextLine → String (+WC confidence, SP)."""
    root = ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", hocr, flags=re.S))
    page = next(e for e in root.iter() if e.get("class") == "ocr_page")
    px = _bbox(page.get("title")) or (0, 0, 0, 0)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<alto xmlns="http://www.loc.gov/standards/alto/ns-v4#" '
           'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
           'xsi:schemaLocation="http://www.loc.gov/standards/alto/ns-v4# http://www.loc.gov/alto/v4/alto-4-4.xsd">',
           '<Description><MeasurementUnit>pixel</MeasurementUnit><sourceImageInformation>'
           f'<fileName>{escape(image_name)}</fileName></sourceImageInformation>'
           '<OCRProcessing ID="OCR1"><ocrProcessingStep><processingSoftware><softwareName>Tesseract</softwareName>'
           '</processingSoftware></ocrProcessingStep></OCRProcessing></Description>',
           f'<Layout><Page ID="P1" PHYSICAL_IMG_NR="1" WIDTH="{px[2]}" HEIGHT="{px[3]}">'
           f'<PrintSpace HPOS="0" VPOS="0" WIDTH="{px[2]}" HEIGHT="{px[3]}">']
    nb = nl = nw = 0
    for blk in (e for e in page.iter() if e.get("class") == "ocr_carea"):
        bb = _bbox(blk.get("title"))
        if not bb:
            continue
        nb += 1
        block_lines = []
        for par in (e for e in blk.iter() if e.get("class") == "ocr_par"):
            lang = par.get("lang") or lang_default
            for line in (e for e in par.iter() if e.get("class") in ("ocr_line", "ocr_caption", "ocr_header", "ocr_textfloat")):
                lb = _bbox(line.get("title"))
                words = [w for w in line.iter() if w.get("class") == "ocrx_word" and "".join(w.itertext()).strip()]
                if not lb or not words:
                    continue
                nl += 1
                parts = []
                for k, w in enumerate(words):
                    wb = _bbox(w.get("title"))
                    if not wb:
                        continue
                    nw += 1
                    c = _CONF.search(w.get("title") or "")
                    if k:
                        parts.append("<SP/>")
                    parts.append(f'<String ID="S{nw}" HPOS="{wb[0]}" VPOS="{wb[1]}" WIDTH="{wb[2] - wb[0]}" '
                                 f'HEIGHT="{wb[3] - wb[1]}" CONTENT={quoteattr("".join(w.itertext()).strip())}'
                                 + (f' WC="{int(c.group(1)) / 100:.2f}"' if c else "") + "/>")
                block_lines.append(f'<TextLine ID="L{nl}" HPOS="{lb[0]}" VPOS="{lb[1]}" WIDTH="{lb[2] - lb[0]}" '
                                   f'HEIGHT="{lb[3] - lb[1]}"' + (f' LANG="{escape(lang)}"' if lang else "")
                                   + ">" + "".join(parts) + "</TextLine>")
        if block_lines:
            out.append(f'<TextBlock ID="B{nb}" HPOS="{bb[0]}" VPOS="{bb[1]}" WIDTH="{bb[2] - bb[0]}" HEIGHT="{bb[3] - bb[1]}">'
                       + "".join(block_lines) + "</TextBlock>")
    out.append("</PrintSpace></Page></Layout></alto>")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ IIIF

def _lang_map(text: str | None) -> dict:
    from .romanize import has_khmer

    if not text:
        return {"none": ["[Untitled]"]}
    return {"km": [text]} if has_khmer(text) else {"en": [text]}


def iiif_manifest(item: dict, files: list[dict], base: str, rights_uri: str | None = None,
                  provider: str = "Lexi Core") -> dict:
    """IIIF Presentation API 3.0. `files` = package files (use, href, seq, mime, width/height for images).
    `base` = public URL of this item's folder in the eLibrary (…/<accession>/)."""
    md = item["metadata"]
    base = base.rstrip("/") + "/"
    mid = base + "iiif/manifest.json"
    meta = []
    for label, key in (("Accession", "identifier"), ("Creator", "creator"), ("Date", "date"), ("Language", "language"),
                       ("Subject", "subject"), ("Reference code", None), ("Romanised title", "title_romanized")):
        v = (item.get("arrangement") or {}).get("reference_code") if key is None else md.get(key)
        if v:
            meta.append({"label": {"en": [label]}, "value": {"none": v if isinstance(v, list) else [str(v)]}})
    images = sorted((f for f in files if f["use"] == "access-image"), key=lambda f: f.get("seq") or 0)
    canvases = []
    for f in images:
        cid = f"{mid[:-len('manifest.json')]}canvas/p{f['seq']}"
        w, h = f.get("width") or 1000, f.get("height") or 1400
        canvas = {"id": cid, "type": "Canvas", "label": {"none": [f"p. {f['seq']}"]}, "width": w, "height": h,
                  "items": [{"id": cid + "/page", "type": "AnnotationPage", "items": [{
                      "id": cid + "/page/image", "type": "Annotation", "motivation": "painting", "target": cid,
                      "body": {"id": base + f["href"], "type": "Image", "format": f.get("mime") or "image/jpeg",
                               "width": w, "height": h}}]}]}
        tiles = next((t for t in (item.get("iiif_tiles") or []) if t["seq"] == f["seq"]), None)
        if tiles:   # deep zoom: level-0 static tile service next to the manifest
            canvas["items"][0]["items"][0]["body"]["service"] = [
                {"id": base + tiles["dir"], "type": "ImageService3", "profile": "level0"}]
        alto = next((a for a in files if a["use"] == "alto" and a.get("seq") == f["seq"]), None)
        if alto:
            canvas["seeAlso"] = [{"id": base + alto["href"], "type": "Dataset", "format": "application/xml",
                                  "profile": "http://www.loc.gov/standards/alto/ns-v4#"}]
        canvases.append(canvas)
    man = {"@context": "http://iiif.io/api/presentation/3/context.json", "id": mid, "type": "Manifest",
           "label": _lang_map(md.get("title")), "metadata": meta, "items": canvases,
           "provider": [{"id": "https://lexicoretech.com", "type": "Agent", "label": {"en": [provider]}}],
           "viewingDirection": "left-to-right",
           "behavior": ["paged"] if item["type"] in ("book", "pdf", "document") and len(canvases) > 1 else ["individuals"]}
    if md.get("rights"):
        man["requiredStatement"] = {"label": {"en": ["Rights"]}, "value": {"none": [md["rights"]]}}
    if rights_uri:
        man["rights"] = rights_uri
    if md.get("description"):
        man["summary"] = _lang_map(md["description"])
    pdf = next((f for f in files if f["use"] == "access-pdf"), None)
    if pdf:
        man["rendering"] = [{"id": base + pdf["href"], "type": "Text", "label": {"en": ["Searchable PDF"]},
                             "format": "application/pdf"}]
    if md.get("ark"):
        man["homepage"] = [{"id": f"https://n2t.net/{md['ark']}", "type": "Text", "label": {"en": ["Persistent link"]},
                            "format": "text/html"}]
    return man


# ------------------------------------------------------------------ IIIF Image API 3, level 0 (static tiles)

TILE = 512


def iiif_tiles(src: Path, out_dir: Path, service_id: str, tile: int = TILE, quality: int = 85) -> dict:
    """Pre-render a level-0 IIIF Image API 3 service: info.json + every tile at every scale factor,
    in canonical URL form ({region}/{w},{h}/0/default.jpg), plus a few whole-image sizes. Any static
    web server (the eLibrary's disk) then gives Mirador / Universal Viewer / OpenSeadragon deep zoom
    of a large map without an image server. `service_id` = public URL of out_dir."""
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = None
    from .ops import load_bgr
    import cv2

    rgb = cv2.cvtColor(load_bgr(src), cv2.COLOR_BGR2RGB)
    im = Image.fromarray(rgb)
    W, H = im.size
    out_dir.mkdir(parents=True, exist_ok=True)
    n = 0

    def save(img, rel):
        nonlocal n
        p = out_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        img.save(p, "JPEG", quality=quality, optimize=True)
        n += 1

    factors, s = [], 1
    while True:
        factors.append(s)
        if (W + s - 1) // s <= tile and (H + s - 1) // s <= tile:
            break
        s *= 2
    for s in factors:
        level = im if s == 1 else im.resize(((W + s - 1) // s, (H + s - 1) // s), Image.LANCZOS)
        step = tile * s
        for y in range(0, H, step):
            for x in range(0, W, step):
                rw, rh = min(step, W - x), min(step, H - y)
                w, h = (rw + s - 1) // s, (rh + s - 1) // s
                region = "full" if (x, y, rw, rh) == (0, 0, W, H) else f"{x},{y},{rw},{rh}"
                lx, ly = x // s, y // s
                save(level.crop((lx, ly, lx + w, ly + h)), f"{region}/{w},{h}/0/default.jpg")
    sizes = []
    for long_side in (150, 600, 1200):
        if long_side < max(W, H):
            k = long_side / max(W, H)
            w, h = max(1, round(W * k)), max(1, round(H * k))
            if not (out_dir / f"full/{w},{h}/0/default.jpg").exists():
                save(im.resize((w, h), Image.LANCZOS), f"full/{w},{h}/0/default.jpg")
            sizes.append({"width": w, "height": h})
    sizes.append({"width": W, "height": H})
    if not (out_dir / f"full/{W},{H}/0/default.jpg").exists():
        save(im, f"full/{W},{H}/0/default.jpg")
    info = {"@context": "http://iiif.io/api/image/3/context.json", "id": service_id.rstrip("/"), "type": "ImageService3",
            "protocol": "http://iiif.io/api/image", "profile": "level0", "width": W, "height": H,
            "sizes": sizes, "tiles": [{"width": tile, "height": tile, "scaleFactors": factors}]}
    (out_dir / "info.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return {"width": W, "height": H, "tiles": n, "scale_factors": factors}


# ------------------------------------------------------------------ ARK

def ark_settings(cat) -> dict:
    p = cat.root / "archive.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    return {"naan": s.get("ark_naan"), "shoulder": s.get("ark_shoulder", "l1")}


def set_ark_settings(cat, naan: str | None = None, shoulder: str | None = None) -> dict:
    if naan is not None and naan and not re.fullmatch(r"\d{5}", naan):
        raise ValueError("an ARK NAAN is 5 digits (request one free at arks.org)")
    if shoulder is not None and not re.fullmatch(r"[a-z][a-z0-9]{0,7}\d?", shoulder or "x"):
        raise ValueError("shoulder: lowercase letters/digits, e.g. l1, mpwt1")
    p = cat.root / "archive.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    if naan is not None:
        s["ark_naan"] = naan or None
    if shoulder is not None:
        s["ark_shoulder"] = shoulder
    p.write_text(json.dumps(s, indent=2, ensure_ascii=False))
    return ark_settings(cat)


def mint_ark(cat, item: dict) -> str | None:
    """ark:/NAAN/<shoulder><accession> — hyphens are insignificant in ARKs, so they are dropped."""
    st = ark_settings(cat)
    if not st["naan"]:
        return None
    if item["metadata"].get("ark"):
        return item["metadata"]["ark"]
    ark = f"ark:/{st['naan']}/{st['shoulder']}{item['accession'].lower().replace('-', '')}"
    cat.set_metadata(item["id"], {"ark": ark})
    from . import premis

    premis.record(cat, premis.METADATA_MODIFICATION, item["id"], f"persistent identifier minted: {ark}")
    return ark

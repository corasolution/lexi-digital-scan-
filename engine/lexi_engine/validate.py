"""Format identification and validation.

identify(path): Siegfried (`sf`, PRONOM PUIDs) — bundled with the app since v1.25 (LEXI_SF = the
                binary, LEXI_SF_HOME = its folder with default.sig, both set by the desktop app),
                else one on PATH — the tool archives use; else a built-in signature check
                (format name + MIME, no PUID: we don't guess PUIDs).
identify_many(paths): one Siegfried run for many files (an item, an export package).
validate(path): JHOVE (TIFF/JPEG/PDF) and veraPDF (PDF/A) when installed; otherwise built-in
                checks: images fully decoded, PDFs parsed with two independent libraries
                (pikepdf + PDFium), PDF/A claims read from XMP and flagged "claimed, not validated".
Results are recorded as PREMIS "format identification" / "validation" events.
Set LEXI_SF (+ LEXI_SF_HOME), LEXI_JHOVE, LEXI_VERAPDF to point at the tools.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

SIGS = [  # (magic, offset, name, mime)
    (b"\xff\xd8\xff", 0, "JPEG", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", 0, "PNG", "image/png"),
    (b"II*\x00", 0, "TIFF", "image/tiff"),
    (b"MM\x00*", 0, "TIFF", "image/tiff"),
    (b"%PDF-", 0, "PDF", "application/pdf"),
    (b"glTF", 0, "glTF binary (GLB)", "model/gltf-binary"),
    (b"ftypheic", 4, "HEIC", "image/heic"),
    (b"ftypmif1", 4, "HEIF", "image/heif"),
    (b"PK\x03\x04", 0, "ZIP", "application/zip"),
    (b"RIFF", 0, "RIFF (WebP?)", "image/webp"),
    (b"ply", 0, "PLY", "application/ply"),
]


def _tool(env: str, *names: str) -> str | None:
    for c in (os.environ.get(env), *names):
        if c and shutil.which(c):
            return shutil.which(c)
    return None


def _sf_home() -> str | None:
    h = os.environ.get("LEXI_SF_HOME")
    return h if h and (Path(h) / "default.sig").is_file() else None


def _sf_cmd(sf: str) -> list[str]:
    h = _sf_home()
    return [sf, "-home", h] if h else [sf]


_SF_INFO: dict[str, dict] = {}


def siegfried_info(sf: str | None = None) -> dict | None:
    """Version, signature file and PRONOM release of the Siegfried in use (``sf -version``), cached."""
    sf = sf or _tool("LEXI_SF", "sf")
    if not sf:
        return None
    key = f"{sf}|{_sf_home()}"
    if key not in _SF_INFO:
        info = {"path": sf, "home": _sf_home(), "bundled": bool(_sf_home())}
        try:
            out = subprocess.run(_sf_cmd(sf) + ["-version"], capture_output=True, text=True, timeout=30).stdout
            m = re.search(r"siegfried\s+(\S+)", out)
            info["version"] = m.group(1) if m else None
            m = re.search(r"(\S+\.sig)\s*\(([^)]*)\)", out)
            info["signature"], info["signature_date"] = (Path(m.group(1)).name, m.group(2)) if m else (None, None)
            m = re.search(r"DROID_SignatureFile_V(\d+)", out)
            info["pronom"] = f"v{m.group(1)}" if m else None
        except Exception as e:  # noqa: BLE001 — a broken sf only means no PUIDs
            info["error"] = str(e)
        _SF_INFO[key] = info
    return _SF_INFO[key]


def tools() -> dict:
    sf = _tool("LEXI_SF", "sf")
    return {"siegfried": sf, "siegfried_info": siegfried_info(sf) if sf else None,
            "jhove": _tool("LEXI_JHOVE", "jhove"), "verapdf": _tool("LEXI_VERAPDF", "verapdf")}


def _by_signature(p: Path) -> dict:
    head = p.open("rb").read(16)
    for magic, off, name, mime in SIGS:
        if head[off:off + len(magic)] == magic:
            return {"format": name, "puid": None, "mime": mime, "tool": "signature"}
    return {"format": "unknown", "puid": None, "mime": "application/octet-stream", "tool": "signature"}


def identify_many(paths: list[str | Path], chunk: int = 200) -> dict[str, dict]:
    """{str(path): identification} for every path, Siegfried in as few runs as possible."""
    ps = [Path(p) for p in paths]
    out: dict[str, dict] = {}
    sf = _tool("LEXI_SF", "sf")
    if sf:
        info = siegfried_info(sf) or {}
        sig = info.get("signature") and f"{info['signature']} ({info.get('pronom') or info.get('signature_date') or '?'})"
        for k in range(0, len(ps), chunk):
            part = ps[k:k + chunk]
            try:
                r = subprocess.run(_sf_cmd(sf) + ["-json", "-nr", *map(str, part)], capture_output=True, text=True,
                                   timeout=60 + 5 * len(part))
                res = json.loads(r.stdout)["files"]
            except Exception:  # noqa: BLE001 — fall back to signatures below
                continue
            names = {os.path.normpath(f.get("filename", "")): f for f in res}
            for i, p in enumerate(part):
                f = names.get(os.path.normpath(str(p))) or (res[i] if len(res) == len(part) else None)
                m = next((x for x in (f or {}).get("matches") or [] if x.get("ns", "pronom") == "pronom"), None)
                if not m or m.get("id") in (None, "", "UNKNOWN"):
                    continue
                out[str(p)] = {"format": m.get("format"), "puid": m.get("id"), "mime": m.get("mime") or _by_signature(p)["mime"],
                               "version": m.get("version") or None, "tool": "siegfried", "basis": m.get("basis"),
                               "warning": m.get("warning") or None, "signature": sig}
    for p in ps:
        out.setdefault(str(p), _by_signature(p))
    return out


def identify(path: str | Path) -> dict:
    return identify_many([path])[str(Path(path))]


def validate(path: str | Path, fmt: dict | None = None) -> dict:
    p = Path(path)
    fmt = fmt or identify(p)
    msgs: list[str] = []
    ok = True
    t = tools()
    try:
        from .ops import RAW_EXT

        if p.suffix.lower() in RAW_EXT:
            import rawpy

            with rawpy.imread(str(p)) as r:
                raw = r.raw_image_visible
                msgs.append(f"camera RAW {r.sizes.width}×{r.sizes.height}, {r.num_colors} colours, "
                            f"white level {r.white_level}, decoded with LibRaw (rawpy)")
                ok = ok and raw.size > 0
            fmt = {**fmt, "format": "DNG" if p.suffix.lower() == ".dng" else f"Camera RAW ({p.suffix[1:].upper()})",
                   "mime": "image/x-adobe-dng" if p.suffix.lower() == ".dng" else "image/x-raw"}
        elif fmt["mime"].startswith("image/"):
            from PIL import Image

            try:
                import pillow_heif

                pillow_heif.register_heif_opener()
            except ImportError:
                pass
            with Image.open(p) as im:
                im.verify()
            with Image.open(p) as im:
                im.load()  # full decode: truncated files fail here
                msgs.append(f"{im.format} {im.width}×{im.height} {im.mode} decoded")
            if t["jhove"] and fmt["mime"] in ("image/tiff", "image/jpeg"):
                module = "TIFF-hul" if fmt["mime"] == "image/tiff" else "JPEG-hul"
                r = subprocess.run([t["jhove"], "-m", module, "-h", "json", str(p)], capture_output=True, text=True, timeout=300)
                status = json.loads(r.stdout)["jhove"]["repInfo"][0]["status"]
                msgs.append(f"JHOVE: {status}")
                ok = ok and status.startswith("Well-Formed and valid")
        elif fmt["mime"] == "application/pdf":
            import pikepdf
            import pypdfium2 as pdfium

            with pikepdf.open(p) as pdf:
                n = len(pdf.pages)
                meta = pdf.open_metadata()
                part = meta.get("pdfaid:part")
            doc = pdfium.PdfDocument(str(p))
            n2 = len(doc)
            doc.close()
            if n != n2:
                ok = False
                msgs.append(f"page count disagrees between parsers ({n} vs {n2})")
            msgs.append(f"PDF {n} pages parsed by pikepdf and PDFium")
            if part:
                if t["verapdf"]:
                    r = subprocess.run([t["verapdf"], "--format", "json", str(p)], capture_output=True, text=True, timeout=600)
                    compliant = '"compliant" : true' in r.stdout or '"isCompliant":true' in r.stdout.replace(" ", "")
                    ok = ok and compliant
                    msgs.append(f"veraPDF: PDF/A-{part} {'compliant' if compliant else 'NOT compliant'}")
                else:
                    msgs.append(f"PDF/A-{part} claimed in XMP (install veraPDF to validate)")
        elif fmt["mime"] == "model/gltf-binary":
            try:
                import trimesh
            except ImportError:
                msgs.append("glTF not validated (3D tools not in this edition)")
            else:
                trimesh.load(str(p), force="scene")
                msgs.append("glTF binary loads")
        else:
            msgs.append("no validator for this format")
    except Exception as e:
        ok = False
        msgs.append(f"invalid: {e}")
    return {"valid": ok, "format": fmt, "messages": msgs, "tool": "jhove/verapdf" if (t["jhove"] or t["verapdf"]) else "built-in"}


def validate_item(cat, item: dict) -> dict:
    """Validate every file of every version; returns per-file results + overall verdict."""
    todo = [(v, f) for v in item["versions"] for f in v["pages"] + v["derivatives"]
            if f["role"] not in ("hocr", "text", "model-part")]
    ids = identify_many([f["path"] for _, f in todo])          # one Siegfried run for the whole item
    results = []
    for v, f in todo:
        fmt = ids[str(Path(f["path"]))]
        r = validate(f["path"], fmt)
        results.append({"file": f["rel_path"], "version": v["number"], "role": f["role"], **r})
        if f.get("id"):  # keep the identification with the file, so exports and AIPs can cite it
            cat.update_file_extra(f["id"], {"format_id": {k: r["format"].get(k) for k in
                                                          ("puid", "format", "version", "mime", "tool", "signature")}},
                                  merge=True)
    return {"valid": all(r["valid"] for r in results), "files": results,
            "identified_by": "siegfried" if any(r["format"].get("tool") == "siegfried" for r in results) else "signature"}

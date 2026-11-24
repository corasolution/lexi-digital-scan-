"""PDF metadata + archival PDF/A.

stamp(pdf, md)   writes Dublin Core into the PDF's XMP packet (dc:title, creator, subject,
                 description, language, rights, identifier, date) and the classic DocInfo, so the
                 file carries its own catalogue record wherever it is copied.
to_pdfa(in, out) PDF/A-2b via Ghostscript (optional, uses the system/bundled `gs`; set LEXI_GS).
                 Ghostscript is AGPL — it is NOT bundled; installers can point to an install.
                 The OCR text layer survives (render mode 3 text is kept by pdfwrite).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ICC_CANDIDATES = [
    os.environ.get("LEXI_ICC", ""),
    "/usr/share/color/icc/ghostscript/srgb.icc",
    "/opt/homebrew/share/ghostscript/iccprofiles/srgb.icc",
    "/usr/local/share/ghostscript/iccprofiles/srgb.icc",
    r"C:\Program Files\gs\gs10.04.0\iccprofiles\srgb.icc",
]


def _list(v) -> list[str]:
    if v is None:
        return []
    return [str(x) for x in (v if isinstance(v, list) else [v]) if str(x).strip()]


def stamp(pdf_path: str | Path, md: dict, accession: str | None = None) -> None:
    import pikepdf

    with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            if md.get("title"):
                meta["dc:title"] = md["title"]
            if _list(md.get("creator")):
                meta["dc:creator"] = _list(md.get("creator"))
            if _list(md.get("subject")):
                meta["dc:subject"] = set(_list(md.get("subject")))
            if md.get("description"):
                meta["dc:description"] = md["description"]
            if _list(md.get("language")):
                meta["dc:language"] = set(_list(md.get("language")))
            if md.get("rights"):
                meta["dc:rights"] = md["rights"]
            if md.get("publisher"):
                meta["dc:publisher"] = set(_list(md.get("publisher")))
            ident = md.get("identifier") or accession
            if ident:
                meta["dc:identifier"] = ident
            meta["xmp:CreatorTool"] = "Lexi Digital Scan"
        pdf.docinfo["/Title"] = md.get("title", accession or "")
        if _list(md.get("creator")):
            pdf.docinfo["/Author"] = "; ".join(_list(md.get("creator")))
        if _list(md.get("subject")):
            pdf.docinfo["/Keywords"] = "; ".join(_list(md.get("subject")))
        pdf.save(pdf_path)


def gs_binary() -> str | None:
    for c in (os.environ.get("LEXI_GS"), "gs", "gswin64c", "gswin32c"):
        if c and shutil.which(c):
            return shutil.which(c)
    return None


def icc_profile() -> str | None:
    for c in ICC_CANDIDATES:
        if c and Path(c).is_file():
            return c
    return None


def to_pdfa(src: str | Path, dest: str | Path, title: str = "") -> None:
    gs, icc = gs_binary(), icc_profile()
    if not gs:
        raise RuntimeError("PDF/A needs Ghostscript (install it, or set LEXI_GS to gs / gswin64c)")
    if not icc:
        raise RuntimeError("PDF/A needs an sRGB ICC profile (set LEXI_ICC)")
    icc_ps = icc.replace("\\", "/")
    t = title.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    with tempfile.TemporaryDirectory() as td:
        defps = Path(td) / "PDFA_def.ps"
        defps.write_text(f"""%!
/ICCProfile ({icc_ps}) def
[/Title ({t}) /DOCINFO pdfmark
[/_objdef {{icc_PDFA}} /type /stream /OBJ pdfmark
[{{icc_PDFA}} <</N 3>> /PUT pdfmark
[{{icc_PDFA}} ICCProfile (r) file /PUT pdfmark
[/_objdef {{OutputIntent_PDFA}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFA}} <</Type /OutputIntent /S /GTS_PDFA1 /DestOutputProfile {{icc_PDFA}} /OutputConditionIdentifier (sRGB IEC61966-2.1)>> /PUT pdfmark
[{{Catalog}} <</OutputIntents [ {{OutputIntent_PDFA}} ]>> /PUT pdfmark
""", encoding="latin-1", errors="replace")
        cmd = [gs, "-dPDFA=2", "-dBATCH", "-dNOPAUSE", "-dNOOUTERSAVE", "-dQUIET", "-dPDFACompatibilityPolicy=1",
               "-sColorConversionStrategy=RGB", "-sDEVICE=pdfwrite", f"--permit-file-read={icc_ps}",
               f"-sOutputFile={dest}", str(defps), str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0 or not Path(dest).exists():
            raise RuntimeError(f"Ghostscript PDF/A conversion failed: {(r.stderr or r.stdout).strip()[-400:]}")


def describe(pdf_path: str | Path) -> dict:
    """What a PDF says about itself — for tests and the UI."""
    import pikepdf

    with pikepdf.open(pdf_path) as pdf:
        meta = pdf.open_metadata()
        out = {k: meta.get(k) for k in ("dc:title", "dc:creator", "dc:language", "dc:rights", "dc:identifier",
                                         "pdfaid:part", "pdfaid:conformance")}
        out["output_intents"] = "/OutputIntents" in pdf.Root
        out["pages"] = len(pdf.pages)
    return {k: (sorted(v) if isinstance(v, set) else v) for k, v in out.items()}

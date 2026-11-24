"""Export package for Lexi eLibrary bulk import.

A batch is a BagIt 1.0 bag (RFC 8493), zipped:

    LDS-EXP-<ts>.zip
      bagit.txt  bag-info.txt  manifest-sha256.txt  tagmanifest-sha256.txt
      data/
        import.csv                      one row per item (flat, for spreadsheet-style importers)
        batch.json                      machine-readable batch index (schema "lexi-scan/batch@1")
        items/<accession>/
          metadata.json                 schema "lexi-scan/item@1" (Dublin Core + local + files)
          dc.xml                        oai_dc record
          mets.xml                      METS: fileSec + physical structMap (page order)
          access/<accession>.pdf        searchable PDF (if built)
          images/0001.jpg ...           pages of the chosen version (default: latest)
          text/fulltext.txt, hocr/      OCR output (if any)
          masters/0001.tif ...          v1 originals (only when include_masters)
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import shutil
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from . import authority, elibrary_authors, ops
from .catalog import DC_FIELDS, Catalog, missing_required, now, sha256_file

IIIF_TILE_MIN_SIDE = 4000
SCHEMA_ITEM = "lexi-scan/item@1"
SCHEMA_BATCH = "lexi-scan/batch@1"


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def dc_xml(md: dict) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<oai_dc:dc xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/"'
             ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
             ' xmlns:dcterms="http://purl.org/dc/terms/">']
    for k in DC_FIELDS:
        tag = "dcterms:alternative" if k == "alternative" else f"dc:{k}"
        for val in _as_list(md.get(k)):
            lines.append(f"  <{tag}>{escape(str(val))}</{tag}>")
        extra = {"title": md.get("title_romanized"), "rights": md.get("rights_uri"), "identifier": md.get("ark"),
                 "type": md.get("genre")}.get(k)
        for val in _as_list(extra):  # romanised title, rights URI, ARK, genre terms as repeated DC elements
            lines.append(f"  <{tag}>{escape(str(val))}</{tag}>")
    lines.append("</oai_dc:dc>")
    return "\n".join(lines) + "\n"


def mix_xml(m: dict) -> str:
    """NISO MIX 2.0 subset from the capture-time technical metadata."""
    e = lambda v: escape(str(v))  # noqa: E731
    parts = ['<mix:mix xmlns:mix="http://www.loc.gov/mix/v20">',
             f'<mix:BasicDigitalObjectInformation><mix:FormatDesignation><mix:formatName>{e(m.get("formatName"))}'
             f'</mix:formatName></mix:FormatDesignation><mix:Compression><mix:compressionScheme>{e(m.get("compressionScheme"))}'
             '</mix:compressionScheme></mix:Compression></mix:BasicDigitalObjectInformation>',
             f'<mix:BasicImageInformation><mix:BasicImageCharacteristics><mix:imageWidth>{m.get("imageWidth")}</mix:imageWidth>'
             f'<mix:imageHeight>{m.get("imageHeight")}</mix:imageHeight><mix:PhotometricInterpretation>'
             f'<mix:colorSpace>{e(m.get("colorSpace"))}</mix:colorSpace>'
             + (f'<mix:ColorProfile><mix:IccProfile><mix:iccProfileName>{e(m["iccProfileName"])}</mix:iccProfileName>'
                '</mix:IccProfile></mix:ColorProfile>' if m.get("iccProfileName") else "")
             + '</mix:PhotometricInterpretation></mix:BasicImageCharacteristics></mix:BasicImageInformation>',
             f'<mix:ImageCaptureMetadata><mix:GeneralCaptureInformation><mix:captureDevice>{e(m.get("captureDevice") or "")}'
             '</mix:captureDevice></mix:GeneralCaptureInformation></mix:ImageCaptureMetadata>']
    if m.get("xSamplingFrequency"):
        f_ = m["xSamplingFrequency"]
        parts.append(f'<mix:ImageAssessmentMetadata><mix:SpatialMetrics><mix:samplingFrequencyUnit>in.</mix:samplingFrequencyUnit>'
                     f'<mix:xSamplingFrequency><mix:numerator>{int(round(f_ * 10))}</mix:numerator><mix:denominator>10</mix:denominator>'
                     f'</mix:xSamplingFrequency><mix:ySamplingFrequency><mix:numerator>{int(round(f_ * 10))}</mix:numerator>'
                     '<mix:denominator>10</mix:denominator></mix:ySamplingFrequency></mix:SpatialMetrics></mix:ImageAssessmentMetadata>')
    bits = m.get("bitsPerSample") or []
    if bits:
        parts.append(f'<mix:ImageColorEncoding><mix:BitsPerSample><mix:bitsPerSampleValue>{",".join(map(str, bits))}'
                     f'</mix:bitsPerSampleValue><mix:bitsPerSampleUnit>integer</mix:bitsPerSampleUnit></mix:BitsPerSample>'
                     f'<mix:samplesPerPixel>{m.get("samplesPerPixel")}</mix:samplesPerPixel></mix:ImageColorEncoding>')
    parts.append('</mix:mix>')
    return "".join(parts)


def mets_xml(acc: str, md: dict, files: list[dict], premis_href: str | None = None, arrangement: dict | None = None) -> str:
    groups: dict[str, list[dict]] = {}
    for f in files:
        groups.setdefault(f["use"], []).append(f)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<mets xmlns="http://www.loc.gov/METS/" xmlns:xlink="http://www.w3.org/1999/xlink" OBJID="{escape(acc)}"'
           f' LABEL="{escape(md.get("title", acc))}">',
           f'  <metsHdr CREATEDATE="{now()}"><agent ROLE="CREATOR" TYPE="OTHER" OTHERTYPE="SOFTWARE">'
           '<name>Lexi Digital Scan</name></agent></metsHdr>',
           '  <dmdSec ID="DMD1"><mdRef LOCTYPE="URL" MDTYPE="DC" xlink:href="dc.xml"/></dmdSec>']
    tech = [f for f in files if f.get("mix")]
    if premis_href or tech:
        out.append('  <amdSec ID="AMD1">')
        for f in tech:
            out.append(f'    <techMD ID="TECH-{f["id"]}"><mdWrap MDTYPE="NISOIMG"><xmlData>{mix_xml(f["mix"])}</xmlData></mdWrap></techMD>')
        if premis_href:
            out.append(f'    <digiprovMD ID="PREMIS1"><mdRef LOCTYPE="URL" MDTYPE="PREMIS" xlink:href="{premis_href}"/></digiprovMD>')
        out.append('  </amdSec>')
    out.append('  <fileSec>')
    for use, fs in groups.items():
        out.append(f'    <fileGrp USE="{use}">')
        for f in fs:
            adm = f' ADMID="TECH-{f["id"]}"' if f.get("mix") else ""
            out.append(f'      <file ID="{f["id"]}"{adm} MIMETYPE="{f["mime"] or "application/octet-stream"}"'
                       f' SIZE="{f["bytes"]}" CHECKSUM="{f["sha256"]}" CHECKSUMTYPE="SHA-256">'
                       f'<FLocat LOCTYPE="URL" xlink:href="{escape(f["href"])}"/></file>')
        out.append('    </fileGrp>')
    out.append('  </fileSec>')
    out.append(f'  <structMap TYPE="physical"><div TYPE="item" DMDID="DMD1" LABEL="{escape(md.get("title", acc))}">')
    pages = sorted([f for f in files if f["use"] in ("access-image", "master")], key=lambda f: f["seq"] or 0)
    seqs = sorted({f["seq"] for f in pages})
    for s in seqs:
        out.append(f'    <div TYPE="page" ORDER="{s}">')
        for f in pages:
            if f["seq"] == s:
                out.append(f'      <fptr FILEID="{f["id"]}"/>')
        out.append('    </div>')
    for f in files:
        if f["use"] in ("access-pdf", "access-model"):
            out.append(f'    <fptr FILEID="{f["id"]}"/>')
    out.append('  </div></structMap>')
    if arrangement:  # where the item sits in the fonds (ISAD(G) levels), outermost first
        out.append('  <structMap TYPE="logical" LABEL="Archival arrangement">')
        for d, u in enumerate(arrangement["path"]):
            out.append("  " * (d + 2) + f'<div TYPE="{u["level"]}" LABEL="{escape(u["title"])}" ORDERLABEL="{escape(u["reference_code"])}">')
        out.append("  " * (len(arrangement["path"]) + 2) + f'<div TYPE="item" DMDID="DMD1" ORDERLABEL="{escape(arrangement["reference_code"])}"/>')
        for d in reversed(range(len(arrangement["path"]))):
            out.append("  " * (d + 2) + "</div>")
        out.append('  </structMap>')
    out.append('</mets>')
    return "\n".join(out) + "\n"


def validate(cat: Catalog, item_ids: list[str]) -> list[dict]:
    res = []
    for iid in item_ids:
        it = cat.get_item(iid)
        problems = [f"{m} missing" for m in missing_required(it["metadata"])]
        has_model = any(d["role"] == "model" for x in it["versions"] for d in x["derivatives"])
        if not it["versions"][0]["pages"] and not has_model:
            problems.append("no pages" if it["type"] != "object" else "no 3D model or photos")
        from . import access

        acc_ = access.effective(it["metadata"])
        if acc_["level"] == "closed":
            problems.append("access is closed" + (f" until {acc_['until']}" if acc_["until"] else "") + " — never exported")
        res.append({"id": iid, "accession": it["accession"], "title": it["title"], "ok": not problems,
                    "problems": problems, "status": it.get("status"), "access": acc_["level"]})
    from . import qc

    if qc.settings(cat)["qc_required"]:
        for r in res:
            if r["status"] not in ("approved", "published"):
                r["problems"].append(f"QC status is {r['status']} — needs approval before export")
                r["ok"] = False
    return res


def export_batch(cat: Catalog, item_ids: list[str], dest_dir: str | None = None, version: str = "latest",
                 include_masters: bool = False, include_images: bool = True, include_pdf: bool = True,
                 include_text: bool = True, skip_invalid: bool = True, progress=None, pdfa: bool = False, prefer_ai: bool = False,
                 formats: list[str] | None = None, org_code: str = "LexiCore", base_url: str | None = None,
                 records_only: bool = False, iiif_tiles: str = "auto") -> dict:
    """formats: any of dc, mets, marc, bibframe (default all). records_only: catalogue records
    without page images / PDFs / models — e.g. to load a Koha or Alma catalogue first.
    iiif_tiles: auto (maps, and images ≥ IIIF_TILE_MIN_SIDE px) | all | none — level-0 deep-zoom tiles."""
    from rdflib import Graph

    from . import bibframe, marc

    formats = formats or ["dc", "mets", "marc", "bibframe"]
    bad = set(formats) - {"dc", "mets", "marc", "bibframe"}
    if bad:
        raise ValueError(f"unknown formats {sorted(bad)}")
    if records_only:
        include_images = include_pdf = include_text = include_masters = False
    marc_records, bf_all = [], Graph()
    checks = validate(cat, item_ids)
    ready = [c["id"] for c in checks if c["ok"]]
    skipped = [c for c in checks if not c["ok"]]
    if skipped and not skip_invalid:
        raise ValueError("some items fail validation: " + "; ".join(
            f"{c['accession']}: {', '.join(c['problems'])}" for c in skipped))
    if not ready:
        raise ValueError("no items pass validation")

    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    batch_id = f"LDS-EXP-{ts}"
    out_root = Path(dest_dir) if dest_dir else cat.root / "exports"
    bag = out_root / batch_id
    data = bag / "data"
    (data / "items").mkdir(parents=True)

    from . import interop

    batch_items, csv_rows, warnings = [], [], []
    for n, iid in enumerate(ready, 1):
        it = cat.get_item(iid)
        if interop.mint_ark(cat, it) and not it["metadata"].get("ark"):
            it = cat.get_item(iid)  # ARK minted on first export (Settings → ARK NAAN)
        it["authority"] = authority.resolve(cat, it)
        acc, md = it["accession"], it["metadata"]
        from . import access

        acc_info = access.effective(md)
        if version == "latest":
            # AI restorations are opt-in: "latest" = latest faithful version; restricted items → latest REDACTED one
            v, mode = access.export_version(it, prefer_ai)
        else:
            v = next(x for x in it["versions"] if x["number"] == int(version))
            mode = "full" if acc_info["level"] == "open" or access.is_redacted(it, v) else "metadata-only"
        if mode == "metadata-only":
            warnings.append(f"{acc}: access {acc_info['level']} and no redacted version — exported as a record only, no files")
        full = mode == "full"
        inc_images, inc_pdf, inc_text = include_images and full, include_pdf and full, include_text and full
        inc_masters = include_masters and acc_info["level"] == "open"  # originals are never unredacted-safe
        idir = data / "items" / acc
        idir.mkdir()
        files: list[dict] = []
        fid = 0

        def put(src: str, rel: str, use: str, seq=None, mime=None, mix=None):
            nonlocal fid
            fid += 1
            target = idir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            target.chmod(0o644)
            if use == "access-pdf":
                # the package PDF carries the CURRENT catalogue record (metadata may have been
                # edited after OCR), optionally as PDF/A-2b for long-term preservation
                from . import pdfmeta

                if pdfa:
                    tmp = target.with_suffix(".src.pdf")
                    target.rename(tmp)
                    pdfmeta.to_pdfa(tmp, target, md.get("title", acc))
                    tmp.unlink()
                pdfmeta.stamp(target, md, acc)
            files.append({"id": f"F{fid:04d}", "use": use, "href": rel, "seq": seq, "mime": mime,
                          "bytes": target.stat().st_size, "sha256": sha256_file(target), "mix": mix})

        if inc_images:
            for p in v["pages"]:
                disp = p["extra"].get("display")
                if disp and Path(p["path"]).suffix.lower() in ops.RAW_EXT:
                    # camera RAW is a master, not an access image: send its JPEG rendering
                    put(str(cat.root / disp), f"images/{p['seq']:04d}.jpg", "access-image", p["seq"], "image/jpeg", None)
                    if inc_masters:
                        put(p["path"], f"masters/{p['seq']:04d}{Path(p['path']).suffix.lower()}", "master", p["seq"],
                            p["mime"], p["extra"].get("mix"))
                    continue
                put(p["path"], f"images/{p['seq']:04d}{Path(p['path']).suffix}", "access-image", p["seq"], p["mime"],
                    p["extra"].get("mix") if v["number"] == 1 else None)
        if inc_masters and v["number"] != 1:
            for p in it["versions"][0]["pages"]:
                put(p["path"], f"masters/{p['seq']:04d}{Path(p['path']).suffix}", "master", p["seq"], p["mime"],
                    p["extra"].get("mix"))
        # 3D: web access copy (GLB) of the exported version, its previews, and the original scan files
        access_model = next((d for d in v["derivatives"] if d["role"] == "model" and d["extra"].get("access")), None)
        if access_model and full:
            put(access_model["path"], f"model/{acc}.glb", "access-model", None, "model/gltf-binary")
            for pv in sorted((d for d in v["derivatives"] if d["role"] == "preview"), key=lambda d: d["seq"] or 0):
                put(pv["path"], f"preview/{pv['extra'].get('view', pv['seq'])}.png", "preview", pv["seq"], "image/png")
        if inc_masters and it["type"] == "object":
            v1 = it["versions"][0]
            for d in v1["derivatives"]:
                if d["role"] in ("model", "model-part") and not d["extra"].get("derived"):
                    name = d["extra"].get("name") or Path(d["path"]).name
                    put(d["path"], f"model-source/{name}", "model-source", None, d["mime"])
        pdf = next((d for d in v["derivatives"] if d["role"] == "pdf"), None)
        if inc_pdf and pdf:
            put(pdf["path"], f"access/{acc}.pdf", "access-pdf", None, "application/pdf")
        text = next((d for d in v["derivatives"] if d["role"] == "text"), None)
        if inc_text and text:
            put(text["path"], "text/fulltext.txt", "fulltext", None, "text/plain")
            hdir = Path(text["path"]).parent / "hocr"
            for h in sorted(hdir.glob("*.hocr")):
                put(str(h), f"hocr/{h.name}", "hocr", int(h.stem), "text/html")
                try:  # ALTO 4 alongside hOCR (what most library viewers / newspaper platforms ingest)
                    alto = interop.hocr_to_alto(h.read_text(encoding="utf-8"), f"{h.stem}.jpg",
                                                marc.MARC_LANG.get((_as_list(md.get("language")) or ["und"])[0]))
                    ap = idir / "alto" / f"{h.stem}.xml"
                    ap.parent.mkdir(parents=True, exist_ok=True)
                    ap.write_text(alto, encoding="utf-8")
                    fid += 1
                    files.append({"id": f"F{fid:04d}", "use": "alto", "href": f"alto/{h.stem}.xml", "seq": int(h.stem),
                                  "mime": "application/xml", "bytes": ap.stat().st_size, "sha256": sha256_file(ap), "mix": None})
                except Exception as e:  # malformed hOCR must not stop the export
                    warnings.append(f"{acc}: ALTO for page {h.stem} skipped ({e})")

        from . import arrangement

        it["arrangement"] = arrangement.item_context(cat, it)
        dims = {p_["seq"]: (p_["width"], p_["height"]) for p_ in v["pages"]}
        for f_ in files:
            if f_["use"] in ("access-image", "master") and f_.get("seq") in dims:
                f_["width"], f_["height"] = dims[f_["seq"]]
        iiif_base = f"{base_url.rstrip('/')}/{acc}/" if base_url else f"https://iiif.invalid/{acc}/"
        it["iiif_tiles"] = []
        if inc_images and iiif_tiles != "none":
            for f_ in [x for x in files if x["use"] == "access-image"]:
                big = max(f_.get("width") or 0, f_.get("height") or 0) >= IIIF_TILE_MIN_SIDE
                if iiif_tiles == "all" or (iiif_tiles == "auto" and (it["type"] == "map" or big)):
                    rel = f"iiif/p{f_['seq']}"
                    res = interop.iiif_tiles(idir / f_["href"], idir / rel, iiif_base + rel)
                    fid += 1
                    info = idir / rel / "info.json"
                    files.append({"id": f"F{fid:04d}", "use": "iiif-info", "href": f"{rel}/info.json", "seq": f_["seq"],
                                  "mime": "application/json", "bytes": info.stat().st_size, "sha256": sha256_file(info),
                                  "mix": None})
                    it["iiif_tiles"].append({"seq": f_["seq"], "dir": rel, "info": f"{rel}/info.json", **res})
        if inc_images and any(f_["use"] == "access-image" for f_ in files):
            man = interop.iiif_manifest(it, files, iiif_base, md.get("rights_uri"))
            (idir / "iiif").mkdir(exist_ok=True)
            (idir / "iiif" / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
        record = {
            "schema": SCHEMA_ITEM,
            "accession": acc,
            "source_id": it["id"],
            "item_type": it["type"],
            "dublin_core": {k: md[k] for k in DC_FIELDS if k in md},
            "local": {k: v_ for k, v_ in md.items() if k not in DC_FIELDS},
            "arrangement": it["arrangement"],
            # controlled names/subjects; elibrary_id lets the importer attach the EXISTING eLibrary author
            "authorities": [{"field": f, "value": val, "authority_id": a["id"], "kind": a["kind"], "label": a["label"],
                             "source": a["source"], "uri": a.get("uri"),
                             "elibrary_id": elibrary_authors.elibrary_id(a)}
                            for f, m in (it.get("authority") or {}).items() for val, a in m.items()],
            "access": {**acc_info, "export_mode": mode, "redacted": access.is_redacted(it, v),
                       "redaction": next((x["params"]["redaction"] for x in it["versions"] if x["params"].get("redaction")
                                          and access.is_redacted(it, v)), None)},
            "digitization": {
                "exported_version": v["number"],
                "version_kind": v["kind"],
                "ai_generated": v["kind"] == "ai-restored",
                "version_params": v["params"],
                "versions": [{"number": x["number"], "kind": x["kind"], "label": x["label"],
                              "created_at": x["created_at"]} for x in it["versions"]],
                "page_count": len(v["pages"]),
                "ocr": (pdf or text or {}).get("extra") if (pdf or text) else None,
                "model": v["params"].get("model"),
                "reconstruction": v["params"].get("reconstruction"),
                "captured_at": it["created_at"],
                "software": "Lexi Digital Scan",
                "records_only": bool(records_only),
            },
            "files": files,
        }
        rec_files = {}
        if "marc" in formats:
            mrec = marc.build_record(it, v, files, org_code, base_url)
            (idir / "marc.xml").write_bytes(marc.to_xml(mrec))
            marc_records.append(mrec)
            rec_files["marc21"] = "marc.xml"
        if "bibframe" in formats:
            g = bibframe.build_graph(it, v, files, org_code, base_url)
            (idir / "bibframe.rdf").write_bytes(bibframe.serialize(g, "xml"))
            (idir / "bibframe.jsonld").write_bytes(bibframe.serialize(g, "json-ld"))
            bibframe.build_graph(it, v, files, org_code, base_url, g=bf_all)
            rec_files["bibframe"] = "bibframe.rdf"
            rec_files["bibframe_jsonld"] = "bibframe.jsonld"
        if "dc" in formats:
            (idir / "dc.xml").write_text(dc_xml(md), encoding="utf-8")
            rec_files["dublin_core"] = "dc.xml"
        # PRONOM identification of what is actually in the package (v1.25): premis.xml formatRegistry,
        # metadata.json files[].puid / format_name / format_version (additions; older importers ignore them)
        from . import validate as _val

        if _val.tools()["siegfried"] and files:
            ids = _val.identify_many([idir / f["href"] for f in files])
            for f in files:
                got = ids.get(str(idir / f["href"])) or {}
                if got.get("puid"):
                    f["puid"], f["format_name"] = got["puid"], got.get("format")
                    if got.get("version"):
                        f["format_version"] = got["version"]
        from . import premis

        premis.record(cat, premis.DISSEMINATION, it["id"], f"exported v{v['number']} in batch {batch_id} "
                      f"({', '.join(formats)}{', records only' if records_only else ''})", version_id=v["id"])
        (idir / "premis.xml").write_text(premis.premis_xml(it, premis.events(cat, it["id"]), files, org_code), encoding="utf-8")
        rec_files["premis"] = "premis.xml"
        if "mets" in formats:
            (idir / "mets.xml").write_text(mets_xml(acc, md, files, premis_href="premis.xml", arrangement=it["arrangement"]), encoding="utf-8")
            rec_files["mets"] = "mets.xml"
        if (idir / "iiif" / "manifest.json").exists():
            rec_files["iiif"] = "iiif/manifest.json"
            record["iiif_base"] = {"base": iiif_base, "placeholder": not base_url}  # importer rewrites a placeholder
        record["records"] = rec_files
        (idir / "metadata.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        batch_items.append({"accession": acc, "title": md.get("title"), "type": it["type"],
                            "path": f"items/{acc}/metadata.json", "files": len(files)})
        csv_rows.append({
            "accession": acc, "item_type": it["type"], "title": md.get("title", ""),
            "alternative": md.get("alternative", ""), "creator": "; ".join(_as_list(md.get("creator"))),
            "subject": "; ".join(_as_list(md.get("subject"))), "description": md.get("description", ""),
            "publisher": md.get("publisher", ""), "date": md.get("date", ""),
            "language": "; ".join(_as_list(md.get("language"))), "rights": md.get("rights", ""),
            "collection": md.get("collection", ""), "pages": len(v["pages"]),
            "pdf": f"items/{acc}/access/{acc}.pdf" if (inc_pdf and pdf) else "",
            "metadata_json": f"items/{acc}/metadata.json",
        })
        if progress:
            progress(n, len(ready), f"packaged {acc}")

    # batch-level catalogue files: load straight into an ILS (Koha: Tools → Stage MARC records)
    if marc_records:
        (data / "records.mrc").write_bytes(marc.to_binary(marc_records))
        (data / "records.xml").write_bytes(marc.collection_xml(marc_records))
    if len(bf_all):
        (data / "bibframe.rdf").write_bytes(bibframe.serialize(bf_all, "xml"))
        (data / "bibframe.jsonld").write_bytes(bibframe.serialize(bf_all, "json-ld"))
    with open(data / "import.csv", "w", newline="", encoding="utf-8-sig") as f:  # BOM: Excel shows Khmer
        w = csv.DictWriter(f, fieldnames=list(csv_rows[0].keys()))
        w.writeheader()
        w.writerows(csv_rows)
    (data / "batch.json").write_text(json.dumps({
        "schema": SCHEMA_BATCH, "batch_id": batch_id, "created_at": now(), "item_count": len(batch_items),
        "formats": formats, "records_only": records_only, "org_code": org_code,
        "items": batch_items, "skipped": skipped}, ensure_ascii=False, indent=2), encoding="utf-8")

    # BagIt
    (bag / "bagit.txt").write_text("BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n", encoding="utf-8")
    manifest = []
    total_bytes = 0
    for p in sorted(data.rglob("*")):
        if p.is_file():
            total_bytes += p.stat().st_size
            manifest.append(f"{sha256_file(p)}  {p.relative_to(bag).as_posix()}")
    (bag / "manifest-sha256.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")
    (bag / "bag-info.txt").write_text(
        f"Source-Organization: Lexi Core Co., Ltd.\nBagging-Date: {dt.date.today().isoformat()}\n"
        f"Bag-Software-Agent: Lexi Digital Scan\nExternal-Identifier: {batch_id}\n"
        f"Payload-Oxum: {total_bytes}.{len(manifest)}\nBag-Count: 1 of 1\n", encoding="utf-8")
    tag = [f"{sha256_file(bag / n)}  {n}" for n in ("bagit.txt", "bag-info.txt", "manifest-sha256.txt")]
    (bag / "tagmanifest-sha256.txt").write_text("\n".join(tag) + "\n", encoding="utf-8")

    zip_path = out_root / f"{batch_id}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for p in sorted(bag.rglob("*")):
            if p.is_file():
                comp = zipfile.ZIP_STORED if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".pdf") else zipfile.ZIP_DEFLATED
                z.write(p, f"{batch_id}/{p.relative_to(bag).as_posix()}", compress_type=comp)
    shutil.rmtree(bag)
    return {"batch_id": batch_id, "zip": str(zip_path), "exported": len(ready), "skipped": skipped, "warnings": warnings,
            "bytes": zip_path.stat().st_size}


# ---------------------------------------------------------------- direct push to Lexi eLibrary

def push(zip_path: str, url: str, token: str, dry_run: bool = False, progress=None,
         poll_seconds: float = 2.0, timeout_s: float = 3600) -> dict:
    """Upload a package to the eLibrary (`POST {url}/scan-import`, multipart field "package"),
    streaming from disk, then poll `GET {url}/scan-import/{batch}` until the import finishes.
    Server side: lexicore/scan-import (config scan-import.http.enabled=true)."""
    import time
    import urllib.error
    import urllib.request
    import uuid as _uuid

    p = Path(zip_path)
    if not p.is_file():
        raise FileNotFoundError(zip_path)
    base = url.rstrip("/")
    boundary = "----lexiscan" + _uuid.uuid4().hex
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"dry_run\"\r\n\r\n{1 if dry_run else 0}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"package\"; filename=\"{p.name}\"\r\n"
            "Content-Type: application/zip\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    size = p.stat().st_size
    total = len(head) + size + len(tail)

    def body():
        yield head
        sent = 0
        with open(p, "rb") as f:
            while chunk := f.read(1 << 20):
                sent += len(chunk)
                if progress:
                    progress(sent, size, f"Uploading {p.name}")
                yield chunk
        yield tail

    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
               "Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(total)}
    req = urllib.request.Request(f"{base}/scan-import", data=body(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            queued = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        if e.code in (401, 403):
            raise RuntimeError("eLibrary rejected the token — check Settings → eLibrary") from None
        raise RuntimeError(f"eLibrary upload failed ({e.code}): {detail}") from None
    batch = queued["batch"]
    deadline = time.time() + timeout_s
    while True:
        st = urllib.request.Request(f"{base}/scan-import/{batch}", headers={"Authorization": f"Bearer {token}",
                                                                            "Accept": "application/json"})
        with urllib.request.urlopen(st, timeout=60) as r:
            status = json.loads(r.read())
        if status.get("status") in ("done", "failed"):
            return status
        if progress:
            progress(0, 1, f"eLibrary is importing… ({status.get('status')})")
        if time.time() > deadline:
            raise TimeoutError(f"import still running on the server (batch {batch})")
        time.sleep(poll_seconds)



def record_preview(cat: Catalog, item_id: str, fmt: str = "marc", org_code: str = "LexiCore",
                   base_url: str | None = None) -> dict:
    """Human-readable record for the UI: MARC mnemonic (=245  10$a…) or BIBFRAME Turtle."""
    from . import bibframe, marc

    from . import arrangement

    it = cat.get_item(item_id)
    it["arrangement"] = arrangement.item_context(cat, it)
    it["authority"] = authority.resolve(cat, it)
    v = [x for x in it["versions"] if x["kind"] != "ai-restored"][-1]
    files = []
    if any(d["role"] == "pdf" for d in v["derivatives"]):
        files.append({"use": "access-pdf", "href": f"access/{it['accession']}.pdf", "mime": "application/pdf"})
    if any(d["role"] == "model" and d["extra"].get("access") for d in v["derivatives"]):
        files.append({"use": "access-model", "href": f"model/{it['accession']}.glb", "mime": "model/gltf-binary"})
    if v["pages"]:
        files.append({"use": "access-image", "href": "images/0001.jpg", "seq": 1, "mime": "image/jpeg"})
    if fmt == "marc":
        return {"format": "marc", "text": marc.to_mnemonic(marc.build_record(it, v, files, org_code, base_url))}
    if fmt == "bibframe":
        g = bibframe.build_graph(it, v, files, org_code, base_url)
        return {"format": "bibframe", "text": bibframe.serialize(g, "turtle").decode()}
    raise ValueError("fmt must be marc or bibframe")


def records_file(cat: Catalog, item_ids: list[str], dest: str, fmt: str = "mrc", org_code: str = "LexiCore",
                 base_url: str | None = None) -> dict:
    """One catalogue file for many items, without a package: .mrc / MARCXML / BIBFRAME RDF / JSON-LD."""
    from rdflib import Graph

    from . import bibframe, marc

    recs, g = [], Graph()
    from . import arrangement

    for iid in item_ids:
        it = cat.get_item(iid)
        it["arrangement"] = arrangement.item_context(cat, it)
        it["authority"] = authority.resolve(cat, it)
        v = [x for x in it["versions"] if x["kind"] != "ai-restored"][-1]
        if fmt in ("mrc", "marcxml"):
            recs.append(marc.build_record(it, v, [], org_code, base_url))
        else:
            bibframe.build_graph(it, v, [], org_code, base_url, g=g)
    data = {"mrc": lambda: marc.to_binary(recs), "marcxml": lambda: marc.collection_xml(recs),
            "bibframe": lambda: bibframe.serialize(g, "xml"), "jsonld": lambda: bibframe.serialize(g, "json-ld")}[fmt]()
    Path(dest).write_bytes(data)
    return {"path": dest, "format": fmt, "records": len(item_ids), "bytes": len(data)}

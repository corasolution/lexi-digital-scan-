"""Archival arrangement — ISAD(G) hierarchy, EAD3 finding aids, physical labels.

Levels: fonds → subfonds → series → subseries → file → (item = a catalogue item).
Reference codes are built from the archive's country + repository code and each level's code:
    KH-MPWT-F01/S02/003/LDS-2026-000014
ISAD(G) 2nd ed. elements are stored per unit in `fields` (keys below). The six mandatory
elements for international exchange are: reference code, title, creator, dates, extent, level.
Items inherit: an item's "provenance"/"custodial_history" fall back to the nearest unit's.
"""
from __future__ import annotations

import io
import json
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

from .catalog import now

LEVELS = ("fonds", "subfonds", "series", "subseries", "file")
CHILD_OK = {None: {"fonds"}, "fonds": {"subfonds", "series", "file"}, "subfonds": {"subfonds", "series", "file"},
            "series": {"subseries", "file"}, "subseries": {"subseries", "file"}, "file": set()}

# ISAD(G) 3.x elements → our keys (title, level, reference code are columns / derived)
ISAD = {
    "dates": "3.1.3 Dates (EDTF or free text, e.g. 1979/1998)",
    "extent": "3.1.5 Extent and medium",
    "creator": "3.2.1 Name of creator(s)",
    "admin_history": "3.2.2 Administrative / biographical history",
    "custodial_history": "3.2.3 Archival history (custodial history)",
    "acquisition": "3.2.4 Immediate source of acquisition or transfer",
    "scope_content": "3.3.1 Scope and content",
    "appraisal": "3.3.2 Appraisal, destruction and scheduling",
    "accruals": "3.3.3 Accruals",
    "arrangement": "3.3.4 System of arrangement",
    "access_conditions": "3.4.1 Conditions governing access",
    "reproduction_conditions": "3.4.2 Conditions governing reproduction",
    "language": "3.4.3 Language/scripts of material (ISO 639-3, comma separated)",
    "physical_characteristics": "3.4.4 Physical characteristics and technical requirements",
    "finding_aids": "3.4.5 Finding aids",
    "originals_location": "3.5.1 Existence and location of originals",
    "copies_location": "3.5.2 Existence and location of copies",
    "related_units": "3.5.3 Related units of description",
    "notes": "3.6.1 Note",
    "archivist_note": "3.7.1 Archivist's note",
    "rules": "3.7.2 Rules or conventions",
    "description_dates": "3.7.3 Date(s) of descriptions",
}
MANDATORY = ("dates", "extent", "creator")  # + reference code, title, level (always present)
EAD_LEVEL = {"fonds": "fonds", "subfonds": "subfonds", "series": "series", "subseries": "subseries", "file": "file"}


# ------------------------------------------------------------------ settings

def repo_settings(cat) -> dict:
    p = cat.root / "archive.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    return {"country_code": s.get("country_code", "KH"), "repository_code": s.get("repository_code", "LEXI"),
            "repository_name": s.get("repository_name", "Lexi Core archive")}


def set_repo_settings(cat, **kw) -> dict:
    p = cat.root / "archive.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    s.update({k: v for k, v in kw.items() if v is not None})
    p.write_text(json.dumps(s, indent=2, ensure_ascii=False))
    return repo_settings(cat)


# ------------------------------------------------------------------ units

def _row(r) -> dict:
    d = dict(r)
    d["fields"] = json.loads(d["fields"] or "{}")
    return d


def _all(c) -> dict[str, dict]:
    return {r["id"]: _row(r) for r in c.execute("SELECT * FROM units ORDER BY position, code")}


def ancestry(units: dict, uid: str | None) -> list[dict]:
    out = []
    while uid:
        u = units[uid]
        out.append(u)
        uid = u["parent_id"]
    return out[::-1]


def reference_code(cat, units: dict, uid: str | None, accession: str | None = None) -> str:
    rs = repo_settings(cat)
    parts = [u["code"] for u in ancestry(units, uid)] + ([accession] if accession else [])
    return f"{rs['country_code']}-{rs['repository_code']}" + ("-" + "/".join(parts) if parts else "")


def create(cat, level: str, code: str, title: str, parent_id: str | None = None, fields: dict | None = None) -> dict:
    from . import premis

    if level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}")
    code, title = (code or "").strip(), (title or "").strip()
    if not code or "/" in code or not title:
        raise ValueError("a code (no '/') and a title are required")
    with cat.conn() as c:
        parent = c.execute("SELECT level FROM units WHERE id=?", (parent_id,)).fetchone() if parent_id else None
        if parent_id and not parent:
            raise KeyError("parent unit not found")
        plevel = parent["level"] if parent else None
        if level not in CHILD_OK[plevel]:
            raise ValueError(f"a {level} cannot sit under {plevel or 'the top level'} "
                             f"(allowed: {', '.join(sorted(CHILD_OK[plevel])) or 'nothing'})")
        dup = c.execute("SELECT 1 FROM units WHERE parent_id IS ? AND code=?", (parent_id, code)).fetchone()
        if dup:
            raise ValueError(f"code {code} is already used at this level")
        pos = c.execute("SELECT COALESCE(MAX(position),0)+1 FROM units WHERE parent_id IS ?", (parent_id,)).fetchone()[0]
        uid = uuid.uuid4().hex
        c.execute("INSERT INTO units VALUES (?,?,?,?,?,?,?,?,?)",
                  (uid, parent_id, level, code, title, pos, json.dumps(_clean(fields), ensure_ascii=False), now(), now()))
    premis.record(cat, premis.METADATA_MODIFICATION, None, f"arrangement: created {level} {code} “{title}”")
    return get(cat, uid)


def _clean(fields: dict | None) -> dict:
    bad = set(fields or {}) - set(ISAD)
    if bad:
        raise ValueError(f"unknown ISAD(G) fields {sorted(bad)}")
    return {k: v.strip() if isinstance(v, str) else v for k, v in (fields or {}).items() if v not in (None, "")}


def update(cat, uid: str, title: str | None = None, code: str | None = None, fields: dict | None = None,
           replace: bool = False) -> dict:
    from . import premis

    cur = get(cat, uid)
    new_fields = _clean(fields) if replace else {**cur["fields"], **_clean({k: v for k, v in (fields or {}).items() if v not in (None, "")})}
    if fields and not replace:
        for k, v in fields.items():
            if v in (None, ""):
                new_fields.pop(k, None)
    with cat.conn() as c:
        if code and code != cur["code"]:
            if "/" in code or c.execute("SELECT 1 FROM units WHERE parent_id IS ? AND code=? AND id<>?",
                                        (cur["parent_id"], code, uid)).fetchone():
                raise ValueError(f"code {code} is invalid or already used at this level")
        c.execute("UPDATE units SET title=?, code=?, fields=?, updated_at=? WHERE id=?",
                  (title or cur["title"], code or cur["code"], json.dumps(new_fields, ensure_ascii=False), now(), uid))
    premis.record(cat, premis.METADATA_MODIFICATION, None, f"arrangement: updated {cur['level']} {code or cur['code']}")
    return get(cat, uid)


def move(cat, uid: str, parent_id: str | None) -> dict:
    with cat.conn() as c:
        units = _all(c)
        if parent_id and uid in [u["id"] for u in ancestry(units, parent_id)]:
            raise ValueError("cannot move a unit inside itself")
        plevel = units[parent_id]["level"] if parent_id else None
        if units[uid]["level"] not in CHILD_OK[plevel]:
            raise ValueError(f"a {units[uid]['level']} cannot sit under {plevel or 'the top level'}")
        c.execute("UPDATE units SET parent_id=?, updated_at=? WHERE id=?", (parent_id, now(), uid))
    return get(cat, uid)


def delete(cat, uid: str) -> dict:
    with cat.conn() as c:
        if c.execute("SELECT 1 FROM units WHERE parent_id=?", (uid,)).fetchone():
            raise ValueError("unit has sub-units — move or delete them first")
        if c.execute("SELECT 1 FROM unit_items WHERE unit_id=?", (uid,)).fetchone():
            raise ValueError("unit still holds items — move them first")
        c.execute("DELETE FROM units WHERE id=?", (uid,))
    return {"deleted": uid}


def get(cat, uid: str) -> dict:
    with cat.conn() as c:
        units = _all(c)
        if uid not in units:
            raise KeyError(f"unit {uid} not found")
        u = units[uid]
        items = [dict(r) for r in c.execute(
            "SELECT i.id, i.accession, i.title, i.type, i.status FROM unit_items x JOIN items i ON i.id=x.item_id "
            "WHERE x.unit_id=? ORDER BY x.position, i.accession", (uid,))]
    u["reference_code"] = reference_code(cat, units, uid)
    u["path"] = [{"id": a["id"], "level": a["level"], "code": a["code"], "title": a["title"]} for a in ancestry(units, uid)]
    u["items"] = items
    u["missing"] = [k for k in MANDATORY if not u["fields"].get(k)]
    return u


def tree(cat) -> list[dict]:
    with cat.conn() as c:
        units = _all(c)
        counts = {r["unit_id"]: r["n"] for r in c.execute("SELECT unit_id, COUNT(*) n FROM unit_items GROUP BY unit_id")}
        unassigned = c.execute("SELECT COUNT(*) FROM items WHERE id NOT IN (SELECT item_id FROM unit_items)").fetchone()[0]

    def node(u):
        kids = [node(k) for k in units.values() if k["parent_id"] == u["id"]]
        return {"id": u["id"], "level": u["level"], "code": u["code"], "title": u["title"],
                "reference_code": reference_code(cat, units, u["id"]), "items": counts.get(u["id"], 0),
                "total_items": counts.get(u["id"], 0) + sum(k["total_items"] for k in kids),
                "missing": [k for k in MANDATORY if not u["fields"].get(k)], "children": kids}
    return {"units": [node(u) for u in units.values() if u["parent_id"] is None], "unassigned_items": unassigned}


def assign(cat, item_ids: list[str], unit_id: str | None) -> dict:
    from . import premis

    with cat.conn() as c:
        if unit_id and not c.execute("SELECT 1 FROM units WHERE id=?", (unit_id,)).fetchone():
            raise KeyError("unit not found")
        units = _all(c)
        for iid in item_ids:
            if unit_id is None:
                c.execute("DELETE FROM unit_items WHERE item_id=?", (iid,))
            else:
                pos = c.execute("SELECT COALESCE(MAX(position),0)+1 FROM unit_items WHERE unit_id=?", (unit_id,)).fetchone()[0]
                c.execute("INSERT INTO unit_items VALUES (?,?,?) ON CONFLICT(item_id) DO UPDATE SET unit_id=excluded.unit_id,"
                          " position=excluded.position", (iid, unit_id, pos))
    where = reference_code(cat, units, unit_id) if unit_id else "unassigned"
    for iid in item_ids:
        premis.record(cat, premis.METADATA_MODIFICATION, iid, f"arrangement: placed in {where}")
    return {"assigned": len(item_ids), "unit_id": unit_id}


def item_context(cat, item: dict) -> dict | None:
    """Where an item sits: reference code, path, and inherited provenance — for metadata.json/METS/MARC."""
    with cat.conn() as c:
        r = c.execute("SELECT unit_id FROM unit_items WHERE item_id=?", (item["id"],)).fetchone()
        if not r:
            return None
        units = _all(c)
    path = ancestry(units, r["unit_id"])
    inherit = {}
    for k in ("creator", "custodial_history", "acquisition", "access_conditions", "reproduction_conditions"):
        for u in reversed(path):
            if u["fields"].get(k):
                inherit[k] = u["fields"][k]
                break
    return {"unit_id": r["unit_id"], "reference_code": reference_code(cat, units, r["unit_id"], item["accession"]),
            "path": [{"level": u["level"], "code": u["code"], "title": u["title"],
                      "reference_code": reference_code(cat, units, u["id"])} for u in path],
            "inherited": inherit}


# ------------------------------------------------------------------ EAD3

def _p(text: str | None) -> str:
    return "".join(f"<p>{escape(x.strip())}</p>" for x in (text or "").split("\n\n") if x.strip())


def _did(cat, units, u: dict, lang_default: str = "eng") -> str:
    f = u["fields"]
    out = [f'<did><unitid>{escape(reference_code(cat, units, u["id"]))}</unitid>',
           f'<unittitle>{escape(u["title"])}</unittitle>']
    if f.get("dates"):
        d = f["dates"]
        norm = d if all(ch.isdigit() or ch in "/-~?X." for ch in d) else None
        out.append(f'<unitdate{f" normal={chr(34)}{escape(norm)}{chr(34)}" if norm else ""}>{escape(d)}</unitdate>')
    if f.get("creator"):
        out.append(f'<origination><corpname><part>{escape(f["creator"])}</part></corpname></origination>')
    if f.get("extent"):
        out.append(f'<physdescstructured physdescstructuredtype="materialtype" coverage="whole"><quantity>1</quantity>'
                   f'<unittype>{escape(f["extent"])}</unittype></physdescstructured>')
    if f.get("language"):
        out.append("<langmaterial>" + "".join(f'<language langcode="{escape(x.strip())}"/>' for x in f["language"].split(",")
                                              if x.strip()) + "</langmaterial>")
    out.append("</did>")
    return "".join(out)


_EAD_ELEMS = [("admin_history", "bioghist"), ("custodial_history", "custodhist"), ("acquisition", "acqinfo"),
              ("scope_content", "scopecontent"), ("appraisal", "appraisal"), ("accruals", "accruals"),
              ("arrangement", "arrangement"), ("access_conditions", "accessrestrict"),
              ("reproduction_conditions", "userestrict"), ("physical_characteristics", "phystech"),
              ("finding_aids", "otherfindaid"), ("originals_location", "originalsloc"), ("copies_location", "altformavail"),
              ("related_units", "relatedmaterial"), ("notes", "odd")]


def _desc(u: dict) -> str:
    return "".join(f"<{tag}>{_p(u['fields'][k])}</{tag}>" for k, tag in _EAD_ELEMS if u["fields"].get(k))


def ead3(cat, fonds_id: str, base_url: str | None = None) -> str:
    """EAD3 1.1 finding aid for one top-level unit, items as <c level="item"> with <dao> links."""
    with cat.conn() as c:
        units = _all(c)
        rows = c.execute("SELECT x.unit_id, i.id, i.accession, i.title, i.type, i.metadata FROM unit_items x "
                         "JOIN items i ON i.id=x.item_id ORDER BY x.position, i.accession").fetchall()
    top = units[fonds_id]
    if top["parent_id"]:
        raise ValueError("EAD is exported for a top-level unit (fonds)")
    by_unit: dict[str, list] = {}
    for r in rows:
        by_unit.setdefault(r["unit_id"], []).append(r)
    rs = repo_settings(cat)

    def comp(u) -> str:
        kids = sorted((k for k in units.values() if k["parent_id"] == u["id"]), key=lambda k: (k["position"], k["code"]))
        inner = "".join(comp(k) for k in kids)
        for r in by_unit.get(u["id"], []):
            md = json.loads(r["metadata"] or "{}")
            ref = reference_code(cat, units, u["id"], r["accession"])
            date = md.get("date")
            href = f"{base_url.rstrip('/')}/{r['accession']}" if base_url else f"urn:lexi:{r['accession']}"
            from .access import effective

            acc = effective(md)
            inner += (f'<c level="item" id="{escape(r["accession"])}"><did><unitid>{escape(ref)}</unitid>'
                      f'<unittitle>{escape(r["title"] or r["accession"])}</unittitle>'
                      + (f"<unitdate>{escape(str(date))}</unitdate>" if date else "")
                      + (f'<dao daotype="derived" href="{escape(href)}" linktitle="Digitised copy"/>' if acc["level"] != "closed" else "")
                      + "</did>"
                      + (f'<accessrestrict><p>{escape(acc["level"].capitalize())}'
                         + (f" until {escape(acc['until'])}" if acc["until"] else "")
                         + (f": {escape(acc['reason'])}" if acc["reason"] else "") + "</p></accessrestrict>"
                         if acc["level"] != "open" else "")
                      + "</c>")
        return f'<c level="{EAD_LEVEL[u["level"]]}" id="u{u["id"][:12]}">{_did(cat, units, u)}{_desc(u)}{inner}</c>'

    kids = sorted((k for k in units.values() if k["parent_id"] == fonds_id), key=lambda k: (k["position"], k["code"]))
    dsc = "".join(comp(k) for k in kids)
    for r in by_unit.get(fonds_id, []):  # items directly under the fonds
        dsc += (f'<c level="item" id="{escape(r["accession"])}"><did><unitid>'
                f'{escape(reference_code(cat, units, fonds_id, r["accession"]))}</unitid>'
                f'<unittitle>{escape(r["title"] or r["accession"])}</unittitle></did></c>')
    rid = reference_code(cat, units, fonds_id)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<ead xmlns="http://ead3.archivists.org/schema/" xmlns:xlink="http://www.w3.org/1999/xlink">'
            f'<control><recordid>{escape(rid)}</recordid><filedesc><titlestmt><titleproper>{escape(top["title"])}'
            f'</titleproper></titlestmt><publicationstmt><publisher>{escape(rs["repository_name"])}</publisher></publicationstmt>'
            '</filedesc><maintenancestatus value="derived"/><maintenanceagency>'
            f'<agencycode>{escape(rs["country_code"])}-{escape(rs["repository_code"])}</agencycode>'
            f'<agencyname>{escape(rs["repository_name"])}</agencyname></maintenanceagency>'
            '<conventiondeclaration><citation>ISAD(G) 2nd ed.</citation></conventiondeclaration>'
            f'<maintenancehistory><maintenanceevent><eventtype value="derived"/><eventdatetime>{now()}</eventdatetime>'
            '<agenttype value="machine"/><agent>Lexi Digital Scan</agent></maintenanceevent></maintenancehistory></control>'
            f'<archdesc level="{EAD_LEVEL[top["level"]]}">{_did(cat, units, top)}{_desc(top)}'
            + (f"<dsc>{dsc}</dsc>" if dsc else "") + "</archdesc></ead>\n")


# ------------------------------------------------------------------ labels

def labels_pdf(cat, item_ids: list[str] | None = None, unit_ids: list[str] | None = None, dest: str | None = None,
               base_url: str | None = None, layout: str = "a4-3x8") -> dict:
    """A4 sheet(s) of QR labels (3×8, 70×37 mm, Avery L7160-style). QR = public URL or the reference code.
    One label per item (accession + reference code + title) and per unit (box / folder labels)."""
    import img2pdf
    import qrcode
    from PIL import Image, ImageDraw, ImageFont, features

    dpi = 300
    mm = dpi / 25.4
    cols, rows, lw, lh = 3, 8, 70 * mm, 37 * mm
    page_w, page_h = int(210 * mm), int(297 * mm)
    mx, my = (page_w - cols * lw) / 2, (page_h - rows * lh) / 2
    font_dir = Path(__file__).parent / "fonts"

    def font(size, bold=False):
        # bundled Noto Sans Khmer (OFL, variable): Khmer + Latin; Pillow shapes Khmer with libraqm
        f = ImageFont.truetype(str(font_dir / "NotoSansKhmer.ttf"), size, layout_engine=ImageFont.Layout.RAQM
                               if features.check("raqm") else ImageFont.Layout.BASIC)
        try:
            f.set_variation_by_axes([700 if bold else 450, 100])  # axes: weight, width
        except Exception:
            pass
        return f

    entries = []
    with cat.conn() as c:
        units = _all(c)
        for uid in unit_ids or []:
            u = units[uid]
            ref = reference_code(cat, units, uid)
            entries.append({"top": u["level"].upper(), "big": ref, "title": u["title"], "qr": ref})
        for iid in item_ids or []:
            r = c.execute("SELECT i.accession, i.title, x.unit_id FROM items i LEFT JOIN unit_items x ON x.item_id=i.id "
                          "WHERE i.id=?", (iid,)).fetchone()
            ref = reference_code(cat, units, r["unit_id"], r["accession"]) if r["unit_id"] else r["accession"]
            url = f"{base_url.rstrip('/')}/{r['accession']}" if base_url else ref
            entries.append({"top": r["accession"], "big": ref, "title": r["title"] or "", "qr": url})
    if not entries:
        raise ValueError("nothing to label")
    pages = []
    per = cols * rows
    f_top, f_big, f_title = font(30, True), font(26), font(28)
    for p0 in range(0, len(entries), per):
        img = Image.new("L", (page_w, page_h), 255)
        d = ImageDraw.Draw(img)
        for k, e in enumerate(entries[p0:p0 + per]):
            cx, cy = mx + (k % cols) * lw, my + (k // cols) * lh
            q = qrcode.QRCode(border=1, box_size=10, error_correction=qrcode.constants.ERROR_CORRECT_M)
            q.add_data(e["qr"])
            qi = q.make_image(fill_color="black", back_color="white").get_image().convert("L")
            qs = int(lh - 6 * mm)
            img.paste(qi.resize((qs, qs), Image.NEAREST), (int(cx + 3 * mm), int(cy + 3 * mm)))
            tx, maxw = cx + 3 * mm + qs + 2.5 * mm, lw - qs - 8.5 * mm
            d.text((tx, cy + 4 * mm), e["top"], font=f_top, fill=0)
            d.text((tx, cy + 10.5 * mm), _fit(d, e["big"], f_big, maxw), font=f_big, fill=0)
            y = cy + 17 * mm
            for line in _wrap(d, e["title"], f_title, maxw)[:3]:
                d.text((tx, y), line, font=f_title, fill=0)
                y += 5.2 * mm
        buf = io.BytesIO()
        img.save(buf, "PNG", dpi=(dpi, dpi))
        pages.append(buf.getvalue())
    out = Path(dest) if dest else cat.root / "exports" / f"labels-{now()[:19].replace(':', '')}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(img2pdf.convert(pages, layout_fun=img2pdf.get_fixed_dpi_layout_fun((dpi, dpi))))
    return {"path": str(out), "labels": len(entries), "pages": len(pages)}


def _fit(d, text, f, maxw):
    while text and d.textlength(text, font=f) > maxw:
        text = "…" + text[2:] if not text.startswith("…") else "…" + text[2:]
    return text


def _wrap(d, text, f, maxw):
    lines, cur = [], ""
    for w in (text or "").split():
        t = f"{cur} {w}".strip()
        if d.textlength(t, font=f) <= maxw:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines

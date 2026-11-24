"""MARC21 bibliographic records (for Koha, Alma, FOLIO, Evergreen, and Lexi eLibrary).

One record per item, built from the item's Dublin Core + local fields and its digitization
history. Serialised as MARCXML (marc.xml per item, records.xml per batch) and ISO 2709
binary in UTF-8 (records.mrc per batch, leader/09 = "a").

Mapping (RDA-style, digitized resources):
  Leader/06   a language material (book, document, pdf) · e cartographic (map)
              k 2D graphic (photo) · r 3D artefact (object);  Leader/07 m (monograph)
  001/003     accession / organisation MARC code (Settings → MARC organisation code)
  005, 008    timestamp; fixed fields (date type, date1, language) per record type
  040         cataloguing source ($a $b $e rda $c)
  041         languages (MARC codes: khm, eng, fre …)            100/110 + 700/710 creators
  245 / 246   title / alternative title                          264 _1  publication
  255         map scale                                          300     extent
  336/337/338 RDA content / media / carrier (of the ORIGINAL)    340     material (objects)
  500 / 520   notes / description                                506/540 access / rights
  533         electronic reproduction note (the digitization)    583     action: digitized
  653         uncontrolled subject terms (no authority file assumed)
  852         physical location / shelf mark                     856 40  digital files
"""
from __future__ import annotations

import datetime as dt
import io
import re

import xml.etree.ElementTree as ET

from . import vocab
from pymarc import Field, Indicators, MARCWriter, Record, Subfield, record_to_xml_node

# ISO 639-3 (catalog) → MARC language codes (ISO 639-2/B)
MARC_LANG = {"khm": "khm", "eng": "eng", "fra": "fre", "fre": "fre", "tha": "tha", "lao": "lao", "vie": "vie",
             "zho": "chi", "chi": "chi", "chi_sim": "chi", "chi_tra": "chi", "jpn": "jpn", "kor": "kor",
             "pli": "pli", "san": "san", "zxx": "zxx", "mul": "mul", "und": "und"}

RECORD_TYPE = {"book": "a", "document": "a", "pdf": "a", "map": "e", "photo": "k", "object": "r"}
CONTENT = {  # 336 content, 337 media, 338 carrier of the original
    "book": ("text", "txt", "unmediated", "n", "volume", "nc"),
    "document": ("text", "txt", "unmediated", "n", "sheet", "nb"),
    "pdf": ("text", "txt", "computer", "c", "online resource", "cr"),
    "map": ("cartographic image", "cri", "unmediated", "n", "sheet", "nb"),
    "photo": ("still image", "sti", "unmediated", "n", "card", "no"),
    "object": ("three-dimensional form", "tdf", "unmediated", "n", "object", "nr"),
}
CORPORATE = re.compile(r"(ministry|department|office|university|institute|company|co\.|ltd|library|museum|"
                       r"association|committee|council|bank|school|government|royal|national|ក្រសួង|នាយកដ្ឋាន|"
                       r"សាកលវិទ្យាល័យ|វិទ្យាស្ថាន|ក្រុមហ៊ុន|បណ្ណាល័យ|សារមន្ទីរ)", re.I)


def _l(v) -> list[str]:
    if v is None:
        return []
    return [str(x).strip() for x in (v if isinstance(v, list) else [v]) if str(x).strip()]


def _year(d: str | None) -> str | None:
    m = re.search(r"(\d{4})", d or "")
    return m.group(1) if m else None


def _sf(*pairs) -> list[Subfield]:
    return [Subfield(code, value) for code, value in pairs if value not in (None, "")]


def _f008(kind: str, md: dict, created: str) -> str:
    """40-character 008. Positions 18–34 differ by format; unknown values use blanks / '|' (no attempt)."""
    entered = dt.date.fromisoformat(created[:10]).strftime("%y%m%d")
    from .edtf import parse

    e = parse(md.get("date"))
    if e["valid"]:
        date_type, date1, date2 = e["marc_date_type"], e["date1"], e["date2"]
    else:
        y = _year(md.get("date"))
        date_type, date1, date2 = ("s", y, "    ") if y else ("n", "uuuu", "    ")
    langs = [MARC_LANG.get(x, x) for x in _l(md.get("language"))]
    lang = (langs[0] if langs else "und")[:3].ljust(3)  # primary language; 041 lists all of them
    place = "cb "  # Cambodia (MARC country code)
    if kind == "e":   # maps: 18-21 relief, 22-23 projection, 25 type of map, 28 gov pub, 29 form, 31 index, 33-34 format
        mid = "||||" + "  " + " " + "a" + "  " + " " + " " + " " + "0" + " " + "  "
    elif kind in ("k", "r"):  # visual materials: 18-20 running time, 22 audience, 28 gov, 29 form, 33 type, 34 technique
        mid = "nnn" + " " + " " + "     " + " " + " " + "   " + ("k" if kind == "k" else "r") + "n"
    else:  # books: 18-21 illus, 22 audience, 23 form, 24-27 contents, 28 gov pub, 29 conf, 30 festschrift, 31 index, 33 lit form, 34 bio
        mid = "    " + " " + " " + "    " + " " + "0" + "0" + "0" + " " + "0" + " "
    f = entered + date_type + date1.ljust(4) + date2.ljust(4)[:4] + place + mid + lang + " " + "d"
    assert len(f) == 40, (len(f), f)
    return f


def build_record(item: dict, version: dict, files: list[dict], org_code: str = "LexiCore",
                 base_url: str | None = None) -> Record:
    md, kind = item["metadata"], item["type"]
    rtype = RECORD_TYPE.get(kind, "a")
    r = Record(force_utf8=True)
    # 00-04 length, 05 n new, 06 type, 07 m monograph, 09 a UTF-8, 12-16 base address (writer fills),
    # 17 ' ' full level, 18 i ISBD punctuation, 20-23 entry map
    r.leader = "00000n" + rtype + "m a2200000 i 4500"
    r.add_field(Field(tag="001", data=item["accession"]))
    r.add_field(Field(tag="003", data=org_code))
    r.add_field(Field(tag="005", data=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S.0")))
    if rtype in ("k", "r"):
        r.add_field(Field(tag="007", data="cr" + " " * 4))  # electronic resource (the digitized copy)
    r.add_field(Field(tag="008", data=_f008(rtype, md, item["created_at"])))
    r.add_field(Field(tag="040", indicators=Indicators(" ", " "),
                      subfields=_sf(("a", org_code), ("b", "eng"), ("e", "rda"), ("c", org_code))))
    langs = [MARC_LANG.get(x, x) for x in _l(md.get("language"))]
    if len(langs) > 1 or (langs and langs[0] not in ("zxx",)):
        r.add_field(Field(tag="041", indicators=Indicators("0", " "), subfields=[Subfield("a", x) for x in langs]))

    from .authority import control_id
    from .romanize import has_khmer

    # Khmer: romanised (ALA-LC) form in the regular field, vernacular in a linked 880 ($6 occurrence)
    vern: list[tuple[str, Indicators, list]] = []

    def add(tag, ind, subs, vsubs=None):
        if vsubs:
            occ = f"{len(vern) + 1:02d}"
            r.add_field(Field(tag=tag, indicators=ind, subfields=[Subfield("6", f"880-{occ}")] + subs))
            vern.append((tag, ind, [Subfield("6", f"{tag}-{occ}")] + vsubs))
        else:
            r.add_field(Field(tag=tag, indicators=ind, subfields=subs))

    auth = item.get("authority") or {}

    def name_field(main: bool, name: str, role: str, rom: str | None):
        """1XX/7XX; a controlled name uses its authorised form + $0, its Khmer form goes in the 880."""
        a = (auth.get(role) or {}).get(name)
        corp = a["kind"] in ("corporate",) if a else bool(CORPORATE.search(name))
        fam = bool(a and a["kind"] == "family")
        tag = ("110" if corp else "100") if main else ("710" if corp else "700")
        ind = Indicators("2" if corp else ("3" if fam else "1"), " ")
        if a:
            ctl = ("0", control_id(a, org_code))
            vern = a.get("label_vernacular") or (name if has_khmer(name) else None)
            add(tag, ind, _sf(("a", a["label"]), ("d", a.get("dates")), ("e", role), ctl),
                _sf(("a", vern), ("d", a.get("dates")), ("e", role), ctl) if vern and vern != a["label"] else None)
        else:
            add(tag, ind, _sf(("a", rom or name), ("e", role)), _sf(("a", name), ("e", role)) if rom else None)

    creators = _l(md.get("creator"))
    croman = _l(md.get("creator_romanized"))
    for i, name in enumerate(creators):
        rom = croman[i] if i < len(croman) and has_khmer(name) else None
        name_field(i == 0, name, "creator", rom)
    for name in _l(md.get("contributor")):
        name_field(False, name, "contributor", None)

    title = (md.get("title") or "[Untitled]").strip()
    trom = md.get("title_romanized") if has_khmer(title) else None
    stmt = "; ".join(croman[:len(creators)]) if trom and croman else "; ".join(creators) or None
    add("245", Indicators("1" if creators else "0", "0"), _sf(("a", trom or title), ("c", stmt)),
        _sf(("a", title), ("c", "; ".join(creators) or None)) if trom else None)
    if md.get("alternative"):
        r.add_field(Field(tag="246", indicators=Indicators("3", "1"), subfields=_sf(("a", md["alternative"]))))
    if md.get("scale") and rtype == "e":
        r.add_field(Field(tag="255", indicators=Indicators(" ", " "), subfields=_sf(("a", f"Scale {md['scale']}"))))
    from .edtf import parse as _edtf

    e = _edtf(md.get("date"))
    if md.get("publisher") or md.get("date"):
        r.add_field(Field(tag="264", indicators=Indicators(" ", "1"),
                          subfields=_sf(("b", md.get("publisher")), ("c", e["display"] if e["valid"] else md.get("date")))))
    if e["valid"]:  # machine-readable date, EDTF
        lo, hi = (md["date"].split("/") + [None])[:2] if e["interval"] else (md["date"], None)
        r.add_ordered_field(Field(tag="046", indicators=Indicators(" ", " "), subfields=_sf(
            ("k", lo or None), ("l", hi or None), ("2", "edtf"))))

    pages = len(version.get("pages", []))
    extent = md.get("extent") or {
        "a": f"{pages} pages" if pages else None, "e": "1 map", "k": "1 photograph", "r": "1 object"}[rtype]
    r.add_field(Field(tag="300", indicators=Indicators(" ", " "),
                      subfields=_sf(("a", extent), ("c", md.get("dimensions")))))
    c = CONTENT.get(kind, CONTENT["book"])
    for tag, (term, code, src) in (("336", (c[0], c[1], "rdacontent")), ("337", (c[2], c[3], "rdamedia")),
                                   ("338", (c[4], c[5], "rdacarrier"))):
        r.add_field(Field(tag=tag, indicators=Indicators(" ", " "), subfields=_sf(("a", term), ("b", code), ("2", src))))
    if md.get("material") or md.get("technique"):
        r.add_field(Field(tag="340", indicators=Indicators(" ", " "),
                          subfields=_sf(("a", md.get("material")), ("d", md.get("technique")))))
    for note in (md.get("notes"), md.get("condition") and f"Condition: {md['condition']}",
                 md.get("object_number") and f"Object number: {md['object_number']}"):
        if note:
            r.add_field(Field(tag="500", indicators=Indicators(" ", " "), subfields=_sf(("a", note))))
    if md.get("description"):
        r.add_field(Field(tag="520", indicators=Indicators(" ", " "), subfields=_sf(("a", md["description"]))))
    if md.get("rights"):
        from .access import effective

        acc = effective(md)
        restricted = acc["level"] != "open" or "restricted" in md["rights"].lower()
        r.add_field(Field(tag="506", indicators=Indicators("1" if restricted else "0", " "), subfields=_sf(
            ("a", acc["reason"] or ("Access restricted" if restricted else "Open access")),
            ("f", {"restricted": "Restricted access", "closed": "No online access"}.get(acc["level"]) if restricted else "Unrestricted online access"),
            ("g", acc["until"] if restricted else None))))
        r.add_field(Field(tag="540", indicators=Indicators(" ", " "), subfields=_sf(
            ("a", md["rights"]), ("f", vocab.rights_label(md.get("rights_uri"))), ("u", md.get("rights_uri")),
            ("2", "rightsstatements.org" if "rightsstatements.org" in (md.get("rights_uri") or "") else None))))
    year = dt.date.today().year
    ai = version.get("kind") == "ai-restored"
    r.add_field(Field(tag="533", indicators=Indicators(" ", " "), subfields=_sf(
        ("a", "Electronic reproduction."), ("b", "Phnom Penh :"), ("c", org_code + ","), ("d", str(year) + "."),
        ("n", "Digitized with Lexi Digital Scan" + (" (AI-restored images)" if ai else "") + "."))))
    r.add_field(Field(tag="583", indicators=Indicators("1", " "), subfields=_sf(
        ("a", "digitized"), ("c", item["created_at"][:10]), ("k", org_code),
        ("l", f"version {version.get('number')} ({version.get('kind')})"), ("2", "local"))))
    for g in _l(md.get("genre")) or vocab.DEFAULT_GENRE.get(kind, []):
        r.add_field(Field(tag="655", indicators=Indicators(" ", "7"), subfields=_sf(("a", g), ("2", "lcgft"))))
    def subject_field(value: str, a: dict | None, default_tag: str, default_ind2: str):
        if not a:
            r.add_field(Field(tag=default_tag, indicators=Indicators(" ", default_ind2), subfields=_sf(("a", value))))
            return
        tag = {"topic": "650", "place": "651", "person": "600", "family": "600", "corporate": "610",
               "genre": "655"}[a["kind"]]
        ind1 = {"600": "3" if a["kind"] == "family" else "1", "610": "2"}.get(tag, " ")
        lc = a["source"] in ("lcsh", "lcnaf") or (tag == "655" and a["source"] == "lcgft")
        ind2 = "0" if lc and tag != "655" else "7"
        scheme = None if ind2 == "0" else ("lcgft" if a["source"] == "lcgft" else a["source"] if a["source"] != "local" else "local")
        ctl = ("0", control_id(a, org_code))
        vern = a.get("label_vernacular")
        add(tag, Indicators(ind1, ind2), _sf(("a", a["label"]), ("d", a.get("dates") if tag in ("600",) else None),
                                             ("2", scheme), ctl),
            _sf(("a", vern), ("2", scheme), ctl) if vern and vern != a["label"] else None)

    for s in _l(md.get("subject")):
        subject_field(s, (auth.get("subject") or {}).get(s), "653", "0")
    if md.get("coverage"):
        subject_field(md["coverage"], (auth.get("coverage") or {}).get(md["coverage"]), "653", "5")
    if md.get("physical_location") or md.get("call_number") or md.get("collection"):
        r.add_field(Field(tag="852", indicators=Indicators(" ", " "), subfields=_sf(
            ("a", org_code), ("b", md.get("collection")), ("c", md.get("physical_location")), ("h", md.get("call_number")))))
    for f in files:
        if f["use"] not in ("access-pdf", "access-model", "access-image") or (f["use"] == "access-image" and f.get("seq", 1) != 1):
            continue
        label = {"access-pdf": "Searchable PDF", "access-model": "3D model (glTF binary)",
                 "access-image": "Image" if rtype in ("k", "e") else "First page image"}[f["use"]]
        url = f"{base_url.rstrip('/')}/{item['accession']}/{f['href']}" if base_url else f["href"]
        r.add_field(Field(tag="856", indicators=Indicators("4", "0"), subfields=_sf(
            ("u", url), ("q", f.get("mime")), ("y", label), ("z", "AI-restored image" if ai else None))))
    arr = item.get("arrangement")
    if arr:  # archival context: host unit (773), custodial history (561), source of acquisition (541)
        host = arr["path"][-1]
        r.add_field(Field(tag="773", indicators=Indicators("0", " "), subfields=_sf(
            ("t", host["title"]), ("o", host["reference_code"]), ("g", " > ".join(f"{u['level']} {u['code']}" for u in arr["path"])))))
        inh = arr.get("inherited", {})
        if inh.get("custodial_history"):
            r.add_field(Field(tag="561", indicators=Indicators("1", " "), subfields=_sf(("a", inh["custodial_history"]))))
        if inh.get("acquisition"):
            r.add_field(Field(tag="541", indicators=Indicators("1", " "), subfields=_sf(("a", inh["acquisition"]))))
        r.add_field(Field(tag="099", indicators=Indicators(" ", "9"), subfields=_sf(("a", arr["reference_code"]))))
    if md.get("ark"):
        r.add_ordered_field(Field(tag="024", indicators=Indicators("7", " "), subfields=_sf(("a", md["ark"]), ("2", "ark"))))
    for tag, ind, subs in vern:  # 880 vernacular (Khmer) linked fields, after all others
        r.add_field(Field(tag="880", indicators=ind, subfields=subs))
    return r


def _node_text(record: Record, namespace: bool) -> str:
    # real UTF-8 text (pymarc's own serialiser writes Khmer as &#6021; character references)
    return ET.tostring(record_to_xml_node(record, namespace=namespace), encoding="unicode")


def to_xml(record: Record) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + _node_text(record, True) + "\n").encode("utf-8")


def collection_xml(records: list[Record]) -> bytes:
    body = "".join(_node_text(r, False) for r in records)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<collection xmlns="http://www.loc.gov/MARC21/slim">'
            + body + "</collection>\n").encode("utf-8")


def to_binary(records: list[Record]) -> bytes:
    buf = io.BytesIO()
    w = MARCWriter(buf)
    for r in records:
        w.write(r)
    return buf.getvalue()


def to_mnemonic(record: Record) -> str:
    """MarcEdit-style text view (=245  10$aTitle) for the UI and for reviewers."""
    return str(record)

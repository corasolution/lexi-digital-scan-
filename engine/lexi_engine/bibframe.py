"""BIBFRAME 2.0 (Library of Congress) — linked-data description of each item.

Per item a small graph with the three BIBFRAME core classes:
  bf:Work      what it is: titles, contributors (bf:Contribution → agent + role), subjects,
               languages (id.loc.gov ISO 639-2 URIs), content type (RDA), genre/form
  bf:Instance  this digitized manifestation: title, provision activity (publication date/
               publisher), extent, dimensions, media/carrier (computer / online resource),
               identifiers (local accession), usage policy, electronic reproduction note,
               adminMetadata (source, date, generation process "Lexi Digital Scan")
  bf:Item      the holding: held by the organisation, shelf mark / physical location,
               electronic locators (PDF / GLB / images in the package)

Serialised as RDF/XML (bibframe.rdf — what Alma/FOLIO/LC tools import), JSON-LD
(bibframe.jsonld) and Turtle for review. URIs: {base}/{accession}#work|#instance|#item,
base defaults to urn:lexi:… when no public base URL is configured.
"""
from __future__ import annotations

import datetime as dt
import re

from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD

BF = Namespace("http://id.loc.gov/ontologies/bibframe/")
BFLC = Namespace("http://id.loc.gov/ontologies/bflc/")
LANG = Namespace("http://id.loc.gov/vocabulary/languages/")
CONTENT = Namespace("http://id.loc.gov/vocabulary/contentTypes/")
MEDIA = Namespace("http://id.loc.gov/vocabulary/mediaTypes/")
CARRIER = Namespace("http://id.loc.gov/vocabulary/carriers/")
RELATOR = Namespace("http://id.loc.gov/vocabulary/relators/")
GENRE = Namespace("http://id.loc.gov/vocabulary/genreFormSchemes/")

from .marc import CORPORATE, MARC_LANG, _l, _year  # same name/language rules as MARC

WORK_CLASS = {"book": BF.Text, "document": BF.Text, "pdf": BF.Text, "map": BF.Cartography,
              "photo": BF.StillImage, "object": BF.Object}
CONTENT_CODE = {"book": "txt", "document": "txt", "pdf": "txt", "map": "cri", "photo": "sti", "object": "tdf"}
CONTENT_LABEL = {"txt": "text", "cri": "cartographic image", "sti": "still image", "tdf": "three-dimensional form"}


def _node(base: str, acc: str, frag: str) -> URIRef:
    return URIRef(f"{base.rstrip('/')}/{acc}#{frag}" if base else f"urn:lexi:{acc}#{frag}")


def build_graph(item: dict, version: dict, files: list[dict], org_code: str = "LexiCore",
                base_url: str | None = None, g: Graph | None = None) -> Graph:
    g = g if g is not None else Graph()
    g.bind("bf", BF)
    g.bind("bflc", BFLC)
    g.bind("rdfs", RDFS)
    md, kind, acc = item["metadata"], item["type"], item["accession"]
    base = base_url or ""
    work, inst, hold = _node(base, acc, "work"), _node(base, acc, "instance"), _node(base, acc, "item")

    # ---------------- Work
    g.add((work, RDF.type, BF.Work))
    g.add((work, RDF.type, WORK_CLASS.get(kind, BF.Text)))
    _title(g, work, md)
    code = CONTENT_CODE.get(kind, "txt")
    g.add((work, BF.content, CONTENT[code]))
    g.add((CONTENT[code], RDFS.label, Literal(CONTENT_LABEL[code])))
    for lang in _l(md.get("language")):
        u = LANG[MARC_LANG.get(lang, lang)]
        g.add((work, BF.language, u))
    auth = item.get("authority") or {}
    KIND_CLASS = {"person": BF.Person, "corporate": BF.Organization, "family": BF.Family, "topic": BF.Topic,
                  "place": BF.Place, "genre": BF.GenreForm}

    def node_for(a: dict | None, label: str, default_cls):
        """An authority-controlled value IS its URI (local authorities: urn:lexi:authority:<id>)."""
        if not a:
            n = BNode()
            g.add((n, RDF.type, default_cls))
            g.add((n, RDFS.label, Literal(label)))
            return n
        n = URIRef(a["uri"] or f"urn:lexi:authority:{a['id']}")
        g.add((n, RDF.type, KIND_CLASS[a["kind"]]))
        g.add((n, RDFS.label, Literal(a["label"])))
        if a.get("label_vernacular"):
            g.add((n, RDFS.label, Literal(a["label_vernacular"], lang="km")))
        if a["source"] != "local":
            g.add((n, BF.source, URIRef(f"http://id.loc.gov/vocabulary/subjectSchemes/{a['source']}")
                   if a["source"] in ("lcsh", "lcnaf", "lcgft") else Literal(a["source"])))
        return n

    for role, field, names in (("cre", "creator", _l(md.get("creator"))), ("ctb", "contributor", _l(md.get("contributor")))):
        for i, name in enumerate(names):
            c = BNode()
            g.add((work, BF.contribution, c))
            g.add((c, RDF.type, BF.Contribution))
            if role == "cre" and i == 0:
                g.add((c, RDF.type, BFLC.PrimaryContribution))
            a = (auth.get(field) or {}).get(name)
            agent = node_for(a, name, BF.Organization if CORPORATE.search(name) else BF.Person)
            g.add((agent, RDF.type, BF.Agent))
            g.add((c, BF.agent, agent))
            g.add((c, BF.role, RELATOR[role]))
    for s in _l(md.get("subject")):
        g.add((work, BF.subject, node_for((auth.get("subject") or {}).get(s), s, BF.Topic)))
    if md.get("coverage"):
        g.add((work, BF.subject, node_for((auth.get("coverage") or {}).get(md["coverage"]), md["coverage"], BF.Place)))
    if md.get("description"):
        s = BNode()
        g.add((work, BF.summary, s))
        g.add((s, RDF.type, BF.Summary))
        g.add((s, RDFS.label, Literal(md["description"])))
    if kind == "map" and md.get("scale"):
        sc = BNode()
        g.add((work, BF.scale, sc))
        g.add((sc, RDF.type, BF.Scale))
        g.add((sc, RDFS.label, Literal(f"Scale {md['scale']}")))
    g.add((work, BF.hasInstance, inst))
    from . import vocab

    for gt in (md.get("genre") or vocab.DEFAULT_GENRE.get(kind, [])):
        gf = BNode()
        g.add((work, BF.genreForm, gf))
        g.add((gf, RDF.type, BF.GenreForm))
        g.add((gf, RDFS.label, Literal(gt)))
        g.add((gf, BF.source, GENRE.lcgft))

    # ---------------- Instance (the digitized manifestation)
    g.add((inst, RDF.type, BF.Instance))
    g.add((inst, RDF.type, BF.Electronic))
    g.add((inst, BF.instanceOf, work))
    _title(g, inst, md)
    if md.get("date") or md.get("publisher"):
        pa = BNode()
        g.add((inst, BF.provisionActivity, pa))
        g.add((pa, RDF.type, BF.ProvisionActivity))
        g.add((pa, RDF.type, BF.Publication))
        if md.get("date"):
            y = _year(md["date"])
            g.add((pa, BF.date, Literal(md["date"], datatype=XSD.gYear if y == md["date"] else None)))
        if md.get("publisher"):
            ag = BNode()
            g.add((pa, BF.agent, ag))
            g.add((ag, RDF.type, BF.Agent))
            g.add((ag, RDFS.label, Literal(md["publisher"])))
        g.add((pa, BF.place, _place(g, "Cambodia")))
    pages = len(version.get("pages", []))
    ext = md.get("extent") or ({"map": "1 map", "photo": "1 photograph", "object": "1 object"}.get(kind)
                               or (f"{pages} pages" if pages else None))
    if ext:
        e = BNode()
        g.add((inst, BF.extent, e))
        g.add((e, RDF.type, BF.Extent))
        g.add((e, RDFS.label, Literal(ext)))
    if md.get("dimensions"):
        g.add((inst, BF.dimensions, Literal(md["dimensions"])))
    g.add((inst, BF.media, MEDIA.c))
    g.add((inst, BF.carrier, CARRIER.cr))
    ident = BNode()
    g.add((inst, BF.identifiedBy, ident))
    g.add((ident, RDF.type, BF.Local))
    g.add((ident, RDF.value, Literal(acc)))
    g.add((ident, BF.assigner, _org(g, org_code)))
    if md.get("rights"):
        pol = BNode()
        g.add((inst, BF.usageAndAccessPolicy, pol))
        g.add((pol, RDF.type, BF.UsePolicy))
        g.add((pol, RDFS.label, Literal(md["rights"])))
        if md.get("rights_uri"):
            g.add((pol, RDF.value, URIRef(md["rights_uri"])))
    ai = version.get("kind") == "ai-restored"
    note = BNode()
    g.add((inst, BF.note, note))
    g.add((note, RDF.type, BF.Note))
    g.add((note, RDFS.label, Literal(f"Electronic reproduction, {org_code}, {dt.date.today().year}. Digitized with "
                                     f"Lexi Digital Scan (version {version.get('number')}, {version.get('kind')})"
                                     + ("; images are AI-restored" if ai else "") + ".")))
    admin = BNode()
    g.add((inst, BF.adminMetadata, admin))
    g.add((admin, RDF.type, BF.AdminMetadata))
    g.add((admin, BF.assigner, _org(g, org_code)))
    g.add((admin, BF.creationDate, Literal(item["created_at"][:10], datatype=XSD.date)))
    gp = BNode()
    g.add((admin, BF.generationProcess, gp))
    g.add((gp, RDF.type, BF.GenerationProcess))
    g.add((gp, RDFS.label, Literal("Lexi Digital Scan")))
    g.add((inst, BF.hasItem, hold))

    # ---------------- Item (the holding + digital files)
    g.add((hold, RDF.type, BF.Item))
    g.add((hold, BF.itemOf, inst))
    g.add((hold, BF.heldBy, _org(g, org_code)))
    if md.get("physical_location") or md.get("call_number"):
        sm = BNode()
        g.add((hold, BF.shelfMark, sm))
        g.add((sm, RDF.type, BF.ShelfMark))
        g.add((sm, RDFS.label, Literal(md.get("call_number") or md["physical_location"])))
        if md.get("physical_location") and md.get("call_number"):
            g.add((hold, BF.physicalLocation, Literal(md["physical_location"])))
    elif md.get("collection"):
        g.add((hold, BF.physicalLocation, Literal(md["collection"])))
    for f in files:
        if f["use"] in ("access-pdf", "access-model") or (f["use"] == "access-image" and (f.get("seq") or 1) == 1):
            url = f"{base_url.rstrip('/')}/{acc}/{f['href']}" if base_url else f["href"]
            g.add((hold, BF.electronicLocator, URIRef(url) if re.match(r"^[a-z]+:", url) else Literal(url)))
    return g


def _title(g: Graph, subj, md: dict) -> None:
    t = BNode()
    g.add((subj, BF.title, t))
    g.add((t, RDF.type, BF.Title))
    from .romanize import has_khmer

    title = md.get("title") or "[Untitled]"
    g.add((t, BF.mainTitle, Literal(title, lang="km") if has_khmer(title) else Literal(title)))
    if md.get("title_romanized") and has_khmer(title):  # same Title, romanised form (BCP 47 + ALA-LC 1997)
        g.add((t, BF.mainTitle, Literal(md["title_romanized"], lang="km-Latn-alalc97")))
    if md.get("alternative"):
        v = BNode()
        g.add((subj, BF.title, v))
        g.add((v, RDF.type, BF.VariantTitle))
        g.add((v, BF.mainTitle, Literal(md["alternative"])))


def _org(g: Graph, code: str) -> BNode:
    o = BNode()
    g.add((o, RDF.type, BF.Organization))
    g.add((o, RDFS.label, Literal(code)))
    g.add((o, BF.code, Literal(code)))
    return o


def _place(g: Graph, label: str) -> BNode:
    p = BNode()
    g.add((p, RDF.type, BF.Place))
    g.add((p, RDFS.label, Literal(label)))
    return p


def serialize(g: Graph, fmt: str) -> bytes:
    """fmt: 'xml' (RDF/XML), 'json-ld', 'turtle'."""
    data = g.serialize(format={"xml": "pretty-xml", "json-ld": "json-ld", "turtle": "turtle"}[fmt], encoding="utf-8")
    return data if isinstance(data, bytes) else data.encode()

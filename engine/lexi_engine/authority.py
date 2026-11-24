"""Authority control: names, subjects, places and genres the archive agrees on.

An authority record has an authorised form (``label``, Latin script / ALA-LC for Khmer), an
optional Khmer form (``label_vernacular``), variants (other spellings people type), a kind
(person, corporate, family, topic, place, genre) and a URI — LC NAF / LCSH (id.loc.gov), another
scheme, or none (local: exported as ``(ORG)id``).

Metadata keeps the plain strings cataloguers type. At export, every creator, contributor,
subject and coverage value that matches an authority (any of its forms, case- and
punctuation-insensitive) is written in its authorised form with a link:

* MARC: 100/110/700/710 ``$0``; subjects 650 (topic), 651 (place), 600/610 (name as subject)
  with 2nd indicator 0 for LCSH/LCNAF or 7 + ``$2 local``; the Khmer form in a linked 880.
  Values with no authority stay uncontrolled (653), as before.
* BIBFRAME: the agent / topic / place node IS the authority URI (bf:Agent, bf:Topic, bf:Place)
  with rdfs:label and the Khmer label (@km).

``lookup`` asks id.loc.gov (suggest2) when the station is online; ``harvest`` lists the values
already typed in the catalogue that have no authority yet, most used first, so a cataloguer can
promote them.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import premis
from .catalog import now

KINDS = ("person", "corporate", "family", "topic", "place", "genre")
SOURCES = ("local", "lcnaf", "lcsh", "lcgft", "viaf", "wikidata", "elibrary", "other")
LOC_BASE = os.environ.get("LEXI_LOC_BASE", "https://id.loc.gov")
_FIELDS = {"creator": ("person", "corporate", "family"), "contributor": ("person", "corporate", "family"),
           "subject": KINDS, "coverage": ("place",)}


def norm(s: str) -> str:
    """Match key: NFC, case-folded, punctuation and spacing ignored (Khmer marks kept)."""
    s = unicodedata.normalize("NFC", s or "").casefold()
    s = re.sub(r"[\s.,;:()\[\]'\"/\-\u2010\u2013\u2014]+", " ", s)
    return s.strip()


def _row(r) -> dict:
    d = dict(r)
    d["variants"] = json.loads(d.get("variants") or "[]")
    return d


def list_(cat, q: str | None = None, kind: str | None = None, limit: int = 200) -> list[dict]:
    sql, args = "SELECT * FROM authorities", []
    where = []
    if kind:
        where.append("kind=?")
        args.append(kind)
    if q:
        where.append("(label LIKE ? OR label_vernacular LIKE ? OR label_romanized LIKE ? OR variants LIKE ?)")
        args += [f"%{q}%"] * 4
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY label COLLATE NOCASE LIMIT ?"
    args.append(limit)
    with cat.conn() as c:
        return [_row(r) for r in c.execute(sql, args)]


def get(cat, aid: str) -> dict:
    with cat.conn() as c:
        r = c.execute("SELECT * FROM authorities WHERE id=?", (aid,)).fetchone()
    if not r:
        raise KeyError(f"no authority {aid}")
    return _row(r)


def _clash(cat, forms: list[str], kind: str, skip: str | None = None) -> dict | None:
    keys = {norm(f) for f in forms if f}
    for a in list_(cat, kind=None, limit=100000):
        if a["id"] == skip or a["kind"] != kind:
            continue
        if keys & {norm(f) for f in [a["label"], a["label_vernacular"], a["label_romanized"], *a["variants"]] if f}:
            return a
    return None


def create(cat, kind: str, label: str, label_vernacular: str | None = None, label_romanized: str | None = None,
           variants: list[str] | None = None, uri: str | None = None, source: str = "local", dates: str | None = None,
           note: str | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    label = (label or "").strip()
    if not label:
        raise ValueError("an authority needs its authorised form (label)")
    if source not in SOURCES:
        source = "other"
    variants = [v.strip() for v in (variants or []) if v and v.strip()]
    other = _clash(cat, [label, label_vernacular, label_romanized, *variants], kind)
    if other:
        raise ValueError(f"already an authority for this {kind}: {other['label']} ({other['id']})")
    aid = "a" + uuid.uuid4().hex[:10]
    t = now()
    with cat.conn() as c:
        c.execute("INSERT INTO authorities (id, kind, label, label_vernacular, label_romanized, variants, uri, source, "
                  "dates, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, kind, label, label_vernacular or None, label_romanized or None,
                   json.dumps(variants, ensure_ascii=False), uri or None, source, dates or None, note or None, t, t))
    premis.record(cat, premis.METADATA_MODIFICATION, None, f"authority created: {label} ({kind}, {source}"
                  f"{', ' + uri if uri else ''})")
    return get(cat, aid)


def update(cat, aid: str, **kw) -> dict:
    cur = get(cat, aid)
    allowed = ("label", "label_vernacular", "label_romanized", "variants", "uri", "source", "dates", "note", "kind")
    ch = {k: v for k, v in kw.items() if k in allowed and v is not None}
    if not ch:
        return cur
    new = {**cur, **ch}
    other = _clash(cat, [new["label"], new["label_vernacular"], new["label_romanized"], *new["variants"]],
                   new["kind"], skip=aid)
    if other:
        raise ValueError(f"these forms belong to another authority: {other['label']} ({other['id']})")
    if "variants" in ch:
        ch["variants"] = json.dumps([v.strip() for v in ch["variants"] if v and v.strip()], ensure_ascii=False)
    sets = ", ".join(f"{k}=?" for k in ch)
    with cat.conn() as c:
        c.execute(f"UPDATE authorities SET {sets}, updated_at=? WHERE id=?", (*ch.values(), now(), aid))
    premis.record(cat, premis.METADATA_MODIFICATION, None, f"authority updated: {new['label']} ({', '.join(ch)})")
    return get(cat, aid)


def delete(cat, aid: str) -> dict:
    a = get(cat, aid)
    with cat.conn() as c:
        c.execute("DELETE FROM authorities WHERE id=?", (aid,))
    premis.record(cat, premis.METADATA_MODIFICATION, None, f"authority deleted: {a['label']} ({a['kind']}) — "
                  "the typed values stay in the records, uncontrolled")
    return {"deleted": aid}


# ------------------------------------------------------------------ matching

def _index(cat) -> dict[str, list[dict]]:
    idx: dict[str, list[dict]] = {}
    for a in list_(cat, limit=1000000):
        for f in {a["label"], a["label_vernacular"], a["label_romanized"], *a["variants"]}:
            if f:
                idx.setdefault(norm(f), []).append(a)
    return idx


def resolve(cat, item: dict, idx: dict | None = None) -> dict:
    """{field: {typed value: authority}} for the item's creator/contributor/subject/coverage."""
    idx = idx if idx is not None else _index(cat)
    md, out = item.get("metadata") or {}, {}
    for field, kinds in _FIELDS.items():
        vals = md.get(field)
        vals = vals if isinstance(vals, list) else ([vals] if vals else [])
        for v in vals:
            hit = next((a for a in idx.get(norm(v), []) if a["kind"] in kinds), None)
            if hit:
                out.setdefault(field, {})[v] = hit
    return out


def control_id(a: dict, org_code: str) -> str:
    """MARC $0: the URI, or (ORG)id for a local authority."""
    return a["uri"] or f"({org_code}){a['id']}"


def harvest(cat, limit: int = 300) -> list[dict]:
    """Values typed in records with no authority yet: {field, value, count}, most used first."""
    idx = _index(cat)
    counts: dict[tuple[str, str], int] = {}
    with cat.conn() as c:
        for r in c.execute("SELECT metadata FROM items"):
            md = json.loads(r["metadata"] or "{}")
            for field, kinds in _FIELDS.items():
                vals = md.get(field)
                vals = vals if isinstance(vals, list) else ([vals] if vals else [])
                for v in vals:
                    if v and not any(a["kind"] in kinds for a in idx.get(norm(v), [])):
                        counts[(field, v)] = counts.get((field, v), 0) + 1
    rows = [{"field": f, "value": v, "count": n} for (f, v), n in counts.items()]
    return sorted(rows, key=lambda r: (-r["count"], r["value"]))[:limit]


# ------------------------------------------------------------------ id.loc.gov

_LOC_KIND = {"PersonalName": "person", "CorporateName": "corporate", "FamilyName": "family", "Topic": "topic",
             "Geographic": "place", "GenreForm": "genre", "ConferenceName": "corporate", "Title": "topic"}


def lookup(q: str, vocab: str = "names", count: int = 10, timeout: float = 10) -> list[dict]:
    """id.loc.gov suggest2 — vocab: names (LC NAF), subjects (LCSH), genreForms (LCGFT)."""
    if vocab not in ("names", "subjects", "genreForms"):
        raise ValueError("vocab: names, subjects or genreForms")
    url = f"{LOC_BASE}/authorities/{vocab}/suggest2?" + urllib.parse.urlencode({"q": q, "count": count})
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "LexiDigitalScan"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        raise ConnectionError(f"id.loc.gov lookup failed (is this station online?): {e}") from None
    out = []
    for h in data.get("hits", []):
        more = h.get("more") or {}
        types = [t.rsplit("/", 1)[-1].replace("madsrdf:", "") for t in more.get("rdftypes", [])]
        kind = next((_LOC_KIND[t] for t in types if t in _LOC_KIND),
                    "topic" if vocab == "subjects" else "genre" if vocab == "genreForms" else "person")
        out.append({"label": h.get("aLabel") or h.get("suggestLabel"), "uri": h.get("uri"), "kind": kind,
                    "source": {"names": "lcnaf", "subjects": "lcsh", "genreForms": "lcgft"}[vocab],
                    "variants": (more.get("variantLabels") or [])[:10],
                    "vernacular": (more.get("vernacularLabels") or more.get("nonlatinLabels") or [None])[0]})
    return out


# ------------------------------------------------------------------ LoC sync (v1.8)

MADS = "http://www.loc.gov/mads/rdf/v1#"
_LC_SOURCES = ("lcnaf", "lcsh", "lcgft")


def _loc_url(uri: str) -> str | None:
    """id.loc.gov URI → the JSON-LD document, via LOC_BASE (so a test / mirror can stand in)."""
    m = re.match(r"^https?://id\.loc\.gov(/authorities/(?:names|subjects|genreForms)/[A-Za-z0-9]+)$", uri or "")
    return f"{LOC_BASE}{m.group(1)}.json" if m else None


def _fetch_graph(uri: str, timeout: float) -> list[dict] | None:
    """None = the record is gone (404/410). Raises ConnectionError when offline."""
    url = _loc_url(uri)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "LexiDigitalScan"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return None
        raise ConnectionError(f"id.loc.gov answered {e.code}") from None
    except Exception as e:
        raise ConnectionError(f"id.loc.gov unreachable (is this station online?): {e}") from None
    return data if isinstance(data, list) else data.get("@graph", [data])


def _vals(node: dict, prop: str) -> list:
    return [v.get("@value", v.get("@id")) if isinstance(v, dict) else v for v in node.get(MADS + prop, [])]


def _node(graph: list[dict], uri: str) -> dict | None:
    alt = uri.replace("https://", "http://")
    return next((n for n in graph if n.get("@id") in (uri, alt)), None)


def _label_of(graph: list[dict], uri: str, timeout: float) -> str | None:
    n = _node(graph, uri)
    if n is None or not _vals(n, "authoritativeLabel"):
        g = _fetch_graph(uri, timeout) if _loc_url(uri) else None
        n = _node(g or [], uri)
    return (_vals(n, "authoritativeLabel") or [None])[0] if n else None


def sync_settings(cat, days: int | None = None) -> dict:
    p = cat.root / "archive.json"
    s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    if days is not None:
        if not 0 <= int(days) <= 3650:
            raise ValueError("days: 0 (off) to 3650")
        s["authority_sync_days"] = int(days)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=2), encoding="utf-8")
        tmp.replace(p)
    return {"days": int(s.get("authority_sync_days", 30))}


def sync_due(cat) -> bool:
    import datetime as dt

    days = sync_settings(cat)["days"]
    if days <= 0:
        return False
    if not any(a["source"] in _LC_SOURCES and a.get("uri") for a in list_(cat, limit=100000)):
        return False
    last = last_sync(cat)
    if not last:
        return True
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).replace(microsecond=0).isoformat()
    return last["at"] < cutoff


def sync_check(cat, ids: list[str] | None = None, timeout: float = 15, progress=None, scheduled: bool = False) -> dict:
    """Compare every LC-linked authority with id.loc.gov today. Reports, never changes anything:
    changed  — LC revised the authorised heading
    deprecated — LC cancelled it; `replacement` is the heading to use instead (when LC gives one)
    gone     — the URI no longer resolves
    ok / error (per record, e.g. a URI that isn't an id.loc.gov authority)."""
    rows = [a for a in list_(cat, limit=100000) if a["source"] in _LC_SOURCES and a.get("uri")]
    if ids:
        rows = [a for a in rows if a["id"] in set(ids)]
    out = []
    for i, a in enumerate(rows):
        if progress:
            progress(i, len(rows), a["label"])
        r = {"id": a["id"], "label": a["label"], "uri": a["uri"], "kind": a["kind"]}
        if not _loc_url(a["uri"]):
            out.append({**r, "status": "error", "message": "not an id.loc.gov authority URI"})
            continue
        try:
            g = _fetch_graph(a["uri"], timeout)
        except ConnectionError as e:
            if not out:  # first call failed: we're offline — say so once, don't list every record
                raise
            out.append({**r, "status": "error", "message": str(e)})
            continue
        if g is None:
            out.append({**r, "status": "gone"})
            continue
        n = _node(g, a["uri"]) or {}
        types = [t.rsplit("#", 1)[-1] for t in n.get("@type", [])]
        if "DeprecatedAuthority" in types:
            rep = (_vals(n, "useInstead") or [None])[0]
            out.append({**r, "status": "deprecated", "note": (_vals(n, "deletionNote") or [None])[0],
                        "replacement": {"uri": rep, "label": _label_of(g, rep, timeout)} if rep else None})
            continue
        lc = (_vals(n, "authoritativeLabel") or [None])[0]
        if lc and lc != a["label"]:
            out.append({**r, "status": "changed", "lc_label": lc})
        else:
            out.append({**r, "status": "ok"})
    if progress:
        progress(len(rows), len(rows), "")
    counts: dict[str, int] = {}
    for o in out:
        counts[o["status"]] = counts.get(o["status"], 0) + 1
    res = {"checked": len(out), "counts": counts, "results": out, "at": now(), "scheduled": scheduled}
    _save_sync(cat, res)  # last report, so the screen can show it without going online again
    premis.record(cat, premis.VALIDATION, None, f"authority sync with id.loc.gov{' (scheduled)' if scheduled else ''}: {counts}")
    return res


def _save_sync(cat, rep: dict) -> None:
    p = cat.root / "authority-sync.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def last_sync(cat) -> dict | None:
    p = cat.root / "authority-sync.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def sync_apply(cat, changes: list[dict]) -> dict:
    """changes: [{id, label?, uri?}] — the cataloguer's accepted fixes. The old heading is kept as
    a variant, so every item that typed it still matches and exports with the new heading."""
    done = []
    for ch in changes:
        a = get(cat, ch["id"])
        kw = {}
        if ch.get("label") and ch["label"] != a["label"]:
            kw["label"] = ch["label"]
        if ch.get("uri") and ch["uri"] != a["uri"]:
            kw["uri"] = ch["uri"]
        if not kw:
            continue
        if "label" in kw and norm(a["label"]) not in {norm(v) for v in a["variants"]} and norm(a["label"]) != norm(kw["label"]):
            kw["variants"] = [*a["variants"], a["label"]]
        done.append(update(cat, a["id"], **kw))
    rep = last_sync(cat)
    if rep:  # drop applied rows from the stored report
        ids = {d["id"] for d in done}
        rep["results"] = [r for r in rep["results"] if r["id"] not in ids or r["status"] == "ok"]
        _save_sync(cat, rep)
    return {"updated": len(done), "authorities": done}

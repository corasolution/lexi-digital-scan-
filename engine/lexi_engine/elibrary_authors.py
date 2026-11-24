"""Optional link to the authors kept in Lexi eLibrary admin (pull-only; eLibrary admin is the master list).

The station works fully without it. When Settings has an eLibrary URL + token, `sync` pulls

    GET {url}/scan-import/authors?since=<ISO time>&page=<n>      Authorization: Bearer <token>
    → {"data": [{"id": 42, "name": "Sok Chan", "name_km": "សុខ ចាន់", "name_latin": "Sok Chan",
                 "variants": [...], "kind": "person"|"corporate", "dates": "1950-", "url": "https://…/authors/42",
                 "updated_at": "2026-11-20T08:00:00Z", "deleted": false}, …],
       "next_page": 2 | null}

(the endpoint is served by the importer package, elibrary-import: `AuthorSource`, docs/ElibraryMapper.example.php)
into the authority file as source "elibrary". Each one keeps its eLibrary id in `uri`
(the author's eLibrary page, else `elibrary:author:<id>`), which the export passes on (metadata.json
`authorities[].elibrary_id`) so the importer attaches the item to the EXISTING author instead of creating one.

Rules:
- A local authority with the same name is LINKED (becomes source elibrary, keeps its variants), never duplicated.
- An author deleted in eLibrary is kept here (items still point at it) and marked in `note`; nothing is deleted.
- Local edits to an eLibrary author are overwritten at the next sync: change authors in eLibrary admin.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from . import authority, premis
from .catalog import now

SOURCE = "elibrary"
REMOVED = "removed in eLibrary admin"


def _state_path(cat):
    return cat.root / "archive.json"


def _state(cat) -> dict:
    try:
        return json.loads(_state_path(cat).read_text(encoding="utf-8")).get("elibrary_authors") or {}
    except (OSError, ValueError):
        return {}


def _save_state(cat, st: dict) -> None:
    p = _state_path(cat)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    doc["elibrary_authors"] = st
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def status(cat) -> dict:
    st = _state(cat)
    n = sum(1 for a in authority.list_(cat, limit=1000000) if a["source"] == SOURCE)
    return {"last_sync": st.get("last_sync"), "url": st.get("url"), "authors": n, "last_report": st.get("last_report")}


def elibrary_id(a: dict) -> str | None:
    uri = a.get("uri") or ""
    if a.get("source") != SOURCE or not uri:
        return None
    if uri.startswith("elibrary:author:"):
        return uri.rsplit(":", 1)[1]
    return uri.rstrip("/").rsplit("/", 1)[-1]


def _fetch(url: str, token: str, since: str | None, timeout: float):
    page = 1
    while page:
        q = {"page": page, **({"since": since} if since else {})}
        req = urllib.request.Request(f"{url.rstrip('/')}/scan-import/authors?{urllib.parse.urlencode(q)}",
                                     headers={"authorization": f"Bearer {token}", "accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                doc = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError("the eLibrary refused the token — check Settings → eLibrary")
            if e.code == 404:
                raise ValueError("this eLibrary has no author list yet — update the Lexi importer on the eLibrary server")
            raise RuntimeError(f"the eLibrary answered {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RuntimeError(f"cannot reach the eLibrary ({getattr(e, 'reason', e)})")
        yield from doc.get("data") or []
        page = doc.get("next_page")


def sync(cat, url: str, token: str, full: bool = False, timeout: float = 20, progress=None) -> dict:
    if not url or not token:
        raise ValueError("set the eLibrary address and token first (Settings → eLibrary)")
    st = _state(cat)
    since = None if full or st.get("url") != url.rstrip("/") else st.get("last_sync")
    started = now()
    mine = {elibrary_id(a): a for a in authority.list_(cat, limit=1000000) if a["source"] == SOURCE}
    rep = {"added": 0, "updated": 0, "linked": 0, "removed_upstream": 0, "unchanged": 0, "skipped": [], "full": since is None}
    for n, e in enumerate(_fetch(url, token, since, timeout), 1):
        if progress and n % 50 == 0:
            progress(n, 0, f"{n} authors")
        eid = str(e.get("id") or "").strip()
        name = (e.get("name") or "").strip()
        if not eid or not name:
            continue
        kind = e.get("kind") if e.get("kind") in ("person", "corporate", "family") else "person"
        uri = e.get("url") or f"elibrary:author:{eid}"
        fields = {"kind": kind, "label": name, "label_vernacular": e.get("name_km") or None,
                  "label_romanized": e.get("name_latin") or None,
                  "variants": [v for v in (e.get("variants") or []) if v and v != name], "uri": uri, "source": SOURCE,
                  "dates": e.get("dates") or None}
        cur = mine.get(eid)
        try:
            if e.get("deleted"):
                if cur and REMOVED not in (cur.get("note") or ""):
                    authority.update(cat, cur["id"], note=f"{REMOVED} ({started[:10]}) — kept here because items may use it")
                    rep["removed_upstream"] += 1
                continue
            if cur:
                want = {k: v for k, v in fields.items() if v is not None}
                if REMOVED in (cur.get("note") or ""):
                    want["note"] = ""                      # back in eLibrary
                changed = {k: v for k, v in want.items() if (cur.get(k) or "") != v}
                if changed:
                    authority.update(cat, cur["id"], **changed)
                    rep["updated"] += 1
                else:
                    rep["unchanged"] += 1
                continue
            local = authority._clash(cat, [name, fields["label_vernacular"], fields["label_romanized"], *fields["variants"]], kind)
            if local and local["source"] in ("local", "other"):
                merged = sorted({*local["variants"], *fields["variants"], local["label"]} - {name})
                authority.update(cat, local["id"], **{**{k: v for k, v in fields.items() if v is not None}, "variants": merged})
                rep["linked"] += 1
                mine[eid] = authority.get(cat, local["id"])
                continue
            if local:
                rep["skipped"].append({"id": eid, "name": name, "why": f"same name as {local['source']} authority {local['label']}"})
                continue
            mine[eid] = authority.create(cat, **{k: v for k, v in fields.items() if k != "variants"}, variants=fields["variants"])
            rep["added"] += 1
        except ValueError as ex:
            rep["skipped"].append({"id": eid, "name": name, "why": str(ex)})
    rep["skipped"] = rep["skipped"][:50]
    _save_state(cat, {"url": url.rstrip("/"), "last_sync": started, "last_report": {k: v for k, v in rep.items() if k != "skipped"}})
    premis.record(cat, premis.METADATA_MODIFICATION, None,
                  f"eLibrary authors synced: {rep['added']} added, {rep['updated']} updated, {rep['linked']} linked, "
                  f"{rep['removed_upstream']} removed upstream")
    return rep

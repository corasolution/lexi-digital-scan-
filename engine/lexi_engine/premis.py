"""PREMIS 3 preservation metadata: who did what to which object, when, with what result.

Every state-changing action in the engine records an event (eventType from the Library of
Congress PREMIS vocabulary, id.loc.gov/vocabulary/preservation/eventType) linked to the
intellectual entity (item), the version and/or file, the human agent (logged-in operator)
and the software agent (Lexi Digital Scan + version). Events are append-only: never edited,
never deleted — not even when an item is deleted.

Export: premis.xml per item (objects with fixity/format/size, events, agents), referenced
from mets.xml (amdSec/digiprovMD).
"""
from __future__ import annotations

import contextvars
import json
import uuid
from xml.sax.saxutils import escape

from . import __version__

# The acting operator for the current request / queued job (set by the RPC server).
ACTOR: contextvars.ContextVar[dict | None] = contextvars.ContextVar("lexi_actor", default=None)
SOFTWARE = f"Lexi Digital Scan {__version__}"

# LoC PREMIS eventType terms used by the engine
CAPTURE = "capture"                       # camera / phone capture of an original
INGESTION = "ingestion"                   # import of existing files (scans, PDFs, 3D)
DIGEST = "message digest calculation"     # SHA-256 computed at ingest
METADATA_EXTRACTION = "metadata extraction"
CREATION = "creation"                     # derived version / OCR / PDF / 3D model / AI version
METADATA_MODIFICATION = "metadata modification"
FIXITY = "fixity check"
VALIDATION = "validation"                 # QC approval, format validation, colour-target QA
FORMAT_ID = "format identification"
DISSEMINATION = "dissemination"           # export / push to the eLibrary
PACKAGE = "information package creation"
DELETION = "deletion"                     # discard of a draft capture (moved aside, retained)
ACCESSION = "accession"                   # new item registered


def record(cat, type: str, item_id: str | None = None, detail: str = "", outcome: str = "success",
           outcome_detail: str | None = None, version_id: str | None = None, file_id: str | None = None,
           actor: dict | None = None) -> str:
    from .catalog import now

    a = actor or ACTOR.get() or {}
    eid = uuid.uuid4().hex
    with cat.conn() as c:
        c.execute("INSERT INTO premis_events (id,item_id,version_id,file_id,type,datetime,detail,outcome,outcome_detail,"
                  "actor_id,actor_name,actor_role,software) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (eid, item_id, version_id, file_id, type, now(), detail[:2000], outcome,
                   (json.dumps(outcome_detail, ensure_ascii=False) if isinstance(outcome_detail, (dict, list))
                    else outcome_detail), a.get("id"), a.get("name") or "unassigned", a.get("role"),
                   SOFTWARE + (f" @ {a['station']}" if a.get("station") else "")))
    return eid


def events(cat, item_id: str | None = None, limit: int = 1000) -> list[dict]:
    sql = "SELECT * FROM premis_events" + (" WHERE item_id=?" if item_id else "") + " ORDER BY datetime, rowid LIMIT ?"
    with cat.conn() as c:
        rows = c.execute(sql, ((item_id,) if item_id else ()) + (limit,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ PREMIS XML

def _e(v) -> str:
    return escape(str(v if v is not None else ""))


def premis_xml(item: dict, evs: list[dict], files: list[dict], org_code: str) -> str:
    """PREMIS 3.0 document for one item. `files` are the package files (use/href/sha256/bytes/mime)."""
    acc = item["accession"]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<premis xmlns="http://www.loc.gov/premis/v3" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
           'xsi:schemaLocation="http://www.loc.gov/premis/v3 https://www.loc.gov/standards/premis/premis.xsd" version="3.0">']
    out += ['  <object xsi:type="intellectualEntity">',
            f'    <objectIdentifier><objectIdentifierType>local</objectIdentifierType><objectIdentifierValue>{_e(acc)}</objectIdentifierValue></objectIdentifier>',
            '  </object>']
    for f in files:
        out += ['  <object xsi:type="file">',
                f'    <objectIdentifier><objectIdentifierType>package-path</objectIdentifierType><objectIdentifierValue>{_e(f["href"])}</objectIdentifierValue></objectIdentifier>',
                '    <objectCharacteristics>',
                '      <compositionLevel>0</compositionLevel>',
                f'      <fixity><messageDigestAlgorithm>SHA-256</messageDigestAlgorithm><messageDigest>{_e(f["sha256"])}</messageDigest>'
                f'<messageDigestOriginator>{_e(SOFTWARE)}</messageDigestOriginator></fixity>',
                f'      <size>{int(f.get("bytes") or 0)}</size>',
                f'      <format><formatDesignation><formatName>{_e(f.get("format_name") or f.get("mime") or "application/octet-stream")}</formatName>'
                + (f'<formatVersion>{_e(f["format_version"])}</formatVersion>' if f.get("format_version") else "")
                + '</formatDesignation>'
                + (f'<formatRegistry><formatRegistryName>PRONOM</formatRegistryName><formatRegistryKey>{_e(f["puid"])}</formatRegistryKey></formatRegistry>' if f.get("puid") else "")
                + '</format>',
                f'      <creatingApplication><creatingApplicationName>{_e(SOFTWARE)}</creatingApplicationName></creatingApplication>',
                '    </objectCharacteristics>',
                f'    <relationship><relationshipType>structural</relationshipType><relationshipSubType>is included in</relationshipSubType>'
                f'<relatedObjectIdentifier><relatedObjectIdentifierType>local</relatedObjectIdentifierType><relatedObjectIdentifierValue>{_e(acc)}</relatedObjectIdentifierValue></relatedObjectIdentifier></relationship>',
                '  </object>']
    agents: dict[str, tuple[str, str]] = {"software": (SOFTWARE, "software"), "org": (org_code, "organization")}
    for ev in evs:
        if ev.get("actor_id"):
            agents[ev["actor_id"]] = (f'{ev["actor_name"]} ({ev.get("actor_role") or "operator"})', "person")
    for ev in evs:
        out += ['  <event>',
                f'    <eventIdentifier><eventIdentifierType>UUID</eventIdentifierType><eventIdentifierValue>{_e(ev["id"])}</eventIdentifierValue></eventIdentifier>',
                f'    <eventType authority="eventType" authorityURI="http://id.loc.gov/vocabulary/preservation/eventType">{_e(ev["type"])}</eventType>',
                f'    <eventDateTime>{_e(ev["datetime"])}</eventDateTime>',
                f'    <eventDetailInformation><eventDetail>{_e(ev["detail"])}</eventDetail></eventDetailInformation>',
                f'    <eventOutcomeInformation><eventOutcome>{_e(ev["outcome"])}</eventOutcome>'
                + (f'<eventOutcomeDetail><eventOutcomeDetailNote>{_e(ev["outcome_detail"])}</eventOutcomeDetailNote></eventOutcomeDetail>' if ev.get("outcome_detail") else "")
                + '</eventOutcomeInformation>']
        for key in ([ev["actor_id"]] if ev.get("actor_id") else []) + ["software"]:
            out.append(f'    <linkingAgentIdentifier><linkingAgentIdentifierType>local</linkingAgentIdentifierType><linkingAgentIdentifierValue>{_e(key)}</linkingAgentIdentifierValue>'
                       f'<linkingAgentRole>{"implementer" if key != "software" else "executing program"}</linkingAgentRole></linkingAgentIdentifier>')
        out += [f'    <linkingObjectIdentifier><linkingObjectIdentifierType>local</linkingObjectIdentifierType><linkingObjectIdentifierValue>{_e(acc)}</linkingObjectIdentifierValue></linkingObjectIdentifier>',
                '  </event>']
    for key, (name, typ) in agents.items():
        out += ['  <agent>',
                f'    <agentIdentifier><agentIdentifierType>local</agentIdentifierType><agentIdentifierValue>{_e(key)}</agentIdentifierValue></agentIdentifier>',
                f'    <agentName>{_e(name)}</agentName>', f'    <agentType>{typ}</agentType>', '  </agent>']
    out.append('</premis>')
    return "\n".join(out) + "\n"

"""Validate exported XML against the official schemas in tests/schemas/ (v1.29). Test-only."""
from pathlib import Path

from lxml import etree

HERE = Path(__file__).parent / "schemas"
_LOCAL = {"http://www.loc.gov/standards/xlink/xlink.xsd": HERE / "xlink.xsd"}
_cache: dict[str, etree.XMLSchema] = {}


class _Resolver(etree.Resolver):
    def resolve(self, url, pubid, context):
        if url in _LOCAL:
            return self.resolve_filename(str(_LOCAL[url]), context)
        return None


def schema(name: str) -> etree.XMLSchema:
    if name not in _cache:
        parser = etree.XMLParser(no_network=True)
        parser.resolvers.add(_Resolver())
        _cache[name] = etree.XMLSchema(etree.parse(str(HERE / name), parser))
    return _cache[name]


def loc_schema(name: str):
    """The loc.gov schemas (MARC21slim.xsd, mets.xsd, premis.xsd) from the folder in LEXI_XSD_LOC, or None.
    They may import other loc.gov / w3.org schemas, so this parser may use the network (CI only)."""
    import os
    d = os.environ.get("LEXI_XSD_LOC")
    if not d or not (Path(d) / name).exists():
        return None
    key = "loc:" + name
    if key not in _cache:
        _cache[key] = etree.XMLSchema(etree.parse(str(Path(d) / name)))
    return _cache[key]


def loc_errors(xml: bytes | str, name: str) -> list[str] | None:
    """Like errors() for a loc.gov schema; None when LEXI_XSD_LOC does not hold it (the sandbox)."""
    s = loc_schema(name)
    if s is None:
        return None
    doc = etree.fromstring(xml.encode() if isinstance(xml, str) else xml)
    return [] if s.validate(doc) else [f"line {e.line}: {e.message}" for e in s.error_log]


def errors(xml: bytes | str, name: str) -> list[str]:
    """[] when the document is valid, else 'line N: message' for each problem."""
    doc = etree.fromstring(xml.encode() if isinstance(xml, str) else xml)
    s = schema(name)
    return [] if s.validate(doc) else [f"line {e.line}: {e.message}" for e in s.error_log]

# Official schemas used by the tests (not shipped in the app)

| File | Standard | Source | Version / commit | Licence |
|---|---|---|---|---|
| `ead3.xsd` | EAD3 (Society of American Archivists) | https://github.com/SAA-SDT/EAD3 (the official home) | release 1.1.1, commit f069085 (2021-02-10) | CC0 1.0 (`LICENSE-EAD3.txt`) |
| `alto-4-4.xsd` | ALTO 4.4 (ALTO Board / Library of Congress) | https://github.com/altoxml/schema (named by the board as the alternate source of loc.gov's copy) | commit 1a67f01 (2023-04-07) | published by the ALTO Board for use |
| `xlink.xsd` | XLink 1.1 simple links | **local stand-in** written here, because ALTO imports loc.gov's `xlink.xsd` and loc.gov is unreachable from the build sandbox | — | ours |

`tests/xsd.py` validates with lxml and resolves ALTO's loc.gov XLink import to the local stand-in.
MARC21slim, METS and PREMIS schemas live only on loc.gov: validate those in CI (`.github/workflows/engine.yml`).
To refresh: copy the newer file from the source repo, update this table, and run the suite.

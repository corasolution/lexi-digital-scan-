# lexicore/scan-import

Imports **Lexi Digital Scan** export packages (BagIt 1.0 zip, schema `lexi-scan/item@1`) into **Lexi eLibrary**.

```bash
composer require lexicore/scan-import          # (path or VCS repo until published)
php artisan migrate
php artisan scan-import:run storage/LDS-EXP-20261121-092749.zip --dry-run
php artisan scan-import:run storage/LDS-EXP-20261121-092749.zip          # or --queue
```

What it guarantees
- The whole bag is verified before anything is written: SHA-256 of every payload file, no missing or unlisted files, Payload-Oxum, tag manifest, no path traversal. A bad package is rejected in full.
- Each `metadata.json` is validated and cross-checked against the bag manifest. A bad item fails alone; the rest of the batch imports.
- Files are checksum-verified again while streaming into storage (R2/S3/local); a mismatched file never lands.
- Idempotent: each record carries a fingerprint, so re-importing the same package reports `unchanged`, and a corrected re-export reports `updated` (same record id).

Catalogue records: each item's MARC21 (MARCXML) and BIBFRAME (RDF/XML) are verified against the bag manifest and passed to the mapper as `$catalogRecords` (`marc21`, `bibframe`); the staging table stores them in `marcxml` / `bibframe`.

Integrate with the eLibrary catalogue
- Bind your own `Contracts\CatalogMapper` (see `docs/ElibraryMapper.example.php`) via `SCAN_IMPORT_MAPPER`.
- The default `TableCatalogMapper` writes to `scan_import_records`, a usable staging/review catalogue.

Direct push from the desktop app: set `SCAN_IMPORT_HTTP=true`. Routes (`auth:sanctum`):
`POST /api/scan-import` (multipart `package`, `dry_run`) → 202 `{batch}`; `GET /api/scan-import/{batch}` → status + report.

Config: `SCAN_IMPORT_DISK` (e.g. `r2`), `SCAN_IMPORT_PREFIX` (default `scans`), `SCAN_IMPORT_QUEUE`, `SCAN_IMPORT_MAX_MB`.

Tests
- `php tests/core.php`: framework-free core, no dependencies (15 tests, real package + tampered copies).
- `vendor/bin/phpunit`: Laravel integration via Orchestra Testbench (needs `composer install`).
- `tests/push-server.php`: stand-in push endpoint used by the desktop engine's e2e test.

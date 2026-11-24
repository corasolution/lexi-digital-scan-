<?php

return [
    // Filesystem disk for imported files (e.g. 'r2' configured in config/filesystems.php, or 'local')
    'disk' => env('SCAN_IMPORT_DISK', 'local'),

    // Key prefix on that disk: <prefix>/<accession>/<href>
    'prefix' => env('SCAN_IMPORT_PREFIX', 'scans'),

    // Class implementing Lexicore\ScanImport\Contracts\CatalogMapper.
    // Default stores records in the package's own `scan_import_records` table (a staging catalogue).
    // Lexi eLibrary should bind its own mapper that writes to its real resource/book models.
    'mapper' => env('SCAN_IMPORT_MAPPER', \Lexicore\ScanImport\Laravel\TableCatalogMapper::class),

    'queue' => env('SCAN_IMPORT_QUEUE', 'default'),

    // Authors offered to scan stations (GET {prefix}/scan-import/authors, same auth as the push API).
    // Stations link items to these instead of creating duplicates. Bind 'source' to your own
    // Lexicore\ScanImport\Contracts\AuthorSource when the author model is not one plain table.
    'authors' => [
        'source' => env('SCAN_IMPORT_AUTHOR_SOURCE', \Lexicore\ScanImport\Laravel\TableAuthorSource::class),
        'table' => env('SCAN_IMPORT_AUTHOR_TABLE', 'authors'),
        'per_page' => 500,
        'public_url' => env('SCAN_IMPORT_AUTHOR_URL'),   // e.g. https://elibrary.mpwt.gov.kh/authors (→ /authors/{id})
        'columns' => [   // null = the table has no such column
            'id' => 'id', 'name' => 'name', 'name_km' => 'name_km', 'name_latin' => null, 'variants' => null,
            'kind' => null, 'dates' => null, 'updated_at' => 'updated_at', 'deleted_at' => 'deleted_at',
        ],
    ],

    // Direct push from the desktop app: POST {prefix}/scan-import with the zip as "package".
    'http' => [
        'enabled' => env('SCAN_IMPORT_HTTP', false),
        'prefix' => 'api',
        'middleware' => ['api', 'auth:sanctum'],
        'max_mb' => (int) env('SCAN_IMPORT_MAX_MB', 2048),
    ],
];

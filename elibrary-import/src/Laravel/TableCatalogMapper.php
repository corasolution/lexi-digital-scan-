<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel;

use Lexicore\ScanImport\Contracts\CatalogMapper;
use Lexicore\ScanImport\Contracts\CatalogRef;
use Lexicore\ScanImport\Schema\ItemRecord;

/**
 * Default mapper: a staging catalogue table. Useful on its own (review queue before
 * publishing) and as the reference for writing the eLibrary's real mapper — see
 * docs/ElibraryMapper.example.php.
 */
final class TableCatalogMapper implements CatalogMapper
{
    public function find(string $accession): ?CatalogRef
    {
        $r = ScanRecord::query()->where('accession', $accession)->first(['id', 'fingerprint']);
        return $r ? new CatalogRef((string) $r->id, $r->fingerprint) : null;
    }

    public function upsert(ItemRecord $record, array $files, ?string $fullText, ?CatalogRef $existing, array $catalogRecords = []): string
    {
        $row = ScanRecord::query()->updateOrCreate(['accession' => $record->accession], [
            'item_type' => $record->itemType,
            'title' => $record->title(),
            'dublin_core' => $record->dublinCore,
            'local' => $record->local,
            'digitization' => $record->digitization,
            'files' => $files,
            'full_text' => $fullText,
            'fingerprint' => $record->fingerprint(),
            'marcxml' => $catalogRecords['marc21'] ?? null,
            'bibframe' => $catalogRecords['bibframe'] ?? null,
        ]);
        return (string) $row->id;
    }
}

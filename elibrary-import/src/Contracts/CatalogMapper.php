<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Contracts;

use Lexicore\ScanImport\Schema\ItemRecord;

/**
 * THE integration point with Lexi eLibrary. Implement this against the eLibrary's own
 * models (book/resource, attachments, full-text index). The package ships
 * Laravel\TableCatalogMapper as a working default that stores records in its own table.
 */
interface CatalogMapper
{
    /** Existing catalogue record for this accession (dc:identifier), or null. */
    public function find(string $accession): ?CatalogRef;

    /**
     * Create or update the catalogue record. $files maps each FileRef->href to the
     * locator returned by FileStore. $fullText is the OCR text (may be null).
     * Return the eLibrary record id.
     *
     * $catalogRecords holds the raw catalogue records shipped with the item, keyed by kind
     * ('marc21' => MARCXML, 'bibframe' => RDF/XML, 'premis' => PREMIS 3 provenance (who captured,
     * QC sign-off, fixity), 'mets' => METS with MIX technical metadata) — store them if the eLibrary
     * keeps MARC (e.g. to hand off to Koha), a linked-data graph, or a preservation record.
     *
     * @param array<string,string> $files
     * @param array<string,string> $catalogRecords
     */
    public function upsert(ItemRecord $record, array $files, ?string $fullText, ?CatalogRef $existing, array $catalogRecords = []): string;
}

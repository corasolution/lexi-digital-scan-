<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Import;

use Lexicore\ScanImport\Bag\BagReader;
use Lexicore\ScanImport\Contracts\CatalogMapper;
use Lexicore\ScanImport\Contracts\FileStore;
use Lexicore\ScanImport\Exceptions\InvalidBag;
use Lexicore\ScanImport\Exceptions\InvalidRecord;
use Lexicore\ScanImport\Schema\ItemRecord;

/**
 * Imports a Lexi Digital Scan export package into the catalogue.
 *
 *   1. Verify the whole bag (checksums, completeness) — any failure rejects the batch.
 *   2. Per item: parse + validate metadata.json; cross-check each listed file against the
 *      bag manifest; skip if the catalogue already has the same fingerprint.
 *   3. Upload files (idempotent, checksum-verified on the way), then upsert the record.
 *   4. One item failing never stops the others; the report says what happened to each.
 *
 * Framework-free: Laravel wiring lives in src/Laravel.
 */
final class Importer
{
    public function __construct(
        private readonly FileStore $files,
        private readonly CatalogMapper $catalog,
        private readonly string $prefix = 'scans',
    ) {}

    public function import(string $zipPath, bool $dryRun = false): ImportReport
    {
        $bag = (new BagReader($zipPath))->verify();
        $batch = $bag->json('data/batch.json');
        if (($batch['schema'] ?? null) !== 'lexi-scan/batch@1') {
            throw new InvalidBag('Unsupported batch schema ' . json_encode($batch['schema'] ?? null));
        }
        $report = new ImportReport((string) ($batch['batch_id'] ?? basename($zipPath, '.zip')), $dryRun);

        foreach ((array) ($batch['items'] ?? []) as $entry) {
            $acc = (string) ($entry['accession'] ?? '?');
            try {
                $metaPath = 'data/' . ltrim((string) ($entry['path'] ?? ''), '/');
                if (!preg_match('#^data/items/[A-Za-z0-9-]+/metadata\.json$#', $metaPath)) {
                    throw new InvalidRecord("bad metadata path for {$acc}");
                }
                $record = ItemRecord::fromArray($bag->json($metaPath), dirname($metaPath));
                $acc = $record->accession;
                $this->crossCheck($bag, $record);

                $existing = $this->catalog->find($acc);
                $fp = $record->fingerprint();
                if ($existing && $existing->fingerprint === $fp) {
                    $report->add($acc, 'unchanged', $existing->id);
                    continue;
                }
                if ($dryRun) {
                    $report->add($acc, $existing ? 'would-update' : 'would-create', $existing?->id);
                    continue;
                }

                $locators = [];
                foreach ($record->files as $f) {
                    $dest = "{$this->prefix}/{$acc}/{$f->href}";
                    if (!$this->files->has($dest, $f->sha256)) {
                        $this->files->put($dest, $bag->stream($record->dir . $f->href), $f->sha256, $f->mime);
                    }
                    $locators[$f->href] = $this->files->locator($dest);
                }
                // IIIF folder (manifest + level-0 deep-zoom tiles): copied whole, so static hosting
                // serves it as-is. Tiles aren't listed one by one in metadata.json; the bag manifest
                // (already verified) covers every one, and the iiif-info files ARE listed, so a tile
                // change still changes the fingerprint.
                foreach ($bag->payloadUnder($record->dir . 'iiif/') as $rel) {
                    $sub = substr($rel, strlen($record->dir));
                    if (isset($locators[$sub])) {
                        continue;
                    }
                    $dest = "{$this->prefix}/{$acc}/{$sub}";
                    $sha = (string) $bag->manifestHash($rel);
                    if (!$this->files->has($dest, $sha)) {
                        $this->files->put($dest, $bag->stream($rel), $sha, str_ends_with($rel, '.json') ? 'application/json' : 'image/jpeg');
                    }
                }
                $text = ($h = $record->fullTextHref()) ? $bag->text($record->dir . $h) : null;
                $catalogRecords = [];
                foreach (['marc21', 'bibframe', 'premis', 'mets'] as $kind) {
                    $rel = $record->recordFile($kind);
                    if ($rel !== null && $bag->manifestHash($rel) !== null) { // only files the verified manifest covers
                        $catalogRecords[$kind] = $bag->text($rel);
                    }
                }
                $id = $this->catalog->upsert($record, $locators, $text, $existing, $catalogRecords);
                $report->add($acc, $existing ? 'updated' : 'created', $id);
            } catch (\Throwable $e) {
                // The bag itself was verified above; anything here is about this one item.
                $report->add($acc, 'failed', null, $e->getMessage());
            }
        }
        foreach ((array) ($batch['skipped'] ?? []) as $s) {
            $report->add((string) ($s['accession'] ?? '?'), 'skipped-by-scanner', null, implode(', ', (array) ($s['problems'] ?? [])));
        }
        return $report;
    }

    /** metadata.json checksums must agree with the (already verified) bag manifest. */
    private function crossCheck(BagReader $bag, ItemRecord $r): void
    {
        foreach ($r->files as $f) {
            $rel = $r->dir . $f->href;
            $m = $bag->manifestHash($rel);
            if ($m === null) {
                throw new InvalidRecord("{$r->accession}: {$f->href} is not in the bag manifest");
            }
            if ($m !== $f->sha256) {
                throw new InvalidRecord("{$r->accession}: checksum in metadata.json disagrees with manifest for {$f->href}");
            }
        }
    }
}

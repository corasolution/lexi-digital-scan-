<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Schema;

use Lexicore\ScanImport\Exceptions\InvalidRecord;

/**
 * One item from `data/items/<accession>/metadata.json`, schema "lexi-scan/item@1".
 * Immutable, validated on construction. Mappers read from here — never from raw arrays.
 */
final class ItemRecord
{
    public const SCHEMA = 'lexi-scan/item@1';
    public const TYPES = ['photo', 'book', 'map', 'document', 'pdf', 'object'];
    // item@1 is additive: 3D objects added 'access-model' (GLB), 'preview' (PNG renders), 'model-source' (original scan files)
    public const FILE_USES = ['access-image', 'access-pdf', 'master', 'fulltext', 'hocr', 'alto', 'access-model', 'preview', 'model-source', 'iiif-info'];

    /**
     * @param array<string,mixed> $dublinCore
     * @param array<string,mixed> $local
     * @param array<string,mixed> $digitization
     * @param list<FileRef> $files
     */
    private function __construct(
        public readonly string $accession,
        public readonly string $sourceId,
        public readonly string $itemType,
        public readonly array $dublinCore,
        public readonly array $local,
        public readonly array $digitization,
        public readonly array $files,
        public readonly string $dir, // "data/items/<accession>/"
        public readonly array $records = [], // e.g. ['marc21' => 'marc.xml', 'bibframe' => 'bibframe.rdf']
        /** Archival context (v1.3+): reference_code, path[{level, code, title, reference_code}], inherited{…}; null = not arranged */
        public readonly ?array $arrangement = null,
        /** Access (v1.4+): level open|restricted, until, reason, export_mode full|metadata-only, redacted */
        public readonly array $access = ['level' => 'open'],
        /** @var array<string,mixed> the whole metadata.json, for fields added after item@1 (authorities, …) */
        public readonly array $raw = [],
    ) {}

    /** @param array<string,mixed> $a */
    public static function fromArray(array $a, string $dir): self
    {
        $schema = $a['schema'] ?? null;
        if ($schema !== self::SCHEMA) {
            throw new InvalidRecord("Unsupported schema " . json_encode($schema) . ' (expected ' . self::SCHEMA . ')');
        }
        $acc = (string) ($a['accession'] ?? '');
        if (!preg_match('/^[A-Z]{2,6}-\d{4}-\d{6}$/', $acc)) {
            throw new InvalidRecord("Bad accession number '{$acc}'");
        }
        $type = (string) ($a['item_type'] ?? '');
        if (!in_array($type, self::TYPES, true)) {
            throw new InvalidRecord("{$acc}: bad item_type '{$type}'");
        }
        $dc = $a['dublin_core'] ?? null;
        if (!is_array($dc) || trim((string) ($dc['title'] ?? '')) === '') {
            throw new InvalidRecord("{$acc}: dublin_core.title is required");
        }
        foreach (['creator', 'contributor', 'subject', 'language'] as $listField) {
            if (isset($dc[$listField]) && !is_array($dc[$listField])) {
                $dc[$listField] = [(string) $dc[$listField]];
            }
        }
        $files = [];
        foreach ((array) ($a['files'] ?? []) as $f) {
            $files[] = FileRef::fromArray((array) $f, $acc);
        }
        // A record without files is legitimate only when the scanner says so: records-only exports and
        // restricted items without a redacted version (v1.4 `access.export_mode = metadata-only`).
        $recordOnly = (($a['access']['export_mode'] ?? null) === 'metadata-only') || !empty($a['digitization']['records_only']);
        if ($files === [] && !$recordOnly) {
            throw new InvalidRecord("{$acc}: no files");
        }
        return new self($acc, (string) ($a['source_id'] ?? ''), $type, $dc, (array) ($a['local'] ?? []),
            (array) ($a['digitization'] ?? []), $files, rtrim($dir, '/') . '/',
            array_filter((array) ($a['records'] ?? []), fn ($v) => is_string($v) && preg_match('#^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)?$#', $v) && !str_contains($v, '..')),
            isset($a['arrangement']) && is_array($a['arrangement']) ? $a['arrangement'] : null,
            isset($a['access']) && is_array($a['access']) ? $a['access'] : ['level' => 'open'], $a);
    }

    /** e.g. "KH-MPWT-F01/S02/003/LDS-2026-000014", or null when the item is not arranged */
    public function referenceCode(): ?string
    {
        return $this->arrangement['reference_code'] ?? null;
    }

    /** 'open' or 'restricted' (closed items never leave the scanner). Restricted = show the record; files only if redacted. */
    public function accessLevel(): string
    {
        return (string) ($this->access['level'] ?? 'open');
    }

    /**
     * Controlled names/subjects (v1.14+): [{field, value, authority_id, kind, label, source, uri, elibrary_id}].
     * @return list<array<string,mixed>>
     */
    public function authorities(): array
    {
        return array_values(array_filter((array) ($this->raw['authorities'] ?? []), 'is_array'));
    }

    /**
     * eLibrary author ids for a field (default creator), in record order — attach these EXISTING authors
     * instead of creating new ones. Values without an eLibrary id are left to the mapper (create or match by name).
     * @return list<string>
     */
    public function elibraryAuthorIds(string $field = 'creator'): array
    {
        $ids = [];
        foreach ($this->authorities() as $a) {
            if (($a['field'] ?? null) === $field && ($a['source'] ?? null) === 'elibrary' && !empty($a['elibrary_id'])) {
                $ids[] = (string) $a['elibrary_id'];
            }
        }
        return array_values(array_unique($ids));
    }

    public function isMetadataOnly(): bool
    {
        return ($this->access['export_mode'] ?? 'full') === 'metadata-only';
    }

    public function title(): string
    {
        return trim((string) $this->dublinCore['title']);
    }

    /** @return list<string> ISO 639-3 codes */
    public function languages(): array
    {
        return array_values(array_map('strval', $this->dublinCore['language'] ?? []));
    }

    public function dc(string $field): mixed
    {
        return $this->dublinCore[$field] ?? null;
    }

    public function pdf(): ?FileRef
    {
        foreach ($this->files as $f) {
            if ($f->use === 'access-pdf') {
                return $f;
            }
        }
        return null;
    }

    /** Package path of a catalogue record file for this item (marc21, bibframe, bibframe_jsonld, dublin_core, mets). */
    public function recordFile(string $kind): ?string
    {
        return isset($this->records[$kind]) ? $this->dir . $this->records[$kind] : null;
    }

    /** True when the exported images are an AI restoration (Real-ESRGAN) — show a visible label. */
    public function isAiGenerated(): bool
    {
        return (bool) ($this->digitization['ai_generated'] ?? false);
    }

    /** Web-ready 3D model (binary glTF, metres, +Y up) for 3D object items. */
    public function model(): ?FileRef
    {
        return $this->filesByUse('access-model')[0] ?? null;
    }

    /** @return array<string,mixed>|null faces, vertices, extents (m), textured … */
    public function modelStats(): ?array
    {
        $m = $this->digitization['model'] ?? null;
        return is_array($m) ? $m : null;
    }

    /** @return list<FileRef> */
    public function filesByUse(string $use): array
    {
        return array_values(array_filter($this->files, fn (FileRef $f) => $f->use === $use));
    }

    /** IIIF Presentation 3 manifest (relative to the item folder), when the package has one */
    public function iiifManifestHref(): ?string
    {
        return $this->recordFile('iiif');
    }

    /** ALTO 4 files by page */
    public function alto(): array
    {
        return $this->filesByUse('alto');
    }

    public function fullTextHref(): ?string
    {
        return $this->filesByUse('fulltext')[0]->href ?? null;
    }

    /**
     * Stable fingerprint of what this record would put in the catalogue. Same fingerprint =
     * nothing to do on re-import; different = update.
     */
    public function fingerprint(): string
    {
        $hashes = array_map(fn (FileRef $f) => $f->use . ':' . $f->href . ':' . $f->sha256, $this->files);
        sort($hashes);
        $md = $this->dublinCore + ['_local' => $this->local] + ($this->arrangement ? ['_arr' => $this->arrangement['reference_code'] ?? null] : [])
            + ($this->elibraryAuthorIds() ? ['_authors' => $this->elibraryAuthorIds()] : []);   // a newly linked author = update
        self::ksortDeep($md);
        return hash('sha256', json_encode([$md, $hashes], JSON_UNESCAPED_UNICODE));
    }

    /** @param array<mixed> $a */
    private static function ksortDeep(array &$a): void
    {
        ksort($a);
        foreach ($a as &$v) {
            if (is_array($v) && !array_is_list($v)) {
                self::ksortDeep($v);
            }
        }
    }
}

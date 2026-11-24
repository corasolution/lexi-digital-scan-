<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Schema;

use Lexicore\ScanImport\Exceptions\InvalidRecord;

/** One entry of metadata.json "files": a payload file of the item, with its checksum. */
final class FileRef
{
    private function __construct(
        public readonly string $id,
        public readonly string $use,     // access-image | access-pdf | master | fulltext | hocr
        public readonly string $href,    // relative to the item dir, e.g. "images/0001.jpg"
        public readonly ?int $seq,
        public readonly ?string $mime,
        public readonly int $bytes,
        public readonly string $sha256,
    ) {}

    /** @param array<string,mixed> $f */
    public static function fromArray(array $f, string $acc): self
    {
        $href = (string) ($f['href'] ?? '');
        if ($href === '' || str_contains($href, '..') || str_starts_with($href, '/') || str_contains($href, '\\')) {
            throw new InvalidRecord("{$acc}: unsafe file href '{$href}'");
        }
        $use = (string) ($f['use'] ?? '');
        if (!in_array($use, ItemRecord::FILE_USES, true)) {
            throw new InvalidRecord("{$acc}: unknown file use '{$use}'");
        }
        $sha = strtolower((string) ($f['sha256'] ?? ''));
        if (!preg_match('/^[a-f0-9]{64}$/', $sha)) {
            throw new InvalidRecord("{$acc}: bad sha256 for {$href}");
        }
        return new self((string) ($f['id'] ?? ''), $use, $href, isset($f['seq']) ? (int) $f['seq'] : null,
            isset($f['mime']) ? (string) $f['mime'] : null, (int) ($f['bytes'] ?? 0), $sha);
    }
}

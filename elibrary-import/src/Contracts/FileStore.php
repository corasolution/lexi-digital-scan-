<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Contracts;

/**
 * Where imported files go (R2 / S3 / local disk). Paths are "<prefix>/<accession>/<href>".
 * Implementations must be idempotent: putting the same path with the same sha256 again is a no-op.
 */
interface FileStore
{
    /** @param resource $stream */
    public function put(string $path, $stream, string $sha256, ?string $mime): void;

    /** True when the file exists AND is known to have this sha256 (skip re-upload). */
    public function has(string $path, string $sha256): bool;

    /** Public / signed URL or storage key the catalogue will store. */
    public function locator(string $path): string;
}

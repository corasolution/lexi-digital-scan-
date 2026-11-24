<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Import;

use Lexicore\ScanImport\Contracts\FileStore;

/**
 * Plain filesystem store (on-prem installs without object storage, and tests).
 * Writes to a temp file, verifies the SHA-256, then renames into place — a file that
 * doesn't match its checksum never appears at the final path.
 */
final class LocalFileStore implements FileStore
{
    public function __construct(private readonly string $root, private readonly string $urlBase = '') {}

    public function put(string $path, $stream, string $sha256, ?string $mime): void
    {
        $dest = $this->abs($path);
        @mkdir(dirname($dest), 0775, true);
        $tmp = $dest . '.part-' . bin2hex(random_bytes(4));
        $out = fopen($tmp, 'wb');
        $ctx = hash_init('sha256');
        while (!feof($stream)) {
            $chunk = fread($stream, 1 << 16);
            if ($chunk === false) {
                break;
            }
            hash_update($ctx, $chunk);
            fwrite($out, $chunk);
        }
        fclose($out);
        fclose($stream);
        if (hash_final($ctx) !== $sha256) {
            @unlink($tmp);
            throw new \RuntimeException("Checksum mismatch while storing {$path}");
        }
        rename($tmp, $dest);
    }

    public function has(string $path, string $sha256): bool
    {
        $p = $this->abs($path);
        return is_file($p) && hash_file('sha256', $p) === $sha256;
    }

    public function locator(string $path): string
    {
        return $this->urlBase !== '' ? rtrim($this->urlBase, '/') . '/' . $path : $path;
    }

    private function abs(string $path): string
    {
        if (str_contains($path, '..')) {
            throw new \InvalidArgumentException('unsafe path');
        }
        return rtrim($this->root, '/') . '/' . ltrim($path, '/');
    }
}

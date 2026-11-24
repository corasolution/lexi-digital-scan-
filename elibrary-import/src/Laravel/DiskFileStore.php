<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel;

use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Storage;
use Lexicore\ScanImport\Contracts\FileStore;

/**
 * Laravel filesystem disk (R2/S3/local). Each stream is spooled to a temp file while hashing;
 * only a file whose SHA-256 matches is uploaded. Stored checksums live in scan_import_files.
 */
final class DiskFileStore implements FileStore
{
    public function __construct(private readonly string $disk) {}

    public function put(string $path, $stream, string $sha256, ?string $mime): void
    {
        $tmp = tmpfile();
        $ctx = hash_init('sha256');
        $bytes = 0;
        while (!feof($stream)) {
            $chunk = fread($stream, 1 << 16);
            if ($chunk === false) {
                break;
            }
            hash_update($ctx, $chunk);
            $bytes += strlen($chunk);
            fwrite($tmp, $chunk);
        }
        fclose($stream);
        if (hash_final($ctx) !== $sha256) {
            fclose($tmp);
            throw new \RuntimeException("Checksum mismatch while storing {$path}");
        }
        rewind($tmp);
        $ok = Storage::disk($this->disk)->writeStream($path, $tmp, array_filter(['ContentType' => $mime, 'visibility' => 'private']));
        fclose($tmp);
        if ($ok === false) {
            throw new \RuntimeException("Upload failed: {$path}");
        }
        DB::table('scan_import_files')->updateOrInsert(
            ['disk' => $this->disk, 'path' => $path],
            ['sha256' => $sha256, 'bytes' => $bytes, 'updated_at' => now(), 'created_at' => now()],
        );
    }

    public function has(string $path, string $sha256): bool
    {
        return DB::table('scan_import_files')->where(['disk' => $this->disk, 'path' => $path, 'sha256' => $sha256])->exists()
            && Storage::disk($this->disk)->exists($path);
    }

    public function locator(string $path): string
    {
        // Store the disk key; the eLibrary generates (signed) URLs at read time.
        return $this->disk . '://' . $path;
    }
}

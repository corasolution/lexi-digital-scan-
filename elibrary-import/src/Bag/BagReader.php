<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Bag;

use Lexicore\ScanImport\Exceptions\InvalidBag;
use ZipArchive;

/**
 * Reads and VERIFIES a zipped BagIt 1.0 bag produced by Lexi Digital Scan.
 *
 * verify() refuses the whole batch when anything is off — a tampered, truncated or
 * half-copied package must never reach the catalogue:
 *  - bagit.txt present, version 1.0
 *  - every manifest-sha256 entry exists and its SHA-256 matches
 *  - no payload file under data/ that the manifest doesn't list
 *  - Payload-Oxum (bytes.count) matches
 *  - tagmanifest-sha256 matches the tag files
 *  - no path traversal (.., absolute paths)
 */
final class BagReader
{
    private ZipArchive $zip;
    private string $root;            // "LDS-EXP-…/" inside the zip ('' if the bag is at the zip root)
    /** @var array<string,string> payload path (relative to bag root) => sha256 */
    private array $manifest = [];
    private bool $verified = false;

    public function __construct(private readonly string $path)
    {
        if (!is_file($path)) {
            throw new InvalidBag("Package not found: {$path}");
        }
        $this->zip = new ZipArchive();
        if ($this->zip->open($path, ZipArchive::RDONLY) !== true) {
            throw new InvalidBag('Not a readable ZIP file');
        }
        $this->root = $this->findRoot();
    }

    public function __destruct()
    {
        @$this->zip->close();
    }

    private function findRoot(): string
    {
        for ($i = 0; $i < $this->zip->numFiles; $i++) {
            $name = (string) $this->zip->getNameIndex($i);
            $this->assertSafe($name);
            if ($name === 'bagit.txt' || (str_ends_with($name, '/bagit.txt') && substr_count($name, '/') === 1)) {
                return substr($name, 0, -strlen('bagit.txt'));
            }
        }
        throw new InvalidBag('bagit.txt not found — not a BagIt package');
    }

    private function assertSafe(string $name): void
    {
        if (str_contains($name, '..') || str_starts_with($name, '/') || str_contains($name, '\\') || preg_match('/^[A-Za-z]:/', $name)) {
            throw new InvalidBag("Unsafe path in package: {$name}");
        }
    }

    public function verify(): self
    {
        $bagit = $this->text('bagit.txt');
        if (!preg_match('/^BagIt-Version:\s*1\.0\s*$/m', $bagit)) {
            throw new InvalidBag('Unsupported BagIt version (expected 1.0)');
        }

        // tag manifest first: protects manifest-sha256.txt and bag-info.txt themselves
        foreach ($this->parseManifest($this->text('tagmanifest-sha256.txt')) as $rel => $hash) {
            if ($this->sha256($rel) !== $hash) {
                throw new InvalidBag("Checksum mismatch in tag file {$rel}");
            }
        }

        $this->manifest = $this->parseManifest($this->text('manifest-sha256.txt'));
        if ($this->manifest === []) {
            throw new InvalidBag('Empty payload manifest');
        }

        $bytes = 0;
        foreach ($this->manifest as $rel => $hash) {
            if (!str_starts_with($rel, 'data/')) {
                throw new InvalidBag("Manifest entry outside data/: {$rel}");
            }
            $stat = $this->zip->statName($this->root . $rel);
            if ($stat === false) {
                throw new InvalidBag("Missing payload file {$rel}");
            }
            $bytes += $stat['size'];
            if ($this->sha256($rel) !== $hash) {
                throw new InvalidBag("Checksum mismatch: {$rel}");
            }
        }

        // every payload file must be listed
        for ($i = 0; $i < $this->zip->numFiles; $i++) {
            $name = (string) $this->zip->getNameIndex($i);
            $this->assertSafe($name);
            if (!str_starts_with($name, $this->root . 'data/') || str_ends_with($name, '/')) {
                continue;
            }
            $rel = substr($name, strlen($this->root));
            if (!isset($this->manifest[$rel])) {
                throw new InvalidBag("Unlisted payload file {$rel}");
            }
        }

        $info = $this->bagInfo();
        if (isset($info['Payload-Oxum'])) {
            [$oBytes, $oCount] = array_map('intval', explode('.', $info['Payload-Oxum']) + [0, 0]);
            if ($oBytes !== $bytes || $oCount !== count($this->manifest)) {
                throw new InvalidBag("Payload-Oxum mismatch (expected {$info['Payload-Oxum']}, got {$bytes}." . count($this->manifest) . ')');
            }
        }

        $this->verified = true;
        return $this;
    }

    /** @return array<string,string> */
    private function parseManifest(string $text): array
    {
        $out = [];
        foreach (preg_split('/\R/', trim($text)) as $line) {
            if ($line === '') {
                continue;
            }
            if (!preg_match('/^([a-f0-9]{64})\s+(.+)$/', $line, $m)) {
                throw new InvalidBag("Malformed manifest line: {$line}");
            }
            $this->assertSafe($m[2]);
            $out[$m[2]] = $m[1];
        }
        return $out;
    }

    /** Verified payload paths under a prefix (e.g. an item's iiif/ tile folder). @return list<string> */
    public function payloadUnder(string $prefix): array
    {
        $this->assertSafe($prefix);
        return array_values(array_filter(array_keys($this->manifest), fn ($p) => str_starts_with($p, $prefix)));
    }

    /** @return array<string,string> */
    public function bagInfo(): array
    {
        $info = [];
        foreach (preg_split('/\R/', $this->text('bag-info.txt')) as $line) {
            if (str_contains($line, ':')) {
                [$k, $v] = array_map('trim', explode(':', $line, 2));
                $info[$k] = $v;
            }
        }
        return $info;
    }

    public function sha256(string $rel): string
    {
        $stream = $this->stream($rel);
        $ctx = hash_init('sha256');
        hash_update_stream($ctx, $stream);
        fclose($stream);
        return hash_final($ctx);
    }

    /** @return resource */
    public function stream(string $rel)
    {
        $this->assertSafe($rel);
        $s = $this->zip->getStream($this->root . $rel);
        if ($s === false) {
            throw new InvalidBag("Cannot read {$rel}");
        }
        return $s;
    }

    public function text(string $rel): string
    {
        $s = $this->zip->getFromName($this->root . $rel);
        if ($s === false) {
            throw new InvalidBag("Missing {$rel}");
        }
        return $s;
    }

    /** @return array<mixed> */
    public function json(string $rel): array
    {
        try {
            $data = json_decode($this->text($rel), true, 64, JSON_THROW_ON_ERROR);
        } catch (\JsonException $e) {
            throw new InvalidBag("Invalid JSON in {$rel}: {$e->getMessage()}");
        }
        if (!is_array($data)) {
            throw new InvalidBag("{$rel} is not a JSON object");
        }
        return $data;
    }

    public function isVerified(): bool
    {
        return $this->verified;
    }

    public function manifestHash(string $rel): ?string
    {
        return $this->manifest[$rel] ?? null;
    }

    public function path(): string
    {
        return $this->path;
    }
}

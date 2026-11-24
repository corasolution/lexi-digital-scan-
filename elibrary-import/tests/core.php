<?php

/**
 * Framework-free tests for the importer core, run with:  php tests/core.php
 * Uses a REAL package exported by Lexi Digital Scan (tests/fixtures/sample-batch.zip)
 * and tampered copies of it. No Laravel / PHPUnit needed, so it runs anywhere PHP does.
 */

declare(strict_types=1);

require __DIR__ . '/../vendor/autoload.php';

use Lexicore\ScanImport\Bag\BagReader;
use Lexicore\ScanImport\Contracts\CatalogMapper;
use Lexicore\ScanImport\Contracts\CatalogRef;
use Lexicore\ScanImport\Exceptions\InvalidBag;
use Lexicore\ScanImport\Import\Importer;
use Lexicore\ScanImport\Import\LocalFileStore;
use Lexicore\ScanImport\Schema\ItemRecord;

final class ArrayCatalog implements CatalogMapper
{
    /** @var array<string,array{id:string,fp:string,record:ItemRecord,files:array,text:?string}> */
    public array $rows = [];
    private int $n = 0;
    public ?string $failOn = null;

    public function find(string $accession): ?CatalogRef
    {
        $r = $this->rows[$accession] ?? null;
        return $r ? new CatalogRef($r['id'], $r['fp']) : null;
    }

    public array $records = [];

    public function upsert(ItemRecord $record, array $files, ?string $fullText, ?CatalogRef $existing, array $catalogRecords = []): string
    {
        $this->records[$record->accession] = $catalogRecords;
        if ($record->accession === $this->failOn) {
            throw new RuntimeException('catalogue write failed');
        }
        $id = $existing->id ?? 'rec-' . (++$this->n);
        $this->rows[$record->accession] = ['id' => $id, 'fp' => $record->fingerprint(), 'record' => $record, 'files' => $files, 'text' => $fullText];
        return $id;
    }
}

$fails = 0;
$passes = 0;
function check(string $name, callable $fn): void
{
    global $fails, $passes;
    try {
        $fn();
        $passes++;
        echo "  ok   {$name}\n";
    } catch (Throwable $e) {
        $fails++;
        echo "  FAIL {$name}\n       " . get_class($e) . ': ' . $e->getMessage() . "\n";
    }
}
function ensure(bool $c, string $msg = 'assertion failed'): void
{
    if (!$c) {
        throw new AssertionError($msg);
    }
}
function expectBag(callable $fn, string $contains): void
{
    try {
        $fn();
    } catch (InvalidBag $e) {
        ensure(str_contains($e->getMessage(), $contains), "wrong error: {$e->getMessage()}");
        return;
    }
    throw new AssertionError('expected InvalidBag');
}

$fixture = __DIR__ . '/fixtures/sample-batch.zip';
$tmp = sys_get_temp_dir() . '/scanimport-' . bin2hex(random_bytes(3));
mkdir($tmp);

/** copy the fixture and mutate it with $fn(ZipArchive $z, string $root) */
function tampered(string $fixture, string $tmp, string $name, callable $fn): string
{
    $p = "{$tmp}/{$name}.zip";
    copy($fixture, $p);
    $z = new ZipArchive();
    $z->open($p);
    $root = explode('/', (string) $z->getNameIndex(0))[0] . '/';
    $fn($z, $root);
    $z->close();
    return $p;
}

echo "BagIt verification\n";
check('real export verifies', function () use ($fixture) {
    $b = (new BagReader($fixture))->verify();
    ensure($b->isVerified());
    ensure(str_starts_with($b->bagInfo()['External-Identifier'], 'LDS-EXP-'));
});
check('modified payload file is rejected', function () use ($fixture, $tmp) {
    $p = tampered($fixture, $tmp, 'mod', fn ($z, $r) => $z->addFromString("{$r}data/items/LDS-2026-000001/text/fulltext.txt", 'tampered'));
    expectBag(fn () => (new BagReader($p))->verify(), 'Checksum mismatch');
});
check('deleted payload file is rejected', function () use ($fixture, $tmp) {
    $p = tampered($fixture, $tmp, 'del', fn ($z, $r) => $z->deleteName("{$r}data/items/LDS-2026-000002/images/0001.jpg"));
    expectBag(fn () => (new BagReader($p))->verify(), 'Missing payload');
});
check('extra unlisted file is rejected', function () use ($fixture, $tmp) {
    $p = tampered($fixture, $tmp, 'extra', fn ($z, $r) => $z->addFromString("{$r}data/items/LDS-2026-000001/evil.php", '<?php'));
    expectBag(fn () => (new BagReader($p))->verify(), 'Unlisted payload');
});
check('edited manifest is caught by the tag manifest', function () use ($fixture, $tmp) {
    $p = tampered($fixture, $tmp, 'man', function ($z, $r) {
        $m = $z->getFromName("{$r}manifest-sha256.txt");
        $z->addFromString("{$r}manifest-sha256.txt", $m . str_repeat('0', 64) . "  data/ghost.txt\n");
    });
    expectBag(fn () => (new BagReader($p))->verify(), 'tag file manifest-sha256.txt');
});
check('path traversal is rejected', function () use ($fixture, $tmp) {
    $p = tampered($fixture, $tmp, 'trav', fn ($z, $r) => $z->addFromString('../../etc/x', 'x'));
    expectBag(fn () => (new BagReader($p))->verify(), 'Unsafe path');
});
check('non-bag zip is rejected', function () use ($tmp) {
    $p = "{$tmp}/plain.zip";
    $z = new ZipArchive();
    $z->open($p, ZipArchive::CREATE);
    $z->addFromString('hello.txt', 'hi');
    $z->close();
    expectBag(fn () => new BagReader($p), 'bagit.txt not found');
});

echo "Import\n";
$store = new LocalFileStore("{$tmp}/storage", 'https://elibrary.example/storage');
$cat = new ArrayCatalog();
$imp = new Importer($store, $cat, 'scans');

check('dry run changes nothing', function () use ($imp, $cat, $fixture, $tmp) {
    $r = $imp->import($fixture, dryRun: true);
    ensure($r->counts() === ['would-create' => 2], json_encode($r->counts()));
    ensure($cat->rows === [] && !is_dir("{$tmp}/storage"));
});
check('import creates records + stores verified files', function () use ($imp, $cat, $fixture, $tmp) {
    $r = $imp->import($fixture);
    ensure($r->counts() === ['created' => 2], json_encode($r));
    $book = $cat->rows['LDS-2026-000001'];
    ensure($book['record']->title() === 'ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក', 'khmer title');
    ensure($book['record']->languages() === ['khm', 'eng']);
    ensure($book['record']->itemType === 'book' && $book['record']->pdf() !== null);
    ensure(str_contains((string) $book['text'], 'Article 12'), 'OCR text passed to mapper');
    ensure(str_contains((string) $book['text'], 'ចរាចរណ៍'), 'Khmer OCR text');
    $pdfUrl = $book['files']['access/LDS-2026-000001.pdf'];
    ensure($pdfUrl === 'https://elibrary.example/storage/scans/LDS-2026-000001/access/LDS-2026-000001.pdf', $pdfUrl);
    $onDisk = "{$tmp}/storage/scans/LDS-2026-000001/access/LDS-2026-000001.pdf";
    ensure(is_file($onDisk) && hash_file('sha256', $onDisk) === $book['record']->pdf()->sha256);
    ensure($cat->rows['LDS-2026-000002']['record']->itemType === 'photo');
});
check('MARC21 + BIBFRAME records reach the mapper', function () use ($cat) {
    $recs = $cat->records['LDS-2026-000001'] ?? [];
    ensure(str_contains($recs['marc21'] ?? '', 'http://www.loc.gov/MARC21/slim'), 'marcxml');
    ensure(str_contains($recs['marc21'], 'ច្បាប់'), 'khmer title in MARC');
    ensure(str_contains($recs['bibframe'] ?? '', 'id.loc.gov/ontologies/bibframe'), 'bibframe');
    $x = simplexml_load_string($recs['marc21']);
    ensure($x !== false, 'MARCXML parses');
});
check('re-import is idempotent (unchanged)', function () use ($imp, $fixture) {
    $r = $imp->import($fixture);
    ensure($r->counts() === ['unchanged' => 2], json_encode($r->counts()));
});
check('changed metadata -> update keeps the same record id', function () use ($imp, $cat, $fixture, $tmp) {
    $before = $cat->rows['LDS-2026-000002']['id'];
    $cat->rows['LDS-2026-000002']['fp'] = 'stale';  // as if the scanner re-exported a corrected record
    $r = $imp->import($fixture);
    ensure($r->counts() === ['unchanged' => 1, 'updated' => 1], json_encode($r->counts()));
    ensure($cat->rows['LDS-2026-000002']['id'] === $before);
});
check('one item failing does not stop the batch', function () use ($fixture, $tmp) {
    $cat = new ArrayCatalog();
    $cat->failOn = 'LDS-2026-000001';
    $r = (new Importer(new LocalFileStore("{$tmp}/s2"), $cat))->import($fixture);
    ensure($r->counts() === ['failed' => 1, 'created' => 1], json_encode($r->counts()));
    ensure($r->hasFailures() && $r->items[0]['error'] === 'catalogue write failed');
});
check('record validation: missing title fails that item only', function () {
    try {
        ItemRecord::fromArray(['schema' => 'lexi-scan/item@1', 'accession' => 'LDS-2026-000009', 'item_type' => 'book', 'dublin_core' => ['title' => ' '], 'files' => []], 'data/items/x');
        throw new AssertionError('should fail');
    } catch (\Lexicore\ScanImport\Exceptions\InvalidRecord $e) {
        ensure(str_contains($e->getMessage(), 'title is required'));
    }
});
check('record validation: unknown schema version is refused', function () {
    try {
        ItemRecord::fromArray(['schema' => 'lexi-scan/item@2'], 'd');
        throw new AssertionError('should fail');
    } catch (\Lexicore\ScanImport\Exceptions\InvalidRecord $e) {
        ensure(str_contains($e->getMessage(), 'Unsupported schema'));
    }
});
check('store refuses a stream that does not match its checksum', function () use ($tmp) {
    $s = new LocalFileStore("{$tmp}/s3");
    $f = fopen('php://memory', 'w+');
    fwrite($f, 'abc');
    rewind($f);
    try {
        $s->put('x/y.txt', $f, str_repeat('0', 64), null);
        throw new AssertionError('should fail');
    } catch (RuntimeException $e) {
        ensure(!is_file("{$tmp}/s3/x/y.txt"), 'no partial file left behind');
    }
});

echo "3D objects\n";
check('3D package imports with GLB, previews and original scan files', function () use ($tmp) {
    $cat = new ArrayCatalog();
    $r = (new Importer(new LocalFileStore("{$tmp}/s3d"), $cat))->import(__DIR__ . '/fixtures/sample-3d.zip');
    ensure(($r->counts()['created'] ?? 0) === 2, json_encode($r));
    $vase = null;
    foreach ($cat->rows as $row) {
        if ($row['record']->title() === 'Terracotta vase') { $vase = $row; }
    }
    ensure($vase !== null, 'vase imported');
    $rec = $vase['record'];
    ensure($rec->itemType === 'object' && $rec->model() !== null, 'object with GLB');
    ensure(str_ends_with($rec->model()->href, '.glb') && $rec->model()->mime === 'model/gltf-binary');
    ensure(count($rec->filesByUse('preview')) >= 4 && count($rec->filesByUse('model-source')) >= 1);
    ensure(($rec->modelStats()['textured'] ?? false) === true && $rec->local['material'] === 'Terracotta');
    ensure(is_file("{$tmp}/s3d/" . 'scans/' . $rec->accession . '/' . $rec->model()->href));
});

echo "IIIF deep zoom (v1.8)\n";
check('a map level-0 tile folder is copied whole and served next to the manifest', function () use ($tmp) {
    $cat = new ArrayCatalog();
    $r = (new Importer(new LocalFileStore("{$tmp}/smap"), $cat))->import(__DIR__ . '/fixtures/sample-map-tiles.zip');
    ensure(($r->counts()['created'] ?? 0) === 1, json_encode($r));
    $rec = $cat->rows[array_key_first($cat->rows)]['record'];
    $acc = $rec->accession;
    ensure(count($rec->filesByUse('iiif-info')) === 1, 'iiif-info listed');
    $base = glob("{$tmp}/smap/*/{$acc}/iiif")[0] ?? glob("{$tmp}/smap/{$acc}/iiif")[0] ?? null;
    ensure($base !== null, 'iiif folder stored');
    $info = json_decode((string) file_get_contents("{$base}/p1/info.json"), true);
    ensure(($info['profile'] ?? null) === 'level0');
    $tiles = 0;
    foreach (new RecursiveIteratorIterator(new RecursiveDirectoryIterator("{$base}/p1")) as $f) {
        $tiles += $f->getFilename() === 'default.jpg' ? 1 : 0;
    }
    ensure($tiles === 18, "tiles stored: {$tiles}");
    ensure(is_file("{$base}/manifest.json"), 'manifest stored');
    $again = (new Importer(new LocalFileStore("{$tmp}/smap"), $cat))->import(__DIR__ . '/fixtures/sample-map-tiles.zip');
    ensure(($again->counts()['unchanged'] ?? 0) === 1, 'idempotent');
});

echo "Access control (v1.4)\n";
check('restricted record-only item imports without files; redacted item keeps its files', function () use ($tmp) {
    $cat = new ArrayCatalog();
    $r = (new Importer(new LocalFileStore("{$tmp}/sacc"), $cat))->import(__DIR__ . '/fixtures/sample-access.zip');
    ensure(($r->counts()['created'] ?? 0) === 2, json_encode($r));
    $by = [];
    foreach ($cat->rows as $row) { $by[$row['record']->title()] = $row; }
    $ro = $by['Restricted, no redaction']['record'];
    ensure($ro->accessLevel() === 'restricted' && $ro->isMetadataOnly() && $ro->files === []);
    $red = $by['Restricted, redacted']['record'];
    ensure(!$red->isMetadataOnly() && count($red->filesByUse('access-image')) === 1 && ($red->access['redacted'] ?? false) === true);
    ensure(str_ends_with((string) $red->iiifManifestHref(), '/iiif/manifest.json'), 'IIIF manifest listed');
});
check('a record with no files is still rejected unless the scanner marks it record-only', function () {
    try {
        ItemRecord::fromArray(['schema' => 'lexi-scan/item@1', 'accession' => 'LDS-2026-000099', 'item_type' => 'book', 'dublin_core' => ['title' => 't'], 'files' => []], 'data/items/LDS-2026-000099/');
    } catch (\Lexicore\ScanImport\Exceptions\InvalidRecord $e) {
        ensure(str_contains($e->getMessage(), 'no files'));
        return;
    }
    throw new AssertionError('expected InvalidRecord');
});

echo "eLibrary authors (v1.14)\n";
check('records carry eLibrary author ids; a newly linked author changes the fingerprint', function () {
    $base = ['schema' => 'lexi-scan/item@1', 'accession' => 'LDS-2026-000100', 'item_type' => 'book',
             'dublin_core' => ['title' => 'Road law', 'creator' => ['សុខ ចាន់', 'MPWT', 'Someone new']],
             'files' => [], 'digitization' => ['records_only' => true]];
    $plain = ItemRecord::fromArray($base, 'data/items/LDS-2026-000100/');
    ensure($plain->authorities() === [] && $plain->elibraryAuthorIds() === []);
    $linked = ItemRecord::fromArray($base + ['authorities' => [
        ['field' => 'creator', 'value' => 'សុខ ចាន់', 'source' => 'elibrary', 'elibrary_id' => '1'],
        ['field' => 'creator', 'value' => 'MPWT', 'source' => 'elibrary', 'elibrary_id' => '2'],
        ['field' => 'subject', 'value' => 'Traffic law', 'source' => 'lcsh', 'elibrary_id' => null],
    ]], 'data/items/LDS-2026-000100/');
    ensure($linked->elibraryAuthorIds() === ['1', '2'], json_encode($linked->elibraryAuthorIds()));
    ensure($linked->elibraryAuthorIds('subject') === [] && count($linked->authorities()) === 3);
    ensure($plain->fingerprint() !== $linked->fingerprint(), 'linking an author must trigger an update');
});
check('author rows are normalised for the stations', function () {
    $r = \Lexicore\ScanImport\Laravel\AuthorRow::normalise(['id' => 7, 'name' => ' Sok Chan ', 'name_km' => '',
        'variants' => ['Sok Chan', ' Chan Sok ', ''], 'kind' => 'robot', 'updated_at' => '2026-11-20T08:00:00Z']);
    ensure($r['name'] === 'Sok Chan' && $r['name_km'] === null && $r['variants'] === ['Chan Sok'] && $r['kind'] === 'person' && $r['deleted'] === false, json_encode($r));
});

exec('rm -rf ' . escapeshellarg($tmp));
echo "\n{$passes} passed, {$fails} failed\n";
exit($fails ? 1 : 0);

<?php
/**
 * Stand-in for the eLibrary push endpoint, used by the desktop engine's e2e test:
 *   php -S 127.0.0.1:8899 tests/push-server.php     (env PUSH_TOKEN, PUSH_ROOT)
 * Same request/response contract as Laravel\Http\ScanImportController, but runs the
 * framework-free Importer synchronously with a file store + JSON catalogue.
 */
declare(strict_types=1);
require __DIR__ . '/../vendor/autoload.php';

use Lexicore\ScanImport\Contracts\{CatalogMapper, CatalogRef};
use Lexicore\ScanImport\Import\{Importer, LocalFileStore};
use Lexicore\ScanImport\Schema\ItemRecord;

$root = getenv('PUSH_ROOT') ?: sys_get_temp_dir() . '/push-server';
@mkdir("$root/batches", 0775, true);
header('Content-Type: application/json');
if (($_SERVER['HTTP_AUTHORIZATION'] ?? '') !== 'Bearer ' . (getenv('PUSH_TOKEN') ?: 'secret')) {
    http_response_code(401); echo json_encode(['message' => 'Unauthenticated.']); return;
}
final class JsonCatalog implements CatalogMapper {
    public function __construct(private string $file) {}
    private function load(): array { return is_file($this->file) ? json_decode(file_get_contents($this->file), true) : []; }
    public function find(string $a): ?CatalogRef { $r = $this->load()[$a] ?? null; return $r ? new CatalogRef($r['id'], $r['fp']) : null; }
    public function upsert(ItemRecord $rec, array $files, ?string $text, ?CatalogRef $ex, array $catalogRecords = []): string {
        $all = $this->load(); $id = $ex->id ?? (string) (count($all) + 1);
        $all[$rec->accession] = ['id' => $id, 'fp' => $rec->fingerprint(), 'title' => $rec->title(), 'files' => $files,
            'chars' => mb_strlen((string) $text), 'record_kinds' => array_keys($catalogRecords)];
        file_put_contents($this->file, json_encode($all, JSON_UNESCAPED_UNICODE)); return $id;
    }
}
$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if ($_SERVER['REQUEST_METHOD'] === 'POST' && $path === '/api/scan-import') {
    $f = $_FILES['package'] ?? null;
    if (!$f || $f['error'] !== UPLOAD_ERR_OK) { http_response_code(422); echo json_encode(['message' => 'package required']); return; }
    $id = count(glob("$root/batches/*.json")) + 1;
    try {
        $report = (new Importer(new LocalFileStore("$root/storage"), new JsonCatalog("$root/catalog.json")))
            ->import($f['tmp_name'], ($_POST['dry_run'] ?? '0') === '1');
        $row = ['batch' => $id, 'batch_id' => $report->batchId, 'status' => 'done', 'error' => null, 'counts' => $report->counts(), 'report' => $report];
    } catch (Throwable $e) {
        $row = ['batch' => $id, 'status' => 'failed', 'error' => $e->getMessage(), 'counts' => null, 'report' => null];
    }
    file_put_contents("$root/batches/$id.json", json_encode($row, JSON_UNESCAPED_UNICODE));
    http_response_code(202); echo json_encode(['batch' => $id, 'status' => 'queued']); return;
}
if ($_SERVER['REQUEST_METHOD'] === 'GET' && preg_match('#^/api/scan-import/(\d+)$#', $path, $m) && is_file("$root/batches/{$m[1]}.json")) {
    echo file_get_contents("$root/batches/{$m[1]}.json"); return;
}
http_response_code(404); echo json_encode(['message' => 'not found']);

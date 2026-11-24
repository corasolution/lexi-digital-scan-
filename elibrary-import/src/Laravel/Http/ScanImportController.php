<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel\Http;

use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;
use Lexicore\ScanImport\Laravel\Jobs\ImportScanBatch;

/**
 * Direct push from the desktop app (disabled by default — config scan-import.http.enabled).
 *   POST /api/scan-import            multipart "package"=<zip>, optional dry_run=1  → 202 {batch}
 *   GET  /api/scan-import/{batch}    → status + per-item report
 */
final class ScanImportController
{
    public function store(Request $request): JsonResponse
    {
        $max = (int) config('scan-import.http.max_mb') * 1024;
        $request->validate(['package' => "required|file|mimes:zip|max:{$max}", 'dry_run' => 'sometimes|boolean']);
        $stored = $request->file('package')->store('scan-import-inbox', 'local');
        $id = ImportScanBatch::queueFor(storage_path("app/private/{$stored}"), $request->boolean('dry_run'), $request->user()?->id);
        return response()->json(['batch' => $id, 'status' => 'queued'], 202);
    }

    /** Authors from eLibrary admin for the scan stations' authority file (pull-only). */
    public function authors(Request $request): JsonResponse
    {
        $since = $request->query('since');
        if ($since !== null && strtotime((string) $since) === false) {
            return response()->json(['error' => 'since must be an ISO 8601 time'], 422);
        }
        /** @var \Lexicore\ScanImport\Contracts\AuthorSource $source */
        $source = app((string) config('scan-import.authors.source'));
        $page = max(1, (int) $request->query('page', 1));
        return response()->json($source->page($since !== null ? (string) $since : null, $page,
            (int) config('scan-import.authors.per_page', 500)));
    }

    public function show(int $batch): JsonResponse
    {
        $row = DB::table('scan_import_batches')->find($batch);
        abort_if(!$row, 404);
        return response()->json([
            'batch' => $row->id, 'batch_id' => $row->batch_id, 'status' => $row->status, 'error' => $row->error,
            'counts' => json_decode((string) $row->counts, true), 'report' => json_decode((string) $row->report, true),
        ]);
    }
}

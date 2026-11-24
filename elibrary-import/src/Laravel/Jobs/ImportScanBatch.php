<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel\Jobs;

use Illuminate\Bus\Queueable;
use Illuminate\Contracts\Queue\ShouldQueue;
use Illuminate\Foundation\Bus\Dispatchable;
use Illuminate\Queue\InteractsWithQueue;
use Illuminate\Support\Facades\DB;
use Lexicore\ScanImport\Import\Importer;

/** Runs one package import and records the outcome in scan_import_batches. */
final class ImportScanBatch implements ShouldQueue
{
    use Dispatchable, InteractsWithQueue, Queueable;

    public int $tries = 1;          // imports are idempotent; retry by re-dispatching, not automatically
    public int $timeout = 3600;

    public function __construct(public readonly int $batchRowId, public readonly string $zipPath, public readonly bool $dryRun = false) {}

    public function handle(Importer $importer): void
    {
        DB::table('scan_import_batches')->where('id', $this->batchRowId)->update(['status' => 'running', 'started_at' => now()]);
        try {
            $report = $importer->import($this->zipPath, $this->dryRun);
            DB::table('scan_import_batches')->where('id', $this->batchRowId)->update([
                'batch_id' => $report->batchId,
                'status' => 'done',
                'counts' => json_encode($report->counts()),
                'report' => json_encode($report, JSON_UNESCAPED_UNICODE),
                'finished_at' => now(),
            ]);
        } catch (\Throwable $e) {
            DB::table('scan_import_batches')->where('id', $this->batchRowId)->update([
                'status' => 'failed', 'error' => $e->getMessage(), 'finished_at' => now(),
            ]);
            throw $e;
        }
    }

    public static function queueFor(string $zipPath, bool $dryRun = false, ?int $userId = null): int
    {
        $id = (int) DB::table('scan_import_batches')->insertGetId([
            'batch_id' => basename($zipPath, '.zip'), 'source_path' => $zipPath, 'status' => 'queued',
            'dry_run' => $dryRun, 'user_id' => $userId, 'created_at' => now(), 'updated_at' => now(),
        ]);
        self::dispatch($id, $zipPath, $dryRun)->onQueue(config('scan-import.queue'));
        return $id;
    }
}
